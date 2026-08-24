"""Monta um atlas (sprite sheet) com todos os cortes de uma série, para renderização
volumétrica no navegador (Three.js): um único PNG + metadados de grade/espaçamento."""
from __future__ import annotations

import json
import math
from pathlib import Path

import pydicom
from PIL import Image

from . import dicom_utils
from .dicom_utils import SeriesInfo

BASE_DIR = Path(__file__).resolve().parent.parent
CACHE_DIR = BASE_DIR / "cache" / "volumes"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

MAX_ATLAS_DIM = 4096
DEFAULT_TILE = 128


def _grid_dims(n: int) -> tuple[int, int]:
    cols = math.ceil(math.sqrt(n))
    rows = math.ceil(n / cols)
    return cols, rows


def _spacing(series: SeriesInfo) -> tuple[float, float, float]:
    """Retorna (spacing_row_mm, spacing_col_mm, spacing_z_mm)."""
    ds = pydicom.dcmread(series.files[0], stop_before_pixels=True)
    pixel_spacing = getattr(ds, "PixelSpacing", None)
    row_sp, col_sp = (float(pixel_spacing[0]), float(pixel_spacing[1])) if pixel_spacing else (1.0, 1.0)

    z_sp = getattr(ds, "SpacingBetweenSlices", None) or getattr(ds, "SliceThickness", None)
    z_sp = float(z_sp) if z_sp else 1.0
    return row_sp, col_sp, z_sp


def build_volume_meta(series: SeriesInfo) -> dict:
    cols, rows_grid = _grid_dims(series.file_count)
    tile = min(DEFAULT_TILE, MAX_ATLAS_DIM // max(cols, 1), MAX_ATLAS_DIM // max(rows_grid, 1))
    tile = max(tile, 16)
    row_sp, col_sp, z_sp = _spacing(series)

    return {
        "count": series.file_count,
        "grid_cols": cols,
        "grid_rows": rows_grid,
        "tile": tile,
        "rows": series.rows,
        "columns": series.columns,
        "pixel_spacing": [row_sp, col_sp],
        "slice_spacing": z_sp,
    }


def _atlas_cache_path(series: SeriesInfo, tile: int) -> Path:
    return CACHE_DIR / f"{series.series_id}-tile{tile}.png"


def build_atlas_image(series: SeriesInfo, meta: dict) -> Image.Image:
    tile = meta["tile"]
    cols, rows_grid = meta["grid_cols"], meta["grid_rows"]
    atlas = Image.new("RGB", (cols * tile, rows_grid * tile), color=(0, 0, 0))

    for index, file_path in enumerate(series.files):
        image = dicom_utils.load_image(file_path, max_size=tile).convert("RGB")
        col, row = index % cols, index // cols
        x = col * tile + (tile - image.width) // 2
        y = row * tile + (tile - image.height) // 2
        atlas.paste(image, (x, y))

    return atlas


def get_or_build_atlas(series: SeriesInfo, meta: dict) -> bytes:
    cache_path = _atlas_cache_path(series, meta["tile"])
    if cache_path.exists():
        return cache_path.read_bytes()
    image = build_atlas_image(series, meta)
    image.save(cache_path, format="PNG")
    return cache_path.read_bytes()
