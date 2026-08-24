from __future__ import annotations

import socket
import threading
from contextlib import closing

import pytest
from werkzeug.serving import make_server

from app import create_app


def _free_port() -> int:
    with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def live_server():
    """Sobe a app de verdade num thread/porta efêmera, para os testes de
    navegador exercitarem o fluxo real (rotas + templates + JS), não uma
    versão mockada."""
    app = create_app()
    port = _free_port()
    server = make_server("127.0.0.1", port, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.shutdown()
        thread.join(timeout=5)
