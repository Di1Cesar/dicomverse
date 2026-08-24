from __future__ import annotations

from pathlib import Path

import pytest

ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets" / "pacients"

# series-00000 é a menor amostra do repo (2 cortes, ~5.5MB) — rápida o
# bastante para rodar em todo test sem virar o gargalo da suíte.
SAMPLE_SERIES_DIR = ASSETS_DIR / "series-00000"
SAMPLE_SERIES_FILES = sorted(SAMPLE_SERIES_DIR.glob("*.dcm"))


@pytest.fixture()
def sample_dcm_path() -> Path:
    return SAMPLE_SERIES_FILES[0]


@pytest.fixture()
def sample_dcm_bytes(sample_dcm_path: Path) -> bytes:
    return sample_dcm_path.read_bytes()
