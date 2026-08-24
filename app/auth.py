"""Login por clínica: sessão assinada nativa do Flask (sem estado no
servidor) + hash de senha do werkzeug (já é dependência do Flask, sem lib
nova). Guarda por before_request com allowlist — nega por padrão, pra não
depender de lembrar @login_required em cada uma das rotas de série/upload."""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone

import click
from flask import Flask, g, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from . import db

_ALLOWLIST_PREFIXES = ("/static/",)
_ALLOWLIST_ENDPOINTS = {"login", "login_submit", "static"}

# Limite de tentativas de login: em memória, mesmo estilo do lock/dict do
# jobs.py. PHI real atrás de senha única por usuário merece isso, mesmo sem
# fila de produção por trás.
_MAX_ATTEMPTS = 8
_WINDOW_SECONDS = 300
_attempts: dict[str, list[float]] = {}
_attempts_lock = threading.Lock()


def _rate_limited(key: str) -> bool:
    now = time.time()
    with _attempts_lock:
        recent = [t for t in _attempts.get(key, []) if now - t < _WINDOW_SECONDS]
        _attempts[key] = recent
        return len(recent) >= _MAX_ATTEMPTS


def _record_attempt(key: str) -> None:
    with _attempts_lock:
        _attempts.setdefault(key, []).append(time.time())


def _safe_next(path: str | None) -> str | None:
    """Só aceita caminho relativo dentro do próprio app — 'next' vem de query
    string/form (controlável por quem monta o link de login), então sem isso
    seria um open redirect (ex.: next=https://site-falso.com)."""
    if not path or not path.startswith("/") or path.startswith("//"):
        return None
    return path


def login_user(user_row) -> None:
    session.clear()
    session["user_id"] = user_row["id"]
    session["clinic_id"] = user_row["clinic_id"]
    session.permanent = True


def logout_user() -> None:
    session.clear()


def current_clinic_id() -> str | None:
    return session.get("clinic_id")


def _load_current_clinic() -> None:
    clinic_id = session.get("clinic_id")
    if clinic_id is None:
        return
    row = db.get_db().execute("SELECT name FROM clinics WHERE id = ?", (clinic_id,)).fetchone()
    g.clinic_name = row["name"] if row else None


def register_auth(app: Flask) -> None:
    @app.before_request
    def _require_login():
        if request.path.startswith(_ALLOWLIST_PREFIXES) or (request.endpoint in _ALLOWLIST_ENDPOINTS):
            return None
        if session.get("user_id") is None:
            return redirect(url_for("login", next=request.path))
        _load_current_clinic()
        return None

    @app.get("/login")
    def login():
        next_path = _safe_next(request.args.get("next"))
        return render_template("login.html", error=None, next_path=next_path)

    @app.post("/login")
    def login_submit():
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        next_path = _safe_next(request.form.get("next"))
        rate_key = f"{email}:{request.remote_addr}"

        if _rate_limited(rate_key):
            return render_template("login.html", error="Muitas tentativas. Aguarde alguns minutos.", next_path=next_path), 429

        row = db.get_db().execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        if row is None or not check_password_hash(row["password_hash"], password):
            _record_attempt(rate_key)
            return render_template("login.html", error="E-mail ou senha inválidos.", next_path=next_path), 401

        login_user(row)
        return redirect(next_path or url_for("index"))

    @app.post("/logout")
    def logout():
        logout_user()
        return redirect(url_for("login"))

    @app.cli.command("create-clinic")
    @click.argument("clinic_id")
    @click.argument("clinic_name")
    @click.argument("email")
    @click.option("--password", prompt=True, hide_input=True, confirmation_prompt=True)
    def create_clinic_command(clinic_id, clinic_name, email, password):
        """Cria uma clínica e o primeiro usuário.

        Uso: flask --app run create-clinic <id> <nome> <email> [--password SENHA]
        Sem --password, pede a senha interativamente (com confirmação)."""
        clinic_id = clinic_id.strip()
        clinic_name = clinic_name.strip()
        email = email.strip().lower()

        if not clinic_id or not clinic_name or not email or not password:
            print("Todos os campos são obrigatórios.")
            return

        now = datetime.now(timezone.utc).isoformat()
        conn = db.get_db()
        try:
            conn.execute("INSERT INTO clinics (id, name, created_at) VALUES (?, ?, ?)", (clinic_id, clinic_name, now))
            conn.execute(
                "INSERT INTO users (clinic_id, email, password_hash, created_at) VALUES (?, ?, ?, ?)",
                (clinic_id, email, generate_password_hash(password), now),
            )
            conn.commit()
        except Exception as exc:
            conn.rollback()
            print(f"Falha ao criar clínica/usuário: {exc}")
            return
        print(f"Clínica '{clinic_id}' e usuário '{email}' criados.")
