from __future__ import annotations

import socket
import threading
from contextlib import closing
from datetime import datetime, timezone

import pytest
from werkzeug.security import generate_password_hash
from werkzeug.serving import make_server

TEST_EMAIL = "e2e@e2e.com"
TEST_PASSWORD = "e2e-senha"


def _free_port() -> int:
    with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def live_server(tmp_path_factory, monkeypatch_module):
    """Sobe a app de verdade num thread/porta efêmera, para os testes de
    navegador exercitarem o fluxo real (rotas + templates + JS), não uma
    versão mockada.

    Só uploads/cache/banco ficam isolados em diretório temporário — os
    dados de exemplo continuam apontando pro assets/pacients real (é
    conteúdo estático e não sensível, copiar as centenas de arquivos da
    série de 267 cortes usada aqui a cada rodada seria puro desperdício)."""
    from app import dicom_utils, upload_utils
    from app import db as db_module
    from app.web import create_app

    tmp_path = tmp_path_factory.mktemp("e2e")
    uploads_dir = tmp_path / "uploads"
    render_cache_dir = tmp_path / "cache" / "renders"
    uploads_dir.mkdir(parents=True)
    render_cache_dir.mkdir(parents=True)

    monkeypatch_module.setattr(dicom_utils, "UPLOADS_DIR", uploads_dir)
    monkeypatch_module.setattr(dicom_utils, "RENDER_CACHE_DIR", render_cache_dir)
    monkeypatch_module.setattr(upload_utils, "UPLOADS_DIR", uploads_dir)
    monkeypatch_module.setattr(upload_utils, "RENDER_CACHE_DIR", render_cache_dir)
    monkeypatch_module.setattr(db_module, "DB_PATH", tmp_path / "clinics.db")

    app = create_app()

    with app.app_context():
        conn = db_module.get_db()
        now = datetime.now(timezone.utc).isoformat()
        conn.execute("INSERT INTO clinics (id, name, created_at) VALUES (?, ?, ?)", ("e2e-clinic", "E2E", now))
        conn.execute(
            "INSERT INTO users (clinic_id, email, password_hash, created_at) VALUES (?, ?, ?, ?)",
            ("e2e-clinic", TEST_EMAIL, generate_password_hash(TEST_PASSWORD), now),
        )
        conn.commit()

    port = _free_port()
    server = make_server("127.0.0.1", port, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.shutdown()
        thread.join(timeout=5)


@pytest.fixture(scope="module")
def monkeypatch_module():
    """monkeypatch padrão do pytest é por-teste (function-scoped); live_server
    é module-scoped (um servidor só pra todos os testes do arquivo), então
    precisa da própria versão com escopo de módulo."""
    from _pytest.monkeypatch import MonkeyPatch

    mp = MonkeyPatch()
    yield mp
    mp.undo()


def login(page, base_url: str) -> None:
    page.goto(f"{base_url}/login")
    page.fill("#email", TEST_EMAIL)
    page.fill("#password", TEST_PASSWORD)
    page.click('button[type="submit"]')
    page.wait_for_load_state("domcontentloaded")
