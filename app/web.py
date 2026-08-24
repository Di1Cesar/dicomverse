"""Aplicação web Flask: visualização de séries DICOM e download em PDF."""
from __future__ import annotations

from flask import Flask, Response, abort, jsonify, redirect, render_template, request, send_file, url_for
from flask_wtf import CSRFProtect
import io
import os
import secrets
from datetime import timedelta
from pathlib import Path

from pipeline.dicom_to_mesh import PRESETS

from . import auth, db, dicom_utils, fracture_detection, mesh_utils, pdf_utils, upload_utils, volume_utils

_SECRET_KEY_FILE = Path(__file__).resolve().parent.parent / ".secret_key"


def _load_or_create_secret_key() -> str:
    """Chave persistida em disco (gitignorada): sem isso, cada restart do
    servidor invalidaria os CSRF tokens de qualquer formulário aberto."""
    if _SECRET_KEY_FILE.exists():
        return _SECRET_KEY_FILE.read_text(encoding="utf-8").strip()
    key = secrets.token_hex(32)
    _SECRET_KEY_FILE.write_text(key, encoding="utf-8")
    return key


def create_app() -> Flask:
    app = Flask(__name__, template_folder="../templates", static_folder="../static")
    app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024 * 1024  # 1 GiB por requisição de upload
    app.config["TEMPLATES_AUTO_RELOAD"] = True  # sem isso, templates ficam em cache mesmo sob waitress
    app.config["SECRET_KEY"] = _load_or_create_secret_key()
    # Exposto via túnel HTTPS (ngrok) carregando dado de paciente: cookie de
    # sessão só viaja em HTTPS por padrão. `app.debug` não serve pra decidir
    # isso aqui — em run.py o app é criado (create_app()) antes do --dev ser
    # lido, então app.debug sempre seria False neste ponto. Em vez disso, um
    # env var explícito pra quem realmente estiver testando em HTTP puro local.
    app.config["SESSION_COOKIE_SECURE"] = os.environ.get("DICOM_VIEWER_HTTP_DEV") != "1"
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=14)
    CSRFProtect(app)
    db.init_db(app)
    auth.register_auth(app)

    @app.get("/")
    def index():
        clinic_id = auth.current_clinic_id()
        upload_utils.purge_expired_uploads()
        all_series = dicom_utils.discover_series(clinic_id)
        uploaded_series = [s for s in all_series if s.is_upload]
        sample_series = [s for s in all_series if not s.is_upload]

        study_description = sample_series[0].study_description if sample_series else ""
        patient_name = sample_series[0].patient_name if sample_series else ""
        patient_id = sample_series[0].patient_id if sample_series else ""
        study_date = sample_series[0].study_date if sample_series else ""
        total_images = sum(s.file_count for s in sample_series)
        return render_template(
            "index.html",
            uploaded_series=uploaded_series,
            sample_series=sample_series,
            study_description=study_description,
            patient_name=patient_name,
            patient_id=patient_id,
            study_date=study_date,
            total_images=total_images,
        )

    @app.get("/upload")
    def upload_form():
        upload_utils.purge_expired_uploads()
        return render_template("upload.html", error=None)

    @app.post("/upload")
    def upload_submit():
        clinic_id = auth.current_clinic_id()
        files = request.files.getlist("files")
        anonymize = "anonymize" in request.form
        try:
            created_ids = upload_utils.ingest_upload(files, clinic_id, anonymize=anonymize)
        except upload_utils.UploadError as exc:
            return render_template("upload.html", error=str(exc)), 400

        created_series = [s for sid in created_ids if (s := dicom_utils.get_series(sid, clinic_id)) is not None]
        return render_template("upload_result.html", created_series=created_series)

    @app.errorhandler(413)
    def upload_too_large(_exc):
        return render_template("upload.html", error="Envio grande demais (limite de 1 GiB por vez)."), 413

    @app.post("/series/<series_id>/delete")
    def series_delete(series_id):
        upload_utils.delete_upload(series_id, auth.current_clinic_id())
        return redirect(url_for("index"))

    @app.get("/series/<series_id>")
    def series_view(series_id):
        series = dicom_utils.get_series(series_id, auth.current_clinic_id())
        if series is None:
            abort(404)
        return render_template("series.html", series=series)

    @app.get("/series/<series_id>/dcm/<int:index>")
    def series_dcm(series_id, index):
        series = dicom_utils.get_series(series_id, auth.current_clinic_id())
        if series is None or not (0 <= index < len(series.files)):
            abort(404)
        return send_file(series.files[index], mimetype="application/dicom")

    @app.get("/series/<series_id>/image/<int:index>.png")
    def series_image(series_id, index):
        series = dicom_utils.get_series(series_id, auth.current_clinic_id())
        if series is None or not (0 <= index < len(series.files)):
            abort(404)
        data = dicom_utils.get_or_build_png(f"{series_id}/full-{index}", series.files[index])
        return Response(data, mimetype="image/png")

    @app.get("/series/<series_id>/thumb/<int:index>.png")
    def series_thumb(series_id, index):
        series = dicom_utils.get_series(series_id, auth.current_clinic_id())
        if series is None or not (0 <= index < len(series.files)):
            abort(404)
        data = dicom_utils.get_or_build_png(f"{series_id}/thumb-{index}", series.files[index], max_size=220)
        return Response(data, mimetype="image/png")

    @app.get("/series/<series_id>/fracture/<int:index>")
    def series_fracture_detect(series_id, index):
        series = dicom_utils.get_series(series_id, auth.current_clinic_id())
        if series is None or not (0 <= index < len(series.files)):
            abort(404)
        if not fracture_detection.is_configured():
            return (
                jsonify(
                    error=(
                        "Detecção de fratura não configurada neste servidor "
                        "(defina ROBOFLOW_API_KEY, ROBOFLOW_WORKSPACE e ROBOFLOW_WORKFLOW_ID)."
                    )
                ),
                503,
            )

        cache_key = f"{series_id}/full-{index}"
        dicom_utils.get_or_build_png(cache_key, series.files[index])
        image_path = dicom_utils.RENDER_CACHE_DIR / f"{cache_key}.png"

        try:
            result = fracture_detection.detect_fracture(image_path)
        except fracture_detection.FractureDetectionUnavailable as exc:
            return jsonify(error=str(exc)), 503
        except Exception as exc:  # erro de rede/API do Roboflow, fora do nosso controle
            return jsonify(error=f"Falha ao consultar o Roboflow: {exc}"), 502

        return jsonify(result=result, predictions=fracture_detection.extract_predictions(result))

    @app.get("/series/<series_id>/pdf/status")
    def series_pdf_status(series_id):
        series = dicom_utils.get_series(series_id, auth.current_clinic_id())
        if series is None:
            abort(404)
        pdf_utils.start_series_pdf_build(series)
        return jsonify(ready=pdf_utils.is_series_pdf_cached(series))

    @app.get("/series/<series_id>/pdf")
    def series_pdf(series_id):
        series = dicom_utils.get_series(series_id, auth.current_clinic_id())
        if series is None:
            abort(404)
        data = pdf_utils.get_or_build_series_pdf(series)
        filename = f"{series.series_id}-{series.series_description}.pdf".replace(" ", "_")
        return send_file(
            io.BytesIO(data),
            mimetype="application/pdf",
            as_attachment=True,
            download_name=filename,
        )

    @app.get("/series/<series_id>/3d")
    def series_volume_view(series_id):
        series = dicom_utils.get_series(series_id, auth.current_clinic_id())
        if series is None:
            abort(404)
        return render_template("volume.html", series=series)

    @app.get("/series/<series_id>/volume.json")
    def series_volume_meta(series_id):
        series = dicom_utils.get_series(series_id, auth.current_clinic_id())
        if series is None:
            abort(404)
        return jsonify(volume_utils.build_volume_meta(series))

    @app.get("/series/<series_id>/atlas.png")
    def series_volume_atlas(series_id):
        series = dicom_utils.get_series(series_id, auth.current_clinic_id())
        if series is None:
            abort(404)
        meta = volume_utils.build_volume_meta(series)
        data = volume_utils.get_or_build_atlas(series, meta)
        return Response(data, mimetype="image/png")

    @app.get("/series/<series_id>/reconstruction")
    def series_reconstruction_view(series_id):
        series = dicom_utils.get_series(series_id, auth.current_clinic_id())
        if series is None:
            abort(404)
        return render_template("mesh.html", series=series, presets=PRESETS)

    @app.get("/series/<series_id>/mesh.glb")
    def series_mesh(series_id):
        series = dicom_utils.get_series(series_id, auth.current_clinic_id())
        if series is None:
            abort(404)

        preset = request.args.get("preset", "bone")
        threshold = request.args.get("threshold", type=float)
        downsample = request.args.get("downsample", default=mesh_utils.DEFAULT_DOWNSAMPLE, type=int)
        step_size = request.args.get("step", default=mesh_utils.DEFAULT_STEP_SIZE, type=int)

        try:
            mesh_path = mesh_utils.get_or_build_mesh(
                series,
                preset=preset,
                threshold=threshold,
                downsample=max(downsample, 1),
                step_size=max(step_size, 1),
            )
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

        label = f"{threshold:g}HU" if threshold is not None else preset
        return send_file(
            mesh_path,
            mimetype="model/gltf-binary",
            as_attachment=request.args.get("download") == "1",
            download_name=f"{series.series_id}-{label}.glb",
        )

    @app.get("/series/<series_id>/mesh-status.json")
    def series_mesh_status(series_id):
        series = dicom_utils.get_series(series_id, auth.current_clinic_id())
        if series is None:
            abort(404)

        preset = request.args.get("preset", "bone")
        threshold = request.args.get("threshold", type=float)
        downsample = max(request.args.get("downsample", default=mesh_utils.DEFAULT_DOWNSAMPLE, type=int), 1)
        step_size = max(request.args.get("step", default=mesh_utils.DEFAULT_STEP_SIZE, type=int), 1)

        try:
            mesh_utils.start_mesh_build(
                series, preset=preset, threshold=threshold, downsample=downsample, step_size=step_size
            )
            ready = mesh_utils.is_mesh_cached(
                series, preset=preset, threshold=threshold, downsample=downsample, step_size=step_size
            )
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

        return jsonify(ready=ready)

    @app.get("/series/<series_id>/mesh-stats.json")
    def series_mesh_stats(series_id):
        series = dicom_utils.get_series(series_id, auth.current_clinic_id())
        if series is None:
            abort(404)

        preset = request.args.get("preset", "bone")
        threshold = request.args.get("threshold", type=float)
        downsample = request.args.get("downsample", default=mesh_utils.DEFAULT_DOWNSAMPLE, type=int)
        step_size = request.args.get("step", default=mesh_utils.DEFAULT_STEP_SIZE, type=int)

        try:
            mesh_utils.get_or_build_mesh(
                series,
                preset=preset,
                threshold=threshold,
                downsample=max(downsample, 1),
                step_size=max(step_size, 1),
            )
            stats = mesh_utils.get_mesh_stats(
                series,
                preset=preset,
                threshold=threshold,
                downsample=max(downsample, 1),
                step_size=max(step_size, 1),
            )
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

        return jsonify(stats)

    @app.get("/study/pdf/status")
    def study_pdf_status():
        sample_series = [s for s in dicom_utils.discover_series(auth.current_clinic_id()) if not s.is_upload]
        if not sample_series:
            abort(404)
        pdf_utils.start_study_pdf_build(sample_series)
        return jsonify(ready=pdf_utils.is_study_pdf_cached())

    @app.get("/study/pdf")
    def study_pdf():
        # Só o estudo de exemplo: misturar séries enviadas de pacientes potencialmente
        # diferentes num único "PDF do estudo" seria incorreto.
        sample_series = [s for s in dicom_utils.discover_series(auth.current_clinic_id()) if not s.is_upload]
        if not sample_series:
            abort(404)
        data = pdf_utils.get_or_build_study_pdf(sample_series)
        return send_file(
            io.BytesIO(data),
            mimetype="application/pdf",
            as_attachment=True,
            download_name="estudo-completo.pdf",
        )

    return app
