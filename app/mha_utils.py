"""Leitura de arquivos MetaImage (.mha) e conversão para uma série DICOM
sintética, pra reaproveitar 100% do pipeline existente (galeria/Cornerstone,
PDF, pilha de cortes 3D, reconstrução por isosuperfície) sem tocar em nenhum
desses módulos — eles só enxergam arquivos .dcm válidos no disco, não sabem
(nem precisam saber) que a origem foi um volume MHA.

Escopo desta primeira versão: só .mha de arquivo único (ElementDataFile =
LOCAL, dado binário embutido no mesmo arquivo do cabeçalho) e volumes com
orientação axial (TransformMatrix == identidade). Ver MELHORIAS.md para o
que ficou de fora e por quê.
"""
from __future__ import annotations

import zlib
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, SecondaryCaptureImageStorage, generate_uid

# Folga generosa sobre a maior série de exemplo do projeto hoje (501 cortes)
# — evita que um arquivo patológico prenda a thread da requisição de upload
# (a conversão roda síncrona, sem passar pela fila de app/jobs.py: a série
# ainda não existe até terminar, então não há nada pronto pra fazer polling).
MAX_MHA_SLICES = 2000


class MhaError(ValueError):
    """Arquivo .mha malformado ou usando um recurso não suportado (ex.:
    volume rotacionado, par .mhd+.raw) — vira 400 na rota de upload, não 500."""


_ELEMENT_TYPE_DTYPES = {
    "MET_UCHAR": np.dtype("<u1"),
    "MET_CHAR": np.dtype("<i1"),
    "MET_USHORT": np.dtype("<u2"),
    "MET_SHORT": np.dtype("<i2"),
    "MET_UINT": np.dtype("<u4"),
    "MET_INT": np.dtype("<i4"),
    "MET_ULONG": np.dtype("<u4"),
    "MET_LONG": np.dtype("<i4"),
    "MET_FLOAT": np.dtype("<f4"),
    "MET_DOUBLE": np.dtype("<f8"),
}
# Tipos cujo intervalo de valores já cabe num PixelData de 8/16 bits sem
# perder precisão — os demais (32/64 bits, float) precisam de quantização.
_NATIVE_BITS = {
    "MET_UCHAR": 8,
    "MET_CHAR": 8,
    "MET_USHORT": 16,
    "MET_SHORT": 16,
}

_IDENTITY_MATRIX = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)


@dataclass
class MhaVolume:
    data: np.ndarray  # shape (n_slices, rows, cols)
    spacing: tuple[float, float, float]  # (dz, dy, dx) mm
    origin: tuple[float, float, float]  # (x, y, z) mm
    element_type: str


def _parse_header(raw: bytes) -> tuple[dict[str, str], int]:
    """Cabeçalho MHA: texto ASCII, uma linha 'Chave = Valor' por vez, até a
    linha ElementDataFile (inclusive) — o resto do arquivo é dado binário."""
    fields: dict[str, str] = {}
    offset = 0
    for line in raw.split(b"\n"):
        offset += len(line) + 1
        text = line.decode("ascii", errors="replace").strip()
        if not text:
            continue
        if "=" not in text:
            raise MhaError(f"Linha de cabeçalho inválida: {text!r}")
        key, _, value = text.partition("=")
        key, value = key.strip(), value.strip()
        fields[key] = value
        if key == "ElementDataFile":
            break
    else:
        raise MhaError("Cabeçalho MHA sem 'ElementDataFile'")
    return fields, offset


def is_mha_file(path: Path) -> bool:
    if path.suffix.lower() != ".mha":
        return False
    try:
        with open(path, "rb") as f:
            head = f.read(8192)
        fields, _ = _parse_header(head)
        return fields.get("ObjectType", "").strip().lower() == "image"
    except Exception:
        return False


def read_mha(path: Path) -> MhaVolume:
    raw = path.read_bytes()
    fields, data_offset = _parse_header(raw)

    if fields.get("ElementDataFile", "").strip().upper() != "LOCAL":
        raise MhaError(
            "Só .mha de arquivo único (ElementDataFile = LOCAL) é suportado — "
            "pares .mhd + .raw/.zraw ainda não (ver MELHORIAS.md)."
        )

    ndims = int(fields.get("NDims", "3"))
    if ndims != 3:
        raise MhaError(f"Só volumes 3D são suportados (NDims={ndims})")

    dim_size = [int(v) for v in fields["DimSize"].split()]
    if len(dim_size) != 3:
        raise MhaError(f"DimSize inválido: {fields['DimSize']!r}")
    cols, rows, n_slices = dim_size  # MHA é X,Y,Z -> X=coluna, Y=linha, Z=fatia
    if n_slices > MAX_MHA_SLICES:
        raise MhaError(f"Volume com {n_slices} fatias excede o limite de {MAX_MHA_SLICES}.")

    element_type = fields.get("ElementType", "MET_SHORT").strip()
    dtype = _ELEMENT_TYPE_DTYPES.get(element_type)
    if dtype is None:
        raise MhaError(f"ElementType não suportado: {element_type!r}")

    spacing_vals = [float(v) for v in fields.get("ElementSpacing", "1 1 1").split()]
    dx, dy, dz = (spacing_vals + [1.0, 1.0, 1.0])[:3]

    origin_field = fields.get("Offset", fields.get("Position", "0 0 0"))
    origin_vals = [float(v) for v in origin_field.split()]
    ox, oy, oz = (origin_vals + [0.0, 0.0, 0.0])[:3]

    matrix_field = fields.get("TransformMatrix", "1 0 0 0 1 0 0 0 1")
    matrix = [float(v) for v in matrix_field.split()]
    if len(matrix) != 9 or any(abs(a - b) > 1e-3 for a, b in zip(matrix, _IDENTITY_MATRIX)):
        raise MhaError(
            "Volume com orientação rotacionada (TransformMatrix != identidade) não é "
            "suportado — só volumes axiais alinhados aos eixos."
        )

    msb = fields.get("ElementByteOrderMSB", fields.get("BinaryDataByteOrderMSB", "False")).strip().lower() == "true"
    compressed = fields.get("CompressedData", "False").strip().lower() == "true"

    payload = raw[data_offset:]
    if compressed:
        payload = zlib.decompress(payload)

    expected_bytes = cols * rows * n_slices * dtype.itemsize
    if len(payload) < expected_bytes:
        raise MhaError(f"Dado binário menor que o esperado ({len(payload)} bytes, esperado {expected_bytes}).")

    array = np.frombuffer(payload[:expected_bytes], dtype=dtype).reshape(n_slices, rows, cols)
    if msb:
        array = array.byteswap()

    return MhaVolume(data=array, spacing=(dz, dy, dx), origin=(ox, oy, oz), element_type=element_type)


def _quantize_to_uint16(data: np.ndarray) -> tuple[np.ndarray, float, float]:
    """Reescala pro intervalo de um PixelData uint16, do mesmo jeito que um
    scanner real usa RescaleSlope/Intercept pra calibrar HU — os valores
    originais continuam recuperáveis (stored * slope + intercept). Calculado
    uma vez sobre o VOLUME INTEIRO (não por fatia), senão o janelamento
    pularia de corte a corte no visualizador."""
    finite = data[np.isfinite(data)]
    if finite.size == 0:
        raise MhaError("Volume sem nenhum valor numérico finito.")
    data_min, data_max = float(finite.min()), float(finite.max())
    if data_max <= data_min:
        return np.zeros(data.shape, dtype=np.uint16), 1.0, data_min

    slope = (data_max - data_min) / 65535.0
    clipped = np.clip(np.nan_to_num(data, nan=data_min, posinf=data_max, neginf=data_min), data_min, data_max)
    quantized = np.round((clipped - data_min) / slope).astype(np.uint16)
    return quantized, slope, data_min


def _prepare_pixel_data(element_type: str, data: np.ndarray) -> tuple[np.ndarray, float, float, int, int]:
    """Devolve (dado_pronto_pra_pixeldata, slope, intercept, bits_allocated, pixel_representation)."""
    native_bits = _NATIVE_BITS.get(element_type)
    if native_bits is not None:
        dtype = _ELEMENT_TYPE_DTYPES[element_type]
        signed = dtype.kind == "i"
        stored = data.astype(dtype)
        return stored, 1.0, 0.0, native_bits, (1 if signed else 0)

    # MET_UINT/INT/ULONG/LONG/FLOAT/DOUBLE: não cabem sem perder precisão —
    # quantiza pra uint16 com slope/intercept em vez de um cast com perda.
    quantized, slope, intercept = _quantize_to_uint16(data)
    return quantized, slope, intercept, 16, 0


def convert_mha_to_dicom_series(mha_path: Path, output_dir: Path, series_description: str) -> int:
    """Lê um .mha e grava uma série DICOM sintética (um .dcm por fatia Z) em
    output_dir, no layout image-{i:05d}.dcm usado pelo resto do app.
    Devolve a quantidade de fatias gravadas."""
    volume = read_mha(mha_path)
    n_slices, rows, cols = volume.data.shape
    if n_slices < 1 or rows < 1 or cols < 1:
        raise MhaError(f"Volume vazio: shape {volume.data.shape}")

    stored, slope, intercept, bits_allocated, pixel_repr = _prepare_pixel_data(volume.element_type, volume.data)

    # WindowCenter/Width calculados uma vez sobre os valores já reescalados
    # ("unidade real", depois de aplicar slope/intercept) — mesma convenção
    # de RescaleSlope/Intercept de um CT de verdade. Percentil em vez de
    # min/max puro pra um outlier isolado não estourar a janela padrão.
    real_values = stored.astype(np.float64) * slope + intercept
    window_center = float(np.median(real_values))
    lo, hi = np.percentile(real_values, [0.5, 99.5])
    window_width = max(float(hi - lo), 1.0)

    dz, dy, dx = volume.spacing
    ox, oy, oz = volume.origin

    study_uid = generate_uid()
    series_uid = generate_uid()
    output_dir.mkdir(parents=True, exist_ok=True)

    for i in range(n_slices):
        meta = FileMetaDataset()
        meta.MediaStorageSOPClassUID = SecondaryCaptureImageStorage
        meta.MediaStorageSOPInstanceUID = generate_uid()
        meta.TransferSyntaxUID = ExplicitVRLittleEndian

        dest = output_dir / f"image-{i:05d}.dcm"
        # Sem preamble explícito, pydicom não grava os 128 bytes + magia
        # "DICM" — o arquivo resultante falha em QUALQUER dcmread() sem
        # force=True, e nenhum ponto do app usa force=True (nem o parser
        # client-side do Cornerstone no navegador).
        ds = FileDataset(str(dest), {}, file_meta=meta, preamble=b"\x00" * 128)

        ds.SOPClassUID = meta.MediaStorageSOPClassUID
        ds.SOPInstanceUID = meta.MediaStorageSOPInstanceUID
        ds.StudyInstanceUID = study_uid
        ds.SeriesInstanceUID = series_uid
        ds.InstanceNumber = i + 1

        ds.Modality = "OT"  # não existe modalidade de aquisição real pra atribuir aqui
        ds.SeriesDescription = f"{series_description} (MHA)"
        ds.StudyDescription = series_description
        ds.PatientName = "Anonimizado"  # mesmo fallback que dicom_utils.py usa p/ DICOM sem esse tag
        ds.PatientID = ""
        ds.PatientSex = ""
        ds.StudyDate = ""

        ds.Rows, ds.Columns = rows, cols
        ds.PixelSpacing = [dy, dx]
        ds.SliceThickness = dz
        ds.SpacingBetweenSlices = dz
        ds.ImageOrientationPatient = [1, 0, 0, 0, 1, 0]
        ds.ImagePositionPatient = [ox, oy, oz + i * dz]

        ds.SamplesPerPixel = 1
        ds.PhotometricInterpretation = "MONOCHROME2"
        ds.BitsAllocated = bits_allocated
        ds.BitsStored = bits_allocated
        ds.HighBit = bits_allocated - 1
        ds.PixelRepresentation = pixel_repr
        ds.RescaleSlope = slope
        ds.RescaleIntercept = intercept
        ds.WindowCenter = window_center
        ds.WindowWidth = window_width

        pixel_bytes = np.ascontiguousarray(stored[i]).tobytes()
        if len(pixel_bytes) % 2 != 0:
            pixel_bytes += b"\x00"  # DICOM exige comprimento par por elemento
        ds.PixelData = pixel_bytes

        ds.save_as(dest)

    return n_slices
