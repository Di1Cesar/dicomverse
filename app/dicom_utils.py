"""Leitura de arquivos DICOM e conversão de pixels para imagens exibíveis (PNG)."""
from __future__ import annotations

import io
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pydicom
from pydicom.pixel_data_handlers.util import apply_modality_lut, apply_voi_lut
from PIL import Image

BASE_DIR = Path(__file__).resolve().parent.parent
PATIENTS_DIR = BASE_DIR / "assets" / "pacients"
UPLOADS_DIR = BASE_DIR / "uploads"
UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
RENDER_CACHE_DIR = BASE_DIR / "cache" / "renders"
RENDER_CACHE_DIR.mkdir(parents=True, exist_ok=True)

_NUM_RE = re.compile(r"(\d+)")


def _natural_key(path: Path):
    return [int(t) if t.isdigit() else t for t in _NUM_RE.split(path.stem)]


@dataclass
class SeriesInfo:
    series_id: str
    path: Path
    series_description: str
    modality: str
    study_description: str
    study_date: str
    patient_id: str
    patient_name: str
    patient_sex: str
    rows: int
    columns: int
    file_count: int
    files: list[Path] = field(default_factory=list)
    is_upload: bool = False
    clinic_id: str | None = None  # None = dado de exemplo, global a todas as clínicas


def _sorted_series_files(series_dir: Path) -> list[Path]:
    files = list(series_dir.glob("*.dcm"))
    try:
        tagged = []
        for f in files:
            ds = pydicom.dcmread(f, stop_before_pixels=True)
            instance_number = getattr(ds, "InstanceNumber", None)
            tagged.append((instance_number, _natural_key(f), f))
        if all(t[0] is not None for t in tagged):
            tagged.sort(key=lambda t: (t[0], t[1]))
        else:
            tagged.sort(key=lambda t: t[1])
        return [t[2] for t in tagged]
    except Exception:
        return sorted(files, key=_natural_key)


def _discover_series_in(root: Path, is_upload: bool, clinic_id: str | None) -> list[SeriesInfo]:
    if not root.exists():
        return []
    series_dirs = sorted(
        (p for p in root.iterdir() if p.is_dir() and not p.name.startswith("_")),
        key=(lambda p: -p.stat().st_mtime) if is_upload else _natural_key,
    )
    result = []
    for series_dir in series_dirs:
        files = _sorted_series_files(series_dir)
        if not files:
            continue
        ds = pydicom.dcmread(files[0], stop_before_pixels=True)
        result.append(
            SeriesInfo(
                series_id=series_dir.name,
                path=series_dir,
                series_description=str(getattr(ds, "SeriesDescription", "") or "Sem descrição"),
                modality=str(getattr(ds, "Modality", "") or "?"),
                study_description=str(getattr(ds, "StudyDescription", "") or ""),
                study_date=str(getattr(ds, "StudyDate", "") or ""),
                patient_id=str(getattr(ds, "PatientID", "") or ""),
                patient_name=str(getattr(ds, "PatientName", "") or "Anonimizado"),
                patient_sex=str(getattr(ds, "PatientSex", "") or ""),
                rows=int(getattr(ds, "Rows", 0) or 0),
                columns=int(getattr(ds, "Columns", 0) or 0),
                file_count=len(files),
                files=files,
                is_upload=is_upload,
                clinic_id=clinic_id,
            )
        )
    return result


# Uma entrada de cache por clínica: cada clínica só varre a própria subpasta
# de uploads (+ sempre o exemplo global), então elas não competem pela mesma
# entrada nem se invalidam mutuamente à toa.
_series_cache: dict[str, list[SeriesInfo]] = {}
_series_cache_lock = threading.Lock()


def discover_series(clinic_id: str) -> list[SeriesInfo]:
    """Varre assets/pacients (dado de exemplo, visível a todas as clínicas) e
    uploads/<clinic_id>/ (envios só dessa clínica), envios primeiro (mais
    recente primeiro), exemplo depois em ordem natural.

    O resultado fica em cache em memória por clínica: sem isso, toda
    requisição (inclusive cada miniatura de uma série com centenas de
    imagens) reabria e relia o cabeçalho de todos os arquivos DICOM só para
    localizar a série pedida. Invalidado explicitamente após upload/expiração."""
    with _series_cache_lock:
        cached = _series_cache.get(clinic_id)
        if cached is not None:
            return cached
        result = _discover_series_in(UPLOADS_DIR / clinic_id, is_upload=True, clinic_id=clinic_id) + \
            _discover_series_in(PATIENTS_DIR, is_upload=False, clinic_id=None)
        _series_cache[clinic_id] = result
        return result


def invalidate_series_cache(clinic_id: str | None = None) -> None:
    """clinic_id=None limpa o cache de todas as clínicas (usado pela varredura
    de expiração, que pode mexer em várias clínicas numa passada só)."""
    with _series_cache_lock:
        if clinic_id is None:
            _series_cache.clear()
        else:
            _series_cache.pop(clinic_id, None)


def get_series(series_id: str, clinic_id: str) -> SeriesInfo | None:
    """Só devolve a série se ela for do exemplo global ou pertencer a
    clinic_id — devolve None (404) pra qualquer outra, mesmo que o
    series_id exista de verdade em outra clínica, pra não confirmar pra
    quem tenta que aquele ID existe em outro lugar."""
    for series in discover_series(clinic_id):
        if series.series_id == series_id:
            return series
    return None


def dicom_to_image(ds: pydicom.Dataset) -> Image.Image:
    """Converte um Dataset DICOM em uma imagem PIL em escala de cinza ou RGB, já com
    LUT de modalidade e janelamento (VOI LUT) aplicados quando disponíveis."""
    arr = ds.pixel_array

    if getattr(ds, "SamplesPerPixel", 1) >= 3:
        image = Image.fromarray(arr).convert("RGB")
        return image

    arr = apply_modality_lut(arr, ds)
    try:
        arr = apply_voi_lut(arr, ds)
    except Exception:
        pass

    arr = arr.astype(np.float64)
    lo, hi = arr.min(), arr.max()
    if hi > lo:
        arr = (arr - lo) / (hi - lo) * 255.0
    else:
        arr = np.zeros_like(arr)
    arr = arr.astype(np.uint8)

    if str(getattr(ds, "PhotometricInterpretation", "")) == "MONOCHROME1":
        arr = 255 - arr

    return Image.fromarray(arr, mode="L")


def load_image(path: Path, max_size: int | None = None) -> Image.Image:
    ds = pydicom.dcmread(path)
    image = dicom_to_image(ds)
    if max_size:
        image = image.copy()
        image.thumbnail((max_size, max_size), Image.LANCZOS)
    return image


def image_to_png_bytes(image: Image.Image) -> bytes:
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def get_or_build_png(cache_key: str, path: Path, max_size: int | None = None) -> bytes:
    """PNG de uma imagem DICOM, com cache em disco por série/índice/tamanho.

    Decodificar pixels, aplicar LUT e redimensionar tem custo real; sem cache,
    reabrir a mesma miniatura (ex.: reabrir a página da série) refazia esse
    trabalho do zero a cada vez."""
    cache_path = RENDER_CACHE_DIR / f"{cache_key}.png"
    if cache_path.exists():
        return cache_path.read_bytes()
    data = image_to_png_bytes(load_image(path, max_size=max_size))
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_bytes(data)
    return data
