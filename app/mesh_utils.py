"""Camada web sobre pipeline.dicom_to_mesh: cacheia malhas .glb geradas por série."""
from __future__ import annotations

import json
from pathlib import Path

from pipeline.dicom_to_mesh import PRESETS, build_mesh_from_series
from . import jobs
from .dicom_utils import SeriesInfo

BASE_DIR = Path(__file__).resolve().parent.parent
CACHE_DIR = BASE_DIR / "cache" / "meshes"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

# Resolução nativa: sem subamostragem do volume nem passo maior no Marching
# Cubes (downsample=2 + step_size=2 juntos equivaliam a amostrar 1 a cada 4
# voxels em cada eixo — malha bem mais grosseira do que a série realmente
# suporta). Mais lento para gerar, mas a geração já roda em background com
# polling (ver app/jobs.py), então o custo é aceitável pelo ganho de detalhe.
DEFAULT_DOWNSAMPLE = 1
DEFAULT_STEP_SIZE = 1
DEFAULT_SMOOTH = 5
# A malha crua (Marching Cubes em resolução nativa) de uma série grande fica
# na casa de 4-5 milhões de triângulos — o teto antigo de 500k cortava mais
# de 80% disso, perdendo bastante detalhe fino de osso. Decimação em si não
# fica muito mais lenta com um teto maior (o custo é dominado pela etapa
# inicial de colapso de arestas, não pela contagem final mantida), então o
# ganho de detalhe compensa o arquivo .glb maior.
DEFAULT_DECIMATE = 2_000_000
# Medido numa série de exemplo (caixa torácica): a malha bruta ficava com
# ~1000 componentes desconectados, e a esmagadora maioria era ruído de
# quantização (centenas de fragmentos com poucas dezenas/centenas de faces
# cada) — não estrutura óssea real. min_component_faces=150 deixava passar
# boa parte disso. 1000 corta esse "pó" quase todo (testado: sobra ~1/10 dos
# componentes) sem arriscar apagar um fragmento ósseo real pequeno — um
# pedaço de osso grande o bastante pra importar clinicamente (ex.: estilhaço
# de fratura) tem MUITO mais que 1000 triângulos na resolução nativa.
DEFAULT_MIN_COMPONENT_FACES = 1000
# Borrão Gaussiano no volume HU antes do Marching Cubes — sem isso, ruído
# quântico de TC perto de limiares "moles" vira uma nuvem de bolhas/espículas
# minúsculas na malha crua que nem suavização nem decimação de geometria
# conseguem consertar depois (ver pipeline.dicom_to_mesh.smooth_volume).
# 1.0mm ainda deixava a malha bruta com ~1000 fragmentos; testei até 2.0mm,
# mas ali a estrutura real começa a se partir (a coluna+costelas, um único
# componente de 676k faces em 1.0mm, virava 3 pedaços separados em 2.0mm —
# sinal de estar corroendo conexão óssea real, não só ruído). 1.3mm reduziu
# a malha bruta de ~1000 pra ~160 componentes sem esse efeito.
DEFAULT_GAUSSIAN_SIGMA_MM = 1.3

# A cache key não inclui decimate/smooth/min-component/blur diretamente (ia
# ficar enorme) — em vez disso, esse número entra na key e é só isso que
# muda entre "perfis de qualidade" diferentes. Sem ele, mudar DEFAULT_DECIMATE
# (como acabamos de fazer, 500k -> 2M) não tinha efeito nenhum em série já
# reconstruída: get_or_build_mesh via cache hit no .glb antigo pra sempre,
# gerado com o teto velho, e não tinha como saber que os parâmetros por trás
# da mesma key (series_id+level+downsample+step) tinham mudado. Bump este
# número sempre que DEFAULT_SMOOTH/DEFAULT_DECIMATE/DEFAULT_MIN_COMPONENT_FACES/
# DEFAULT_GAUSSIAN_SIGMA_MM mudar.
MESH_QUALITY_VERSION = 3


def _resolve_level(preset: str | None, threshold: float | None) -> float:
    if threshold is not None:
        return threshold
    if preset not in PRESETS:
        raise ValueError(f"preset inválido: {preset!r}. Use um de {sorted(PRESETS)} ou informe threshold.")
    return PRESETS[preset]


def _cache_key(series_id: str, level: float, downsample: int, step_size: int) -> str:
    return f"{series_id}-lvl{level:g}-ds{downsample}-step{step_size}-q{MESH_QUALITY_VERSION}"


def _mesh_path(key: str) -> Path:
    return CACHE_DIR / f"{key}.glb"


def _stats_path(key: str) -> Path:
    return CACHE_DIR / f"{key}.json"


def get_or_build_mesh(
    series: SeriesInfo,
    preset: str | None = "bone",
    threshold: float | None = None,
    downsample: int = DEFAULT_DOWNSAMPLE,
    step_size: int = DEFAULT_STEP_SIZE,
    force: bool = False,
) -> Path:
    level = _resolve_level(preset, threshold)
    key = _cache_key(series.series_id, level, downsample, step_size)
    cache_path = _mesh_path(key)
    if cache_path.exists() and not force:
        return cache_path

    # Exporta pra um arquivo temporário e só troca pro nome final com um
    # rename atômico no fim. is_mesh_cached()/start_mesh_build() (chamados
    # pela rota de status que o frontend faz polling) só olham
    # cache_path.exists() — escrever direto em cache_path deixava uma janela
    # onde o arquivo já existe no disco mas o export() de uma malha de
    # dezenas de MB ainda não terminou de gravar; o frontend via "pronto",
    # buscava o .glb pela metade e o GLTFLoader quebrava no navegador
    # ("Invalid typed array length"). Um arquivo só aparece pra .exists() no
    # instante em que já está completo.
    #
    # IMPORTANTE: o sufixo temporário tem que vir ANTES da extensão
    # (`...-q3.tmp.glb`), não depois (`...-q3.glb.tmp`) — trimesh decide o
    # formato de exportação pela extensão do nome do arquivo, e ".tmp" não é
    # um formato válido. Isso quebrou a geração de malha inteira (toda
    # tentativa falhava com "tmp exporter not available" dentro da thread de
    # background, engolido em silêncio por app/jobs.py — nada nos logs).
    tmp_path = cache_path.with_name(f"{key}.tmp.glb")
    tmp_stats_path = _stats_path(key).with_name(f"{key}.tmp.json")
    try:
        report = build_mesh_from_series(
            input_dir=series.path,
            output_path=tmp_path,
            level=level,
            downsample=downsample,
            step_size=step_size,
            smooth_iterations=DEFAULT_SMOOTH,
            decimate_faces=DEFAULT_DECIMATE,
            min_component_faces=DEFAULT_MIN_COMPONENT_FACES,
            gaussian_sigma_mm=DEFAULT_GAUSSIAN_SIGMA_MM,
        )
        tmp_stats_path.write_text(
            json.dumps(
                {
                    "vertices": report["vertices"],
                    "faces": report["faces"],
                    "watertight": report["watertight"],
                    "volume_mm3": report["volume_mm3"],
                    "volume_cm3": report["volume_cm3"],
                }
            ),
            encoding="utf-8",
        )
        tmp_path.replace(cache_path)
        tmp_stats_path.replace(_stats_path(key))
    finally:
        tmp_path.unlink(missing_ok=True)
        tmp_stats_path.unlink(missing_ok=True)
    return cache_path


def get_mesh_stats(
    series: SeriesInfo,
    preset: str | None = "bone",
    threshold: float | None = None,
    downsample: int = DEFAULT_DOWNSAMPLE,
    step_size: int = DEFAULT_STEP_SIZE,
) -> dict | None:
    """Estatísticas (vértices/faces/volume) da malha já cacheada, sem gerar
    nada — devolve None se a malha ainda não foi construída para essa
    combinação de parâmetros."""
    level = _resolve_level(preset, threshold)
    key = _cache_key(series.series_id, level, downsample, step_size)
    stats_path = _stats_path(key)
    if not stats_path.exists():
        return None
    return json.loads(stats_path.read_text(encoding="utf-8"))


def is_mesh_cached(
    series: SeriesInfo,
    preset: str | None = "bone",
    threshold: float | None = None,
    downsample: int = DEFAULT_DOWNSAMPLE,
    step_size: int = DEFAULT_STEP_SIZE,
) -> bool:
    level = _resolve_level(preset, threshold)
    key = _cache_key(series.series_id, level, downsample, step_size)
    return _mesh_path(key).exists()


def start_mesh_build(
    series: SeriesInfo,
    preset: str | None = "bone",
    threshold: float | None = None,
    downsample: int = DEFAULT_DOWNSAMPLE,
    step_size: int = DEFAULT_STEP_SIZE,
) -> None:
    """Dispara a geração da malha em background se ainda não estiver
    cacheada nem em andamento. Não bloqueia — a rota de status faz o
    frontend fazer polling até is_mesh_cached() virar True."""
    level = _resolve_level(preset, threshold)
    key = _cache_key(series.series_id, level, downsample, step_size)
    if _mesh_path(key).exists():
        return
    jobs.start_once(
        f"mesh-{key}",
        lambda: get_or_build_mesh(
            series, preset=preset, threshold=threshold, downsample=downsample, step_size=step_size
        ),
    )
