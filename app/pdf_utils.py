"""Geração de PDF a partir de séries DICOM, com cache em disco."""
from __future__ import annotations

import io
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

from . import dicom_utils, jobs
from .dicom_utils import SeriesInfo

BASE_DIR = Path(__file__).resolve().parent.parent
CACHE_DIR = BASE_DIR / "cache" / "pdfs"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

STUDY_PDF_FILENAME = "estudo-completo.pdf"


def _draw_header_footer(c: canvas.Canvas, series: SeriesInfo, index: int, page_w: float, page_h: float) -> None:
    c.setFont("Helvetica-Bold", 10)
    c.drawString(15 * mm, page_h - 12 * mm, f"Paciente: {series.patient_name}  |  ID: {series.patient_id or 'N/A'}")
    c.setFont("Helvetica", 9)
    c.drawString(
        15 * mm,
        page_h - 18 * mm,
        f"Série: {series.series_description}  |  Modalidade: {series.modality}  |  Estudo: {series.study_date}",
    )
    c.setFont("Helvetica", 8)
    c.drawRightString(page_w - 15 * mm, 10 * mm, f"Imagem {index + 1} de {series.file_count}")
    c.drawString(15 * mm, 10 * mm, series.series_id)


def _draw_image(c: canvas.Canvas, image, page_w: float, page_h: float) -> None:
    top_margin = 24 * mm
    bottom_margin = 16 * mm
    side_margin = 15 * mm
    avail_w = page_w - 2 * side_margin
    avail_h = page_h - top_margin - bottom_margin

    img_w, img_h = image.size
    scale = min(avail_w / img_w, avail_h / img_h)
    draw_w, draw_h = img_w * scale, img_h * scale
    x = (page_w - draw_w) / 2
    y = bottom_margin + (avail_h - draw_h) / 2

    buf = io.BytesIO()
    image.save(buf, format="PNG")
    buf.seek(0)
    from reportlab.lib.utils import ImageReader

    c.drawImage(ImageReader(buf), x, y, width=draw_w, height=draw_h)


def build_series_pdf(series: SeriesInfo) -> bytes:
    page_w, page_h = A4
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)

    c.setTitle(f"{series.series_description} - {series.series_id}")

    for index, file_path in enumerate(series.files):
        image = dicom_utils.load_image(file_path)
        _draw_image(c, image, page_w, page_h)
        _draw_header_footer(c, series, index, page_w, page_h)
        c.showPage()

    c.save()
    return buf.getvalue()


def _write_cache_atomic(cache_path: Path, data: bytes) -> None:
    """Escreve num arquivo temporário e troca pro nome final com rename
    atômico — sem isso, is_series_pdf_cached()/is_study_pdf_cached()
    (checadas pela rota de status que o frontend faz polling) podiam ver o
    arquivo como "pronto" antes do write_bytes() de um PDF de dezenas de MB
    terminar de gravar, servindo um download truncado (mesma causa do bug
    de malha corrompida corrigido em mesh_utils.py)."""
    tmp_path = cache_path.with_name(cache_path.name + ".tmp")
    try:
        tmp_path.write_bytes(data)
        tmp_path.replace(cache_path)
    finally:
        tmp_path.unlink(missing_ok=True)


def get_or_build_series_pdf(series: SeriesInfo, force: bool = False) -> bytes:
    cache_path = CACHE_DIR / f"{series.series_id}.pdf"
    if cache_path.exists() and not force:
        return cache_path.read_bytes()
    data = build_series_pdf(series)
    _write_cache_atomic(cache_path, data)
    return data


def build_study_pdf(all_series: list[SeriesInfo]) -> bytes:
    page_w, page_h = A4
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    if all_series:
        c.setTitle(f"Estudo - {all_series[0].study_description or all_series[0].patient_id}")

    for series in all_series:
        for index, file_path in enumerate(series.files):
            image = dicom_utils.load_image(file_path)
            _draw_image(c, image, page_w, page_h)
            _draw_header_footer(c, series, index, page_w, page_h)
            c.showPage()

    c.save()
    return buf.getvalue()


def get_or_build_study_pdf(all_series: list[SeriesInfo], force: bool = False) -> bytes:
    cache_path = CACHE_DIR / STUDY_PDF_FILENAME
    if cache_path.exists() and not force:
        return cache_path.read_bytes()
    data = build_study_pdf(all_series)
    _write_cache_atomic(cache_path, data)
    return data


def is_series_pdf_cached(series: SeriesInfo) -> bool:
    return (CACHE_DIR / f"{series.series_id}.pdf").exists()


def start_series_pdf_build(series: SeriesInfo) -> None:
    """Dispara a geração do PDF em background se ainda não estiver cacheado
    nem em andamento. Não bloqueia — chamada pela rota de status, que o
    frontend faz polling até is_series_pdf_cached() virar True."""
    if is_series_pdf_cached(series):
        return
    jobs.start_once(f"pdf-series-{series.series_id}", lambda: get_or_build_series_pdf(series))


def is_study_pdf_cached() -> bool:
    return (CACHE_DIR / STUDY_PDF_FILENAME).exists()


def start_study_pdf_build(all_series: list[SeriesInfo]) -> None:
    if is_study_pdf_cached():
        return
    jobs.start_once("pdf-study", lambda: get_or_build_study_pdf(all_series))
