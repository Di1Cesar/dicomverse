"""Ingestão de arquivos DICOM enviados pelo usuário via upload web.

Aceita arquivos .dcm soltos e/ou um .zip contendo uma ou mais séries. Os
arquivos são separados automaticamente por SeriesInstanceUID e gravados em
uploads/<series_id>/image-XXXXX.dcm — o mesmo layout de assets/pacients — para
que toda a infraestrutura existente (galeria, PDF, pilha 3D, reconstrução)
funcione sem nenhuma mudança adicional.
"""
from __future__ import annotations

import os
import shutil
import time
import uuid
import zipfile
from pathlib import Path

import pydicom
from werkzeug.datastructures import FileStorage

from . import mesh_utils, pdf_utils, volume_utils
from .dicom_utils import RENDER_CACHE_DIR, UPLOADS_DIR, invalidate_series_cache

# Uploads são de qualquer visitante, sem login — não há como saber quando
# alguém "termina de usar" um envio. Expiração automática por idade é o
# jeito de não deixar disco/PHI acumulando para sempre (ver MELHORIAS.md).
UPLOAD_RETENTION_DAYS = int(os.environ.get("UPLOAD_RETENTION_DAYS", "30"))

_ANONYMIZE_TAGS = ("PatientName", "PatientID", "PatientBirthDate")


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


def _anonymize_and_save(src: Path, dest: Path) -> None:
    ds = pydicom.dcmread(src)
    for tag in _ANONYMIZE_TAGS:
        if tag in ds:
            setattr(ds, tag, "")
    ds.save_as(dest)
    src.unlink(missing_ok=True)


def ingest_upload(files: list[FileStorage], anonymize: bool = False) -> list[str]:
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
                dest = series_dir / f"image-{i:05d}.dcm"
                if anonymize:
                    _anonymize_and_save(src, dest)
                else:
                    shutil.move(str(src), dest)
            created_ids.append(series_id)

        invalidate_series_cache()
        return created_ids
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _delete_series_cache(series_id: str) -> None:
    """Remove todo cache em disco associado a uma série: renders, malhas,
    atlas de volume e PDF. Chamada tanto pela exclusão manual quanto pela
    expiração automática, para o cache não sobreviver ao upload que o gerou."""
    shutil.rmtree(RENDER_CACHE_DIR / series_id, ignore_errors=True)
    for cache_dir in (mesh_utils.CACHE_DIR, volume_utils.CACHE_DIR):
        for p in cache_dir.glob(f"{series_id}-*"):
            p.unlink(missing_ok=True)
    (pdf_utils.CACHE_DIR / f"{series_id}.pdf").unlink(missing_ok=True)


def delete_upload(series_id: str) -> bool:
    """Remove uma série enviada (arquivos + cache) do disco. Não mexe em
    assets/pacients — só aceita ids no formato gerado por ingest_upload."""
    if not series_id.startswith("upload-"):
        return False
    series_dir = UPLOADS_DIR / series_id
    if not series_dir.is_dir():
        return False
    shutil.rmtree(series_dir, ignore_errors=True)
    _delete_series_cache(series_id)
    invalidate_series_cache()
    return True


_last_purge_sweep = 0.0
_PURGE_SWEEP_INTERVAL_S = 60 * 60  # debounce: 1 sweep por hora, no máximo


def purge_expired_uploads(force: bool = False) -> None:
    """Varre uploads/ e apaga séries com mais de UPLOAD_RETENTION_DAYS dias
    (mtime do diretório), junto com o cache correspondente. Chamada no início
    de rotas de tráfego comum (index/upload) em vez de por um agendador
    dedicado — o debounce evita custar um stat() por diretório a cada request."""
    global _last_purge_sweep
    now = time.time()
    if not force and (now - _last_purge_sweep) < _PURGE_SWEEP_INTERVAL_S:
        return
    _last_purge_sweep = now

    if not UPLOADS_DIR.exists():
        return
    cutoff = now - UPLOAD_RETENTION_DAYS * 86400
    deleted_any = False
    for series_dir in UPLOADS_DIR.iterdir():
        if not series_dir.is_dir() or series_dir.name.startswith("_"):
            continue
        if series_dir.stat().st_mtime < cutoff:
            shutil.rmtree(series_dir, ignore_errors=True)
            _delete_series_cache(series_dir.name)
            deleted_any = True
    if deleted_any:
        invalidate_series_cache()
