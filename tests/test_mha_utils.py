from __future__ import annotations

import zlib

import numpy as np
import pydicom
import pytest

from app import mha_utils


def _write_mha(
    path,
    data: np.ndarray,
    spacing=(1.0, 1.0, 1.0),
    offset=(0.0, 0.0, 0.0),
    element_type="MET_SHORT",
    transform_matrix="1 0 0 0 1 0 0 0 1",
    compressed=False,
    msb=False,
) -> None:
    n_slices, rows, cols = data.shape
    dtype = mha_utils._ELEMENT_TYPE_DTYPES[element_type]
    payload = data.astype(dtype.newbyteorder(">") if msb else dtype).tobytes()
    if compressed:
        payload = zlib.compress(payload)

    header = "\n".join(
        [
            "ObjectType = Image",
            "NDims = 3",
            "BinaryData = True",
            f"BinaryDataByteOrderMSB = {msb}",
            f"CompressedData = {compressed}",
            f"TransformMatrix = {transform_matrix}",
            f"Offset = {offset[0]} {offset[1]} {offset[2]}",
            f"ElementSpacing = {spacing[0]} {spacing[1]} {spacing[2]}",
            f"DimSize = {cols} {rows} {n_slices}",
            f"ElementType = {element_type}",
            "ElementDataFile = LOCAL",
            "",
        ]
    ).encode("ascii")
    path.write_bytes(header + payload)


def test_is_mha_file_accepts_valid_and_rejects_wrong_extension(tmp_path):
    good = tmp_path / "volume.mha"
    _write_mha(good, np.zeros((2, 2, 2), dtype=np.int16))
    assert mha_utils.is_mha_file(good) is True

    not_mha = tmp_path / "volume.dcm"
    not_mha.write_bytes(b"not a real mha or dicom file")
    assert mha_utils.is_mha_file(not_mha) is False


@pytest.mark.parametrize("element_type", ["MET_UCHAR", "MET_CHAR", "MET_USHORT", "MET_SHORT"])
def test_native_types_roundtrip_exactly(tmp_path, element_type):
    dtype = mha_utils._ELEMENT_TYPE_DTYPES[element_type]
    info = np.iinfo(dtype)
    rng = np.random.default_rng(42)
    data = rng.integers(info.min, info.max, size=(3, 5, 4), dtype=dtype.newbyteorder("="))

    mha_path = tmp_path / "vol.mha"
    _write_mha(mha_path, data, spacing=(1.5, 2.0, 3.0), element_type=element_type)

    out_dir = tmp_path / "series"
    n = mha_utils.convert_mha_to_dicom_series(mha_path, out_dir, series_description="teste")
    assert n == 3

    for i in range(3):
        # regressão do bug de preâmbulo: precisa reler SEM force=True, igual
        # a todo outro ponto do app (dicom_utils, upload_utils, pipeline).
        ds = pydicom.dcmread(out_dir / f"image-{i:05d}.dcm")
        slope = float(ds.RescaleSlope)
        intercept = float(ds.RescaleIntercept)
        reconstructed = ds.pixel_array.astype(np.float64) * slope + intercept
        np.testing.assert_array_equal(reconstructed, data[i].astype(np.float64))
        assert ds.Rows == 5 and ds.Columns == 4
        assert ds.InstanceNumber == i + 1


@pytest.mark.parametrize("element_type", ["MET_UINT", "MET_INT", "MET_FLOAT", "MET_DOUBLE"])
def test_wide_types_are_quantized_not_truncated(tmp_path, element_type):
    dtype = mha_utils._ELEMENT_TYPE_DTYPES[element_type]
    rng = np.random.default_rng(7)
    if dtype.kind == "f":
        data = rng.uniform(-500.0, 1500.0, size=(2, 3, 3)).astype(dtype.newbyteorder("="))
    elif dtype.kind == "u":
        data = rng.integers(0, 100000, size=(2, 3, 3), dtype=dtype.newbyteorder("="))
    else:
        data = rng.integers(-100000, 100000, size=(2, 3, 3), dtype=dtype.newbyteorder("="))

    mha_path = tmp_path / "vol.mha"
    _write_mha(mha_path, data, element_type=element_type)

    out_dir = tmp_path / "series"
    mha_utils.convert_mha_to_dicom_series(mha_path, out_dir, series_description="teste")

    original_range = float(data.max() - data.min())
    for i in range(data.shape[0]):
        ds = pydicom.dcmread(out_dir / f"image-{i:05d}.dcm")
        slope = float(ds.RescaleSlope)
        intercept = float(ds.RescaleIntercept)
        reconstructed = ds.pixel_array.astype(np.float64) * slope + intercept
        # quantizado em 65536 níveis sobre o range do volume inteiro — erro
        # máximo por voxel é ~meio nível, bem abaixo de 1% do range total.
        tolerance = max(original_range / 65535.0, 1e-6)
        np.testing.assert_allclose(reconstructed, data[i].astype(np.float64), atol=tolerance * 2)


def test_rotated_volume_is_rejected(tmp_path):
    mha_path = tmp_path / "vol.mha"
    _write_mha(
        mha_path,
        np.zeros((2, 2, 2), dtype=np.int16),
        transform_matrix="0.7071 -0.7071 0 0.7071 0.7071 0 0 0 1",
    )
    with pytest.raises(mha_utils.MhaError, match="rotacionada"):
        mha_utils.read_mha(mha_path)


def test_compressed_data_roundtrips(tmp_path):
    data = np.arange(2 * 4 * 4, dtype=np.int16).reshape(2, 4, 4)
    mha_path = tmp_path / "vol.mha"
    _write_mha(mha_path, data, element_type="MET_SHORT", compressed=True)

    out_dir = tmp_path / "series"
    mha_utils.convert_mha_to_dicom_series(mha_path, out_dir, series_description="teste")
    ds = pydicom.dcmread(out_dir / "image-00000.dcm")
    np.testing.assert_array_equal(ds.pixel_array, data[0])


def test_too_many_slices_raises_before_reading_pixels(tmp_path):
    mha_path = tmp_path / "vol.mha"
    header = "\n".join(
        [
            "ObjectType = Image",
            "NDims = 3",
            "TransformMatrix = 1 0 0 0 1 0 0 0 1",
            "Offset = 0 0 0",
            "ElementSpacing = 1 1 1",
            f"DimSize = 2 2 {mha_utils.MAX_MHA_SLICES + 1}",
            "ElementType = MET_UCHAR",
            "ElementDataFile = LOCAL",
            "",
        ]
    ).encode("ascii")
    mha_path.write_bytes(header)  # sem payload nenhum: precisa falhar antes de tentar ler
    with pytest.raises(mha_utils.MhaError, match="excede o limite"):
        mha_utils.read_mha(mha_path)
