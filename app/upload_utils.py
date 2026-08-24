"""Ingestão de arquivos DICOM enviados pelo usuário via upload web.

Aceita arquivos .dcm soltos e/ou um .zip contendo uma ou mais séries. Os
arquivos são separados automaticamente por SeriesInstanceUID e gravados em
uploads/<series_id>/image-XXXXX.dcm — o mesmo layout de assets/pacients — para
que toda a infraestrutura existente (galeria, PDF, pilha 3D, reconstrução)
funcione sem nenhuma mudança adicional.
"""
from __future__ import annotations

import shutil
import uuid
import zipfile
from pathlib import Path

import pydicom
from werkzeug.datastructures import FileStorage

from .dicom_utils import UPLOADS_DIR, invalidate_series_cache


class UploadError(ValueError):
    """Erro do usuário (upload vazio, sem DICOM válido, etc.) — vira 400 na rota."""


def _is_dicom_file(path: Path) -> bool:
    try:
        pydicom.dcmread(path, stop_before_pixels=True)
        return True
    except Exception:
        return False


def _safe_extract_zip(zip_path: Path, dest: Path) -> None:
    dest_resolved = dest.resolve()
    with zipfile.ZipFile(zip_path) as zf:
        for member in zf.infolist():
            if member.is_dir():
                continue
            target = (dest / member.filename).resolve()
            if dest_resolved not in target.parents and target != dest_resolved:
                continue  # zip-slip: ignora entradas que tentam escapar da pasta de destino
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)


def _instance_sort_key(path: Path):
    try:
        ds = pydicom.dcmread(path, stop_before_pixels=True)
        instance = getattr(ds, "InstanceNumber", None)
    except Exception:
        instance = None
    return (instance is None, instance if instance is not None else 0, path.name)


def ingest_upload(files: list[FileStorage]) -> list[str]:
    """Recebe os FileStorage do formulário, grava cada série detectada em
    uploads/<id>/ e devolve a lista dos series_id criados."""
    files = [f for f in files if f and f.filename]
    if not files:
        raise UploadError("Nenhum arquivo enviado.")

    batch_id = uuid.uuid4().hex[:10]
    staging = UPLOADS_DIR / f"_staging-{batch_id}"
    staging.mkdir(parents=True, exist_ok=True)

    try:
        for f in files:
            if f.filename.lower().endswith(".zip"):
                tmp_zip = staging / f"upload-{uuid.uuid4().hex[:8]}.zip"
                f.save(tmp_zip)
                _safe_extract_zip(tmp_zip, staging)
                tmp_zip.unlink(missing_ok=True)
            else:
                f.save(staging / f"{uuid.uuid4().hex[:8]}-{Path(f.filename).name}")

        candidates = [p for p in staging.rglob("*") if p.is_file()]
        dicom_files = [p for p in candidates if _is_dicom_file(p)]
        if not dicom_files:
            raise UploadError(
                f"Nenhum arquivo DICOM válido encontrado entre os {len(candidates)} arquivo(s) enviados. "
                "Envie arquivos .dcm ou um .zip contendo-os."
            )

        groups: dict[str, list[Path]] = {}
        for p in dicom_files:
            ds = pydicom.dcmread(p, stop_before_pixels=True)
            uid = str(getattr(ds, "SeriesInstanceUID", "") or "sem-identificador")
            groups.setdefault(uid, []).append(p)

        created_ids = []
        for index, group_files in enumerate(groups.values()):
            group_files.sort(key=_instance_sort_key)

            series_id = f"upload-{batch_id}-{index:02d}"
            series_dir = UPLOADS_DIR / series_id
            series_dir.mkdir(parents=True, exist_ok=True)
            for i, src in enumerate(group_files):
                shutil.move(str(src), series_dir / f"image-{i:05d}.dcm")
            created_ids.append(series_id)

        invalidate_series_cache()
        return created_ids
    finally:
        shutil.rmtree(staging, ignore_errors=True)
