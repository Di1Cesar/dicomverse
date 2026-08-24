"""Fila simples em memória para builds pesados (PDF, malha 3D) que não devem
bloquear a thread da requisição. Sem Redis/Celery: um ThreadPoolExecutor de
processo único já resolve o volume de uso deste app (visitante ocasional via
ngrok, não uma fila de produção com múltiplos workers)."""
from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

logger = logging.getLogger(__name__)

_executor = ThreadPoolExecutor(max_workers=2)
_in_progress: set[str] = set()
_lock = threading.Lock()


def start_once(key: str, build_fn: Callable[[], None]) -> None:
    """Dispara build_fn em background, a menos que já haja uma build em
    andamento para essa key — evita duas requisições concorrentes gerarem o
    mesmo PDF/malha em paralelo. Não bloqueia; quem chama descobre o
    resultado voltando a checar se o cache em disco existe. Uma exceção em
    build_fn não derruba nada, mas fica logada — sem isso, um job que sempre
    falha (ex.: bug na exportação) fica girando pra sempre em silêncio: o
    arquivo de cache nunca aparece, o polling do frontend nunca termina, e
    não sobra rastro nenhum pra investigar."""
    with _lock:
        if key in _in_progress:
            return
        _in_progress.add(key)

    def _run() -> None:
        try:
            build_fn()
        except Exception:
            logger.exception("Job em background falhou (key=%s)", key)
        finally:
            with _lock:
                _in_progress.discard(key)

    _executor.submit(_run)
