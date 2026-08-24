"""Detecção de fratura óssea via workflow do Roboflow (inference-sdk).

Feature experimental: chama um serviço externo (Roboflow Serverless),
então exige credenciais próprias da conta Roboflow. Nada disso é
hardcoded — tudo vem de variáveis de ambiente, e a rota correspondente
devolve 503 com uma mensagem clara quando elas não estão configuradas,
em vez de quebrar a aplicação inteira na inicialização.
"""
from __future__ import annotations

import os
from pathlib import Path

from inference_sdk import InferenceHTTPClient

ROBOFLOW_API_URL = os.environ.get("ROBOFLOW_API_URL", "https://serverless.roboflow.com")
ROBOFLOW_API_KEY = os.environ.get("ROBOFLOW_API_KEY")
ROBOFLOW_WORKSPACE = os.environ.get("ROBOFLOW_WORKSPACE")
ROBOFLOW_WORKFLOW_ID = os.environ.get("ROBOFLOW_WORKFLOW_ID")

# Classes do workflow de fratura configurado no Roboflow (ver prompt original).
FRACTURE_CLASSES = (
    "Avulsion fracture, Comminuted fracture, Compression-Crush fracture, "
    "Fracture Dislocation, Greenstick fracture"
)

_client: InferenceHTTPClient | None = None


class FractureDetectionUnavailable(RuntimeError):
    """Credenciais/config do Roboflow ausentes — vira 503 na rota."""


def is_configured() -> bool:
    return bool(ROBOFLOW_API_KEY and ROBOFLOW_WORKSPACE and ROBOFLOW_WORKFLOW_ID)


def _get_client() -> InferenceHTTPClient:
    global _client
    if not is_configured():
        raise FractureDetectionUnavailable(
            "Detecção de fratura não configurada: defina ROBOFLOW_API_KEY, "
            "ROBOFLOW_WORKSPACE e ROBOFLOW_WORKFLOW_ID no ambiente."
        )
    if _client is None:
        _client = InferenceHTTPClient(api_url=ROBOFLOW_API_URL, api_key=ROBOFLOW_API_KEY)
    return _client


def detect_fracture(image_path: str | Path) -> dict:
    """Roda o workflow do Roboflow sobre uma imagem já renderizada em disco
    (PNG do corte, ver app/dicom_utils.get_or_build_png) e devolve o primeiro
    resultado. run_workflow() devolve uma lista (um item por imagem de
    entrada) — aqui só mandamos uma."""
    client = _get_client()
    results = client.run_workflow(
        workspace_name=ROBOFLOW_WORKSPACE,
        workflow_id=ROBOFLOW_WORKFLOW_ID,
        images={"image": str(image_path)},
        parameters={"classes": FRACTURE_CLASSES},
        use_cache=True,
    )
    return results[0] if results else {}


def extract_predictions(result: dict) -> list[dict]:
    """Best-effort: workflows do Roboflow têm saída customizável por conta,
    então não há um schema único garantido. Procura recursivamente por
    listas de dicts com 'class'/'confidence' (formato padrão de detecção do
    Roboflow) para render simples na UI; o JSON bruto fica sempre disponível
    também, para os casos em que essa heurística não encontra nada."""
    found: list[dict] = []

    def _walk(node):
        if isinstance(node, dict):
            if "class" in node and "confidence" in node:
                found.append(node)
            else:
                for value in node.values():
                    _walk(value)
        elif isinstance(node, list):
            for item in node:
                _walk(item)

    _walk(result)
    return found
