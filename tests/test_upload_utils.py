from __future__ import annotations

import io
import zipfile

import numpy as np
import pydicom
import pytest
from werkzeug.datastructures import FileStorage

from app import mha_utils, upload_utils

from .conftest import SAMPLE_SERIES_FILES

# ingest_upload() exige clinic_id desde o login multi-tenant (ver
# MELHORIAS.md/plano aprovado) — série passa a viver em uploads/<clinic_id>/<id>/.
_CLINIC_ID = "test-clinic"


@pytest.fixture()
def isolated_uploads_dir(tmp_path, monkeypatch):
    """Todo teste de ingestão grava em disco de verdade — isola em tmp_path
    para nunca tocar o uploads/ real, mesmo se o teste falhar no meio."""
    uploads_dir = tmp_path / "uploads"
    uploads_dir.mkdir()
    monkeypatch.setattr(upload_utils, "UPLOADS_DIR", uploads_dir)
    return uploads_dir


def _file_storage(path, filename=None):
    return FileStorage(stream=io.BytesIO(path.read_bytes()), filename=filename or path.name)


def _mha_bytes(data: np.ndarray, element_type: str = "MET_SHORT") -> bytes:
    n_slices, rows, cols = data.shape
    dtype = mha_utils._ELEMENT_TYPE_DTYPES[element_type]
    header = "\n".join(
        [
            "ObjectType = Image",
            "NDims = 3",
            "TransformMatrix = 1 0 0 0 1 0 0 0 1",
            "Offset = 0 0 0",
            "ElementSpacing = 1 1 1",
            f"DimSize = {cols} {rows} {n_slices}",
            f"ElementType = {element_type}",
            "ElementDataFile = LOCAL",
            "",
        ]
    ).encode("ascii")
    return header + data.astype(dtype).tobytes()


def test_ingest_loose_dcm_file(isolated_uploads_dir):
    files = [_file_storage(SAMPLE_SERIES_FILES[0])]
    created_ids = upload_utils.ingest_upload(files, _CLINIC_ID)

    assert len(created_ids) == 1
    series_dir = isolated_uploads_dir / _CLINIC_ID / created_ids[0]
    assert series_dir.is_dir()
    assert (series_dir / "image-00000.dcm").exists()


def test_ingest_zip_with_one_series(isolated_uploads_dir):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for f in SAMPLE_SERIES_FILES:
            zf.write(f, arcname=f.name)
    buf.seek(0)

    files = [FileStorage(stream=buf, filename="exame.zip")]
    created_ids = upload_utils.ingest_upload(files, _CLINIC_ID)

    assert len(created_ids) == 1
    series_dir = isolated_uploads_dir / _CLINIC_ID / created_ids[0]
    assert len(list(series_dir.glob("*.dcm"))) == len(SAMPLE_SERIES_FILES)


def test_ingest_rejects_zip_slip(isolated_uploads_dir):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.write(SAMPLE_SERIES_FILES[0], arcname="../../evil.dcm")
    buf.seek(0)

    files = [FileStorage(stream=buf, filename="malicious.zip")]
    with pytest.raises(upload_utils.UploadError):
        upload_utils.ingest_upload(files, _CLINIC_ID)

    escaped_path = isolated_uploads_dir.parent.parent / "evil.dcm"
    assert not escaped_path.exists()


def test_ingest_no_files_raises_upload_error(isolated_uploads_dir):
    with pytest.raises(upload_utils.UploadError):
        upload_utils.ingest_upload([], _CLINIC_ID)


def test_ingest_with_anonymize_clears_patient_tags(isolated_uploads_dir):
    files = [_file_storage(SAMPLE_SERIES_FILES[0])]
    created_ids = upload_utils.ingest_upload(files, _CLINIC_ID, anonymize=True)

    series_dir = isolated_uploads_dir / _CLINIC_ID / created_ids[0]
    saved = pydicom.dcmread(series_dir / "image-00000.dcm")
    assert str(saved.PatientName) == ""
    assert str(saved.PatientID) == ""
    assert str(saved.PatientBirthDate) == ""


def test_ingest_without_anonymize_keeps_patient_tags(isolated_uploads_dir):
    original = pydicom.dcmread(SAMPLE_SERIES_FILES[0])
    files = [_file_storage(SAMPLE_SERIES_FILES[0])]
    created_ids = upload_utils.ingest_upload(files, _CLINIC_ID, anonymize=False)

    series_dir = isolated_uploads_dir / _CLINIC_ID / created_ids[0]
    saved = pydicom.dcmread(series_dir / "image-00000.dcm")
    assert str(saved.PatientID) == str(original.PatientID)


def test_ingest_mha_only_creates_series(isolated_uploads_dir):
    data = np.arange(2 * 4 * 4, dtype=np.int16).reshape(2, 4, 4)
    files = [FileStorage(stream=io.BytesIO(_mha_bytes(data)), filename="volume.mha")]
    created_ids = upload_utils.ingest_upload(files, _CLINIC_ID)

    assert len(created_ids) == 1
    series_dir = isolated_uploads_dir / _CLINIC_ID / created_ids[0]
    assert len(list(series_dir.glob("*.dcm"))) == 2


def test_ingest_mixed_dicom_and_mha_do_not_collide(isolated_uploads_dir):
    data = np.zeros((2, 3, 3), dtype=np.int16)
    files = [
        _file_storage(SAMPLE_SERIES_FILES[0]),
        FileStorage(stream=io.BytesIO(_mha_bytes(data)), filename="volume.mha"),
    ]
    created_ids = upload_utils.ingest_upload(files, _CLINIC_ID)

    assert len(created_ids) == 2
    assert len(set(created_ids)) == 2  # sem colisão de series_id entre os dois tipos
    for series_id in created_ids:
        assert (isolated_uploads_dir / _CLINIC_ID / series_id).is_dir()
