"""Pipeline de reconstrução 3D: série DICOM (TC/RM) -> malha de isosuperfície (.glb/.obj).

Etapas:
  1. Leitura da série DICOM de uma pasta local (pydicom).
  2. Ordenação das fatias pelo eixo axial real, usando a projeção de
     ImagePositionPatient sobre a normal do plano (ImageOrientationPatient),
     com fallback para SliceLocation e depois InstanceNumber/nome do arquivo.
  3. Calibração para unidades Hounsfield (HU) via RescaleSlope/RescaleIntercept.
  4. Extração de isosuperfície com Marching Cubes (scikit-image), usando o
     espaçamento físico real do voxel (PixelSpacing + espaçamento entre fatias).
  5. Pós-processamento opcional: suavização laplaciana e decimação de malha.
  6. Exportação para .glb (padrão, binário e compacto) ou .obj.

Uso via linha de comando:
    python -m pipeline.dicom_to_mesh --input assets/pacients/series-00001 \
        --output cache/meshes/series-00001-bone.glb --preset bone

Uso como biblioteca:
    from pipeline.dicom_to_mesh import build_mesh_from_series
    build_mesh_from_series("assets/pacients/series-00001", "saida.glb", level=300.0)
"""
from __future__ import annotations

import argparse
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pydicom
import trimesh
from scipy.ndimage import gaussian_filter
from skimage import measure

# Limiares de referência em Hounsfield Units (HU) para os presets mais comuns
# em TC. Ajuste --threshold manualmente para exames fora desses padrões.
PRESETS: dict[str, float] = {
    "bone": 300.0,
    "soft_tissue": 40.0,
}


@dataclass
class Volume:
    data: np.ndarray  # shape (n_slices, rows, cols), float32, em HU
    spacing: tuple[float, float, float]  # (z, row, col) em mm


def _slice_axial_position(ds: pydicom.Dataset) -> float | None:
    """Projeta ImagePositionPatient sobre a normal do plano da fatia
    (produto vetorial dos cossenos diretores de linha/coluna). É a forma
    correta de ordenar fatias, robusta a gantry tilt e a orientações não
    puramente axiais."""
    iop = getattr(ds, "ImageOrientationPatient", None)
    ipp = getattr(ds, "ImagePositionPatient", None)
    if iop is not None and ipp is not None:
        row_dir = np.array(iop[0:3], dtype=float)
        col_dir = np.array(iop[3:6], dtype=float)
        normal = np.cross(row_dir, col_dir)
        return float(np.dot(normal, np.array(ipp, dtype=float)))
    if getattr(ds, "SliceLocation", None) is not None:
        return float(ds.SliceLocation)
    return None


def _sorted_dicom_files(input_dir: Path) -> list[Path]:
    files = sorted(input_dir.glob("*.dcm"))
    if not files:
        raise FileNotFoundError(f"Nenhum arquivo .dcm encontrado em {input_dir}")

    tagged = []
    for f in files:
        ds = pydicom.dcmread(f, stop_before_pixels=True)
        pos = _slice_axial_position(ds)
        instance = getattr(ds, "InstanceNumber", None)
        tagged.append((pos, instance, f))

    if all(t[0] is not None for t in tagged):
        tagged.sort(key=lambda t: t[0])
    elif all(t[1] is not None for t in tagged):
        tagged.sort(key=lambda t: t[1])
    else:
        tagged.sort(key=lambda t: t[2].name)

    return [t[2] for t in tagged]


def load_dicom_volume(input_dir: str | Path, downsample: int = 1) -> Volume:
    """Lê uma série DICOM e monta um volume 3D calibrado em Hounsfield Units.

    downsample: fator de subamostragem espacial (1 = resolução nativa).
    Reduz tempo de processamento e tamanho de malha para séries grandes.
    """
    input_dir = Path(input_dir)
    files = _sorted_dicom_files(input_dir)

    first = pydicom.dcmread(files[0])
    pixel_spacing = getattr(first, "PixelSpacing", None)
    row_spacing, col_spacing = (float(pixel_spacing[0]), float(pixel_spacing[1])) if pixel_spacing else (1.0, 1.0)

    slices_hu = []
    positions = []
    for f in files:
        ds = pydicom.dcmread(f)
        slope = float(getattr(ds, "RescaleSlope", 1.0))
        intercept = float(getattr(ds, "RescaleIntercept", 0.0))
        hu = ds.pixel_array.astype(np.float32) * slope + intercept
        slices_hu.append(hu)
        pos = _slice_axial_position(ds)
        if pos is not None:
            positions.append(pos)

    if len(positions) >= 2:
        diffs = np.abs(np.diff(np.sort(positions)))
        diffs = diffs[diffs > 1e-3]
        slice_spacing = float(np.median(diffs)) if diffs.size else 1.0
    else:
        slice_spacing = float(getattr(first, "SliceThickness", 1.0) or 1.0)

    volume = np.stack(slices_hu, axis=0)

    if any(dim < 2 for dim in volume.shape):
        raise ValueError(
            f"Série com {len(files)} corte(s) (volume {volume.shape}) é pequena demais para "
            "reconstrução 3D. Marching Cubes exige um volume de pelo menos 2x2x2 — use uma "
            "série com mais cortes axiais (não um scout/topograma)."
        )

    if downsample > 1:
        # Nunca reduz um eixo abaixo de 2 elementos, mesmo em séries com poucos cortes.
        safe_downsample = max(1, min(downsample, *(dim // 2 for dim in volume.shape)))
        volume = volume[::safe_downsample, ::safe_downsample, ::safe_downsample]
        row_spacing *= safe_downsample
        col_spacing *= safe_downsample
        slice_spacing *= safe_downsample

    return Volume(data=volume, spacing=(slice_spacing, row_spacing, col_spacing))


def smooth_volume(volume: Volume, sigma_mm: float) -> Volume:
    """Borra levemente o volume HU (Gaussiano) antes do Marching Cubes.

    Ruído quântico de TC (mais visível perto de limiares "moles", como tecido
    mole ~40 HU, onde muitos voxels vizinhos ficam por um triz de cada lado do
    limiar) faz o Marching Cubes gerar uma superfície crua cheia de bolhas e
    espículas minúsculas espalhadas pelo volume inteiro. Isso não é um problema
    de malha — suavização/decimação de geometria só arredonda a forma de cada
    bolha, sem juntar ou eliminar as bolhas em si. Borrar o dado ANTES da
    extração é o que remove esse ruído na origem —
    prática padrão em ferramentas de reconstrução 3D médica (3D Slicer,
    ITK-SNAP etc). `sigma_mm` é convertido para voxels por eixo usando o
    espaçamento físico real, então o efeito é consistente independente da
    resolução/downsample do volume."""
    if sigma_mm <= 0:
        return volume
    voxel_sigma = tuple(sigma_mm / s for s in volume.spacing)
    return Volume(data=gaussian_filter(volume.data, sigma=voxel_sigma), spacing=volume.spacing)


def extract_isosurface(volume: Volume, level: float, step_size: int = 1) -> trimesh.Trimesh:
    """Roda Marching Cubes sobre o volume HU e retorna uma malha trimesh
    já em coordenadas físicas (milímetros), reorientada para eixos
    convencionais de visualização (X=direita, Y=cima, Z=profundidade)."""
    data_min, data_max = float(volume.data.min()), float(volume.data.max())
    if not (data_min < level < data_max):
        raise ValueError(
            f"Limiar {level} HU fora do intervalo de valores do volume "
            f"[{data_min:.1f}, {data_max:.1f}] HU. Escolha outro --threshold."
        )

    try:
        verts, faces, normals, _ = measure.marching_cubes(
            volume.data,
            level=level,
            spacing=volume.spacing,
            step_size=step_size,
            allow_degenerate=False,
        )
    except RuntimeError as exc:
        # skimage levanta RuntimeError (não ValueError) quando o limiar está
        # dentro do range global do volume mas nenhuma célula do grid o cruza
        # de fato (ex.: volumes muito rasos, como um scout/topograma).
        raise ValueError(
            f"Nenhuma superfície encontrada para o limiar {level} HU neste volume "
            f"(shape {volume.data.shape}). Tente outro limiar ou uma série com mais cortes."
        ) from exc

    # verts vem em ordem (slice*spacing_z, row*spacing_row, col*spacing_col).
    # Reordena para X=coluna, Y=-linha (linha cresce para baixo na imagem),
    # Z=fatia, convenção mais natural para visualizadores 3D.
    verts_xyz = np.empty_like(verts)
    verts_xyz[:, 0] = verts[:, 2]
    verts_xyz[:, 1] = -verts[:, 1]
    verts_xyz[:, 2] = verts[:, 0]

    mesh = trimesh.Trimesh(vertices=verts_xyz, faces=faces, process=False)
    mesh.fix_normals()  # garante normais consistentes após a reordenação de eixos
    return mesh


def _remove_small_components(mesh: trimesh.Trimesh, min_faces: int) -> trimesh.Trimesh:
    """Marching Cubes sobre TC costuma gerar, além da estrutura principal,
    dezenas de fragmentos isolados minúsculos (ruído, calcificações pontuais).
    Mantém só os componentes conectados com pelo menos `min_faces` triângulos,
    o que também evita vértices com grau zero durante a suavização laplaciana."""
    if min_faces <= 0:
        return mesh
    components = mesh.split(only_watertight=False)
    if len(components) <= 1:
        return mesh
    kept = [c for c in components if len(c.faces) >= min_faces]
    if not kept:
        kept = [max(components, key=lambda c: len(c.faces))]
    return trimesh.util.concatenate(kept)


def postprocess_mesh(
    mesh: trimesh.Trimesh,
    smooth_iterations: int = 0,
    decimate_faces: int | None = None,
    min_component_faces: int = 50,
) -> trimesh.Trimesh:
    """Remoção de fragmentos isolados, suavização laplaciana (remove o aspecto
    'em degraus' do voxel) e decimação opcional (reduz contagem de triângulos
    para uso web)."""
    mesh = _remove_small_components(mesh, min_component_faces)

    # Suaviza ANTES de decimar, não depois. `_auto_step_size` (ver acima) já
    # limita a complexidade bruta que sai do Marching Cubes, então suavizar a
    # malha crua não é mais o gargalo de tempo que já foi (era o motivo da
    # ordem inversa numa versão anterior). Decimar antes de suavizar tem um
    # efeito colateral ruim: a decimação por erro quadrático (fast-simplification)
    # preserva/exagera picos de ruído da malha crua do Marching Cubes em vez de
    # colapsá-los, virando espículas compridas na malha final — foi isso que
    # apareceu na reconstrução óssea depois da mudança de ordem. Suavizando
    # primeiro, o ruído já está removido antes da decimação decidir o que
    # preservar.
    if smooth_iterations > 0:
        # volume_constraint=False: a correção de volume padrão do trimesh eleva
        # (vol_inicial/vol_novo) a 1/3, o que gera NaN para malhas pequenas ou
        # não-watertight (comuns em fragmentos ósseos isolados/ruído residual).
        vertices_before = mesh.vertices.copy()
        trimesh.smoothing.filter_laplacian(mesh, iterations=smooth_iterations, volume_constraint=False)
        if not np.isfinite(mesh.vertices).all():
            mesh.vertices = vertices_before

    if decimate_faces and len(mesh.faces) > decimate_faces:
        try:
            mesh = mesh.simplify_quadric_decimation(face_count=decimate_faces)
        except ImportError:
            print(
                "[aviso] decimação pulada: instale 'fast-simplification' para reduzir a malha",
                file=sys.stderr,
            )

    return mesh


# Teto de "transições de fronteira" (voxels vizinhos que trocam de lado do
# limiar) tolerado antes do Marching Cubes rodar em resolução total. É uma
# aproximação barata (alguns np.diff) do tamanho da isosuperfície que SAIRIA
# do Marching Cubes, calculável em menos de 1s mesmo pro maior volume de
# exemplo — bem mais barato que descobrir isso rodando o algoritmo de verdade.
# Calibrado nas séries de exemplo: o preset "bone" (superfície esparsa, só o
# esqueleto) fica em ~2,3M nesse volume e roda liso em resolução nativa; já
# "soft_tissue" (a isosuperfície vira a silhueta do corpo inteiro — uma casca
# contínua e gigante, ~9x mais transições) travou o processo por completo
# (minutos girando, memória descontrolada) antes dessa salvaguarda existir.
_MAX_BOUNDARY_TRANSITIONS = 5_000_000
_MAX_AUTO_STEP_SIZE = 6


def _boundary_transitions(data: np.ndarray, level: float) -> int:
    mask = data > level
    return sum(int(np.count_nonzero(np.diff(mask, axis=axis))) for axis in range(3))


def _auto_step_size(volume: Volume, level: float, min_step: int) -> int:
    """Escolhe o menor step_size (a partir de min_step) cuja isosuperfície
    estimada fica dentro do orçamento de complexidade. Sobe o step (malha mais
    grosseira, mais rápida) só até onde é preciso — não mexe em nada quando o
    limiar já é esparso o bastante pra resolução total ser segura."""
    for step in range(min_step, _MAX_AUTO_STEP_SIZE + 1):
        strided = volume.data[::step, ::step, ::step]
        if strided.size < 8:
            return step
        if _boundary_transitions(strided, level) <= _MAX_BOUNDARY_TRANSITIONS:
            return step
    return _MAX_AUTO_STEP_SIZE


def build_mesh_from_series(
    input_dir: str | Path,
    output_path: str | Path,
    level: float,
    downsample: int = 1,
    step_size: int = 1,
    smooth_iterations: int = 5,
    decimate_faces: int | None = 200_000,
    min_component_faces: int = 50,
    gaussian_sigma_mm: float = 1.0,
) -> dict:
    """Roda o pipeline completo e escreve o arquivo de malha em output_path.
    Retorna um pequeno relatório com estatísticas úteis para logging/API."""
    t0 = time.time()
    volume = load_dicom_volume(input_dir, downsample=downsample)
    volume = smooth_volume(volume, gaussian_sigma_mm)
    t1 = time.time()

    effective_step_size = _auto_step_size(volume, level, min_step=step_size)
    mesh = extract_isosurface(volume, level=level, step_size=effective_step_size)
    t2 = time.time()

    mesh = postprocess_mesh(
        mesh,
        smooth_iterations=smooth_iterations,
        decimate_faces=decimate_faces,
        min_component_faces=min_component_faces,
    )
    t3 = time.time()

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    # include_normals=True: sem isso o exportador GLB do trimesh não grava o
    # atributo NORMAL, e visualizadores que não calculam normais no cliente
    # (inclusive o GLTFLoader vendorizado aqui) renderizam a malha toda preta,
    # sem sombreamento algum — parece "sem detalhe" mesmo com a malha correta.
    mesh.export(output_path, include_normals=True)
    t4 = time.time()

    # mesh.volume só é fisicamente correto para malhas fechadas (watertight).
    # Uma superfície que toca a borda do volume HU (comum em recortes de FOV)
    # gera uma malha aberta — nesse caso não reportamos volume nenhum, em vez
    # de um número (ex.: via convex hull) que pareceria preciso mas não é.
    watertight = bool(mesh.is_watertight)
    volume_mm3 = float(mesh.volume) if watertight else None

    return {
        "output": str(output_path),
        "vertices": int(len(mesh.vertices)),
        "faces": int(len(mesh.faces)),
        "volume_shape": tuple(int(v) for v in volume.data.shape),
        "spacing_mm": volume.spacing,
        "level_hu": level,
        "step_size": effective_step_size,
        "watertight": watertight,
        "volume_mm3": volume_mm3,
        "volume_cm3": (volume_mm3 / 1000.0) if volume_mm3 is not None else None,
        "timing_s": {
            "load_volume": round(t1 - t0, 2),
            "marching_cubes": round(t2 - t1, 2),
            "postprocess": round(t3 - t2, 2),
            "export": round(t4 - t3, 2),
            "total": round(t4 - t0, 2),
        },
    }


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Converte uma série DICOM (TC/RM) em uma malha 3D de isosuperfície (.glb/.obj).",
    )
    parser.add_argument("--input", required=True, help="Pasta com os arquivos .dcm da série")
    parser.add_argument("--output", required=True, help="Arquivo de saída (.glb ou .obj)")
    parser.add_argument("--preset", choices=sorted(PRESETS), default="bone", help="Limiar HU pré-definido")
    parser.add_argument("--threshold", type=float, default=None, help="Limiar HU customizado (sobrepõe --preset)")
    parser.add_argument("--step-size", type=int, default=1, help="Passo do Marching Cubes (>1 = malha mais grosseira e rápida)")
    parser.add_argument("--downsample", type=int, default=1, help="Fator de subamostragem do volume antes do Marching Cubes")
    parser.add_argument("--smooth", type=int, default=5, help="Iterações de suavização laplaciana (0 desativa)")
    parser.add_argument("--decimate", type=int, default=200_000, help="Nº alvo de triângulos após decimação (0 desativa)")
    parser.add_argument("--min-component-faces", type=int, default=50, help="Descarta fragmentos desconectados menores que isso (0 desativa)")
    parser.add_argument("--gaussian-sigma", type=float, default=1.0, help="Desvio padrão (mm) do borrão Gaussiano no volume antes do Marching Cubes, remove ruído de TC (0 desativa)")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = _parse_args(argv)
    level = args.threshold if args.threshold is not None else PRESETS[args.preset]
    decimate = args.decimate or None

    print(f"Lendo série DICOM em: {args.input}")
    report = build_mesh_from_series(
        input_dir=args.input,
        output_path=args.output,
        level=level,
        downsample=args.downsample,
        step_size=args.step_size,
        smooth_iterations=args.smooth,
        decimate_faces=decimate,
        min_component_faces=args.min_component_faces,
        gaussian_sigma_mm=args.gaussian_sigma,
    )

    print(f"Volume: {report['volume_shape']} voxels, espaçamento {report['spacing_mm']} mm")
    print(f"Limiar: {report['level_hu']} HU")
    print(f"Malha: {report['vertices']} vértices, {report['faces']} triângulos")
    if report["volume_cm3"] is not None:
        print(f"Volume da malha: {report['volume_cm3']:.1f} cm³")
    else:
        print("Volume da malha: indisponível (malha não fechada)")
    print(f"Tempo total: {report['timing_s']['total']}s {report['timing_s']}")
    print(f"Exportado em: {report['output']}")


if __name__ == "__main__":
    main()
