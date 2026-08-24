from __future__ import annotations

import io
import zipfile

import pydicom
import pytest
from werkzeug.datastructures import FileStorage

from app import upload_utils

from .conftest import SAMPLE_SERIES_FILES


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


def test_ingest_loose_dcm_file(isolated_uploads_dir):
    files = [_file_storage(SAMPLE_SERIES_FILES[0])]
    created_ids = upload_utils.ingest_upload(files)

    assert len(created_ids) == 1
    series_dir = isolated_uploads_dir / created_ids[0]
    assert series_dir.is_dir()
    assert (series_dir / "image-00000.dcm").exists()


def test_ingest_zip_with_one_series(isolated_uploads_dir):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for f in SAMPLE_SERIES_FILES:
            zf.write(f, arcname=f.name)
    buf.seek(0)

    files = [FileStorage(stream=buf, filename="exame.zip")]
    created_ids = upload_utils.ingest_upload(files)

    assert len(created_ids) == 1
    series_dir = isolated_uploads_dir / created_ids[0]
    assert len(list(series_dir.glob("*.dcm"))) == len(SAMPLE_SERIES_FILES)


def test_ingest_rejects_zip_slip(isolated_uploads_dir):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.write(SAMPLE_SERIES_FILES[0], arcname="../../evil.dcm")
    buf.seek(0)

    files = [FileStorage(stream=buf, filename="malicious.zip")]
    with pytest.raises(upload_utils.UploadError):
        upload_utils.ingest_upload(files)

    escaped_path = isolated_uploads_dir.parent.parent / "evil.dcm"
    assert not escaped_path.exists()


def test_ingest_no_files_raises_upload_error(isolated_uploads_dir):
    with pytest.raises(upload_utils.UploadError):
        upload_utils.ingest_upload([])


def test_ingest_with_anonymize_clears_patient_tags(isolated_uploads_dir):
    files = [_file_storage(SAMPLE_SERIES_FILES[0])]
    created_ids = upload_utils.ingest_upload(files, anonymize=True)

    series_dir = isolated_uploads_dir / created_ids[0]
    saved = pydicom.dcmread(series_dir / "image-00000.dcm")
    assert str(saved.PatientName) == ""
    assert str(saved.PatientID) == ""
    assert str(saved.PatientBirthDate) == ""


def test_ingest_without_anonymize_keeps_patient_tags(isolated_uploads_dir):
    original = pydicom.dcmread(SAMPLE_SERIES_FILES[0])
    files = [_file_storage(SAMPLE_SERIES_FILES[0])]
    created_ids = upload_utils.ingest_upload(files, anonymize=False)

    series_dir = isolated_uploads_dir / created_ids[0]
    saved = pydicom.dcmread(series_dir / "image-00000.dcm")
    assert str(saved.PatientID) == str(original.PatientID)
