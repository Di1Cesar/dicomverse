"""Fixtures compartilhadas. Isola cada teste que grava em disco num diretório
temporário próprio — nunca toca em uploads/, cache/ ou clinics.db reais (este
app vai guardar dado de paciente de verdade, então teste nenhum pode escrever
em cima de dado real). Testes puramente de leitura sobre assets/pacients
(dado de exemplo estático, não sensível) usam o caminho real direto."""
from __future__ import annotations

import shutil
from datetime import datetime, timezone
from pathlib import Path

import pytest
from werkzeug.security import generate_password_hash

_SAMPLE_SERIES_DIR = Path(__file__).resolve().parent.parent / "assets" / "pacients" / "series-00000"
SAMPLE_SERIES_FILES = sorted(_SAMPLE_SERIES_DIR.glob("*.dcm"))


@pytest.fixture
def sample_dcm_path() -> Path:
    return SAMPLE_SERIES_FILES[0]


@pytest.fixture
def app(tmp_path, monkeypatch):
    """App Flask completo com storage e banco isolados em tmp_path, e duas
    clínicas de teste já provisionadas — para os testes de rota/login/
    isolamento multi-tenant (ver test_multitenant.py)."""
    from app import dicom_utils, upload_utils
    from app import db as db_module

    patients_dir = tmp_path / "assets" / "pacients"
    uploads_dir = tmp_path / "uploads"
    render_cache_dir = tmp_path / "cache" / "renders"
    uploads_dir.mkdir(parents=True)
    render_cache_dir.mkdir(parents=True)
    shutil.copytree(_SAMPLE_SERIES_DIR, patients_dir / "series-00000")

    # dicom_utils.py e upload_utils.py importam UPLOADS_DIR/RENDER_CACHE_DIR
    # com "from .dicom_utils import X" — isso cria um nome próprio em cada
    # módulo, então os dois precisam ser trocados, não só o de dicom_utils.
    monkeypatch.setattr(dicom_utils, "PATIENTS_DIR", patients_dir)
    monkeypatch.setattr(dicom_utils, "UPLOADS_DIR", uploads_dir)
    monkeypatch.setattr(dicom_utils, "RENDER_CACHE_DIR", render_cache_dir)
    monkeypatch.setattr(dicom_utils, "_series_cache", {})
    monkeypatch.setattr(upload_utils, "UPLOADS_DIR", uploads_dir)
    monkeypatch.setattr(upload_utils, "RENDER_CACHE_DIR", render_cache_dir)
    monkeypatch.setattr(db_module, "DB_PATH", tmp_path / "clinics.db")

    from app.web import create_app

    flask_app = create_app()
    flask_app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)

    now = datetime.now(timezone.utc).isoformat()
    with flask_app.app_context():
        conn = db_module.get_db()
        conn.execute("INSERT INTO clinics (id, name, created_at) VALUES (?, ?, ?)", ("clinica-a", "Clinica A", now))
        conn.execute("INSERT INTO clinics (id, name, created_at) VALUES (?, ?, ?)", ("clinica-b", "Clinica B", now))
        conn.execute(
            "INSERT INTO users (clinic_id, email, password_hash, created_at) VALUES (?, ?, ?, ?)",
            ("clinica-a", "a@a.com", generate_password_hash("senha123"), now),
        )
        conn.execute(
            "INSERT INTO users (clinic_id, email, password_hash, created_at) VALUES (?, ?, ?, ?)",
            ("clinica-b", "b@b.com", generate_password_hash("senha123"), now),
        )
        conn.commit()

    yield flask_app


@pytest.fixture
def client(app):
    return app.test_client()
