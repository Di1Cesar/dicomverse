from __future__ import annotations

from PIL import Image

from app import dicom_utils

from .conftest import SAMPLE_SERIES_FILES


def test_discover_series_finds_sample_data():
    dicom_utils.invalidate_series_cache()
    series_list = dicom_utils.discover_series()
    ids = {s.series_id for s in series_list}
    assert "series-00000" in ids


def test_get_series_returns_matching_series():
    series = dicom_utils.get_series("series-00000")
    assert series is not None
    assert series.file_count == len(SAMPLE_SERIES_FILES)
    assert series.is_upload is False


def test_get_series_unknown_id_returns_none():
    assert dicom_utils.get_series("does-not-exist") is None


def test_dicom_to_image_matches_declared_dimensions(sample_dcm_path):
    import pydicom

    ds = pydicom.dcmread(sample_dcm_path)
    image = dicom_utils.dicom_to_image(ds)
    assert isinstance(image, Image.Image)
    assert image.size == (ds.Columns, ds.Rows)
    assert image.mode in ("L", "RGB")


def test_load_image_thumbnail_respects_max_size(sample_dcm_path):
    image = dicom_utils.load_image(sample_dcm_path, max_size=64)
    assert max(image.size) <= 64


def test_get_or_build_png_roundtrips_through_disk_cache(sample_dcm_path, tmp_path, monkeypatch):
    monkeypatch.setattr(dicom_utils, "RENDER_CACHE_DIR", tmp_path)
    cache_key = "test-series/thumb-0"

    data = dicom_utils.get_or_build_png(cache_key, sample_dcm_path, max_size=32)
    cache_file = tmp_path / f"{cache_key}.png"
    assert cache_file.exists()
    assert cache_file.read_bytes() == data

    # segunda chamada deve vir do cache em disco, sem redecodificar o DICOM
    cached_data = dicom_utils.get_or_build_png(cache_key, sample_dcm_path, max_size=32)
    assert cached_data == data
