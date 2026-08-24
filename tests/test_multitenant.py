"""Isolamento entre clínicas: o requisito central do login multi-tenant.
Sem esses três comportamentos, uma clínica enxergaria dado de paciente de
outra — cobre exatamente o que está descrito em MELHORIAS.md/o plano
aprovado, não uma checklist genérica de auth."""
from __future__ import annotations

import io
import re

from .conftest import SAMPLE_SERIES_FILES


def test_unauthenticated_request_redirects_to_login(client):
    resp = client.get("/", follow_redirects=False)
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]


def test_invalid_login_is_rejected(client):
    resp = client.post("/login", data={"email": "naoexiste@x.com", "password": "errada"})
    assert resp.status_code == 401
    assert "inválidos" in resp.get_data(as_text=True)


def test_login_then_logout_gate(client):
    resp = client.post("/login", data={"email": "a@a.com", "password": "senha123"}, follow_redirects=True)
    assert resp.status_code == 200
    assert "Clinica A" in resp.get_data(as_text=True)

    client.post("/logout")
    resp = client.get("/upload", follow_redirects=False)
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]


def test_clinic_cannot_see_another_clinics_upload(client):
    client.post("/login", data={"email": "a@a.com", "password": "senha123"})

    resp = client.post(
        "/upload",
        data={
            "files": [
                (io.BytesIO(p.read_bytes()), p.name) for p in SAMPLE_SERIES_FILES
            ]
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    match = re.search(r"/series/(upload-[\w-]+)", resp.get_data(as_text=True))
    assert match, "upload não gerou link de série na página de resultado"
    series_id = match.group(1)

    # visível pra quem enviou (clínica A)
    home_a = client.get("/").get_data(as_text=True)
    assert series_id in home_a

    client.post("/logout")
    client.post("/login", data={"email": "b@b.com", "password": "senha123"})

    # invisível pra outra clínica (B), mesmo sabendo o series_id exato
    home_b = client.get("/").get_data(as_text=True)
    assert series_id not in home_b
    assert client.get(f"/series/{series_id}").status_code == 404

    # dado de exemplo continua visível a ambas
    assert "series-00000" in home_b
