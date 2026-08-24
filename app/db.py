"""Banco sqlite3 puro (sem ORM) para identidade: só clínicas e usuários.
Dado clínico continua em arquivo (ver dicom_utils.py) — este banco existe só
para login e o mapeamento usuário -> clínica."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from flask import Flask, g

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "clinics.db"
SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


def _close_db(_exc: BaseException | None = None) -> None:
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db(app: Flask) -> None:
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        conn.commit()
    finally:
        conn.close()
    app.teardown_appcontext(_close_db)
