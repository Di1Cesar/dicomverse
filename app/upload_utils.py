"""Ingestão de arquivos DICOM (e .mha) enviados pelo usuário via upload web.

Aceita arquivos .dcm soltos, .mha (volume único — ver app/mha_utils.py) e/ou
um .zip contendo qualquer mistura dos dois. DICOM é separado automaticamente
por SeriesInstanceUID; cada .mha vira uma série própria (já é um volume 3D
inteiro, convertido para DICOM sintético na hora). Tudo grava em
uploads/<clinic_id>/<series_id>/image-XXXXX.dcm — o dono de cada série é o
próprio caminho no disco (mesma lógica que já distinguia dado de exemplo de
upload), não uma tabela separada que precisaria ficar sincronizada com o
filesystem.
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

from . import mesh_utils, mha_utils, pdf_utils, volume_utils
from .dicom_utils import RENDER_CACHE_DIR, UPLOADS_DIR, get_series, invalidate_series_cache

# Não há como saber quando uma clínica "termina de usar" um envio. Expiração
# automática por idade é o jeito de não deixar disco/PHI acumulando para
# sempre (ver MELHORIAS.md).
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


def ingest_upload(files: list[FileStorage], clinic_id: str, anonymize: bool = False) -> list[str]:
    """Recebe os FileStorage do formulário, grava cada série detectada em
    uploads/<clinic_id>/<id>/ e devolve a lista dos series_id criados."""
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
        mha_files = [p for p in candidates if mha_utils.is_mha_file(p)]
        if not dicom_files and not mha_files:
            raise UploadError(
                f"Nenhum arquivo DICOM ou .mha válido encontrado entre os {len(candidates)} arquivo(s) enviados. "
                "Envie arquivos .dcm/.mha ou um .zip contendo-os."
            )

        groups: dict[str, list[Path]] = {}
        for p in dicom_files:
            ds = pydicom.dcmread(p, stop_before_pixels=True)
            uid = str(getattr(ds, "SeriesInstanceUID", "") or "sem-identificador")
            groups.setdefault(uid, []).append(p)

        created_ids = []
        # Contador compartilhado entre séries DICOM (agrupadas por
        # SeriesInstanceUID) e arquivos .mha (um arquivo = uma série, sem
        # agrupamento) — um envio misto com os dois tipos não pode gerar o
        # mesmo series_id duas vezes.
        index = 0
        for group_files in groups.values():
            group_files.sort(key=_instance_sort_key)

            series_id = f"upload-{batch_id}-{index:02d}"
            series_dir = UPLOADS_DIR / clinic_id / series_id
            series_dir.mkdir(parents=True, exist_ok=True)
            for i, src in enumerate(group_files):
                dest = series_dir / f"image-{i:05d}.dcm"
                if anonymize:
                    _anonymize_and_save(src, dest)
                else:
                    shutil.move(str(src), dest)
            created_ids.append(series_id)
            index += 1

        for mha_path in mha_files:
            series_id = f"upload-{batch_id}-{index:02d}"
            series_dir = UPLOADS_DIR / clinic_id / series_id
            try:
                mha_utils.convert_mha_to_dicom_series(mha_path, series_dir, series_description=mha_path.stem)
            except mha_utils.MhaError as exc:
                shutil.rmtree(series_dir, ignore_errors=True)
                raise UploadError(f"Falha ao ler {mha_path.name}: {exc}") from exc
            created_ids.append(series_id)
            index += 1

        invalidate_series_cache(clinic_id)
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


def delete_upload(series_id: str, clinic_id: str) -> bool:
    """Remove uma série enviada (arquivos + cache) do disco. Confirma que a
    série pertence a clinic_id antes de apagar — não mexe em assets/pacients
    nem em série de outra clínica."""
    series = get_series(series_id, clinic_id)
    if series is None or not series.is_upload:
        return False
    shutil.rmtree(series.path, ignore_errors=True)
    _delete_series_cache(series_id)
    invalidate_series_cache(clinic_id)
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
    affected_clinics: set[str] = set()
    for clinic_dir in UPLOADS_DIR.iterdir():
        if not clinic_dir.is_dir() or clinic_dir.name.startswith("_"):
            continue
        for series_dir in clinic_dir.iterdir():
            if not series_dir.is_dir():
                continue
            if series_dir.stat().st_mtime < cutoff:
                shutil.rmtree(series_dir, ignore_errors=True)
                _delete_series_cache(series_dir.name)
                affected_clinics.add(clinic_dir.name)
    for clinic_id in affected_clinics:
        invalidate_series_cache(clinic_id)
