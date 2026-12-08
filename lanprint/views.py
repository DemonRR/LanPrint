from flask import Blueprint, current_app, jsonify, render_template, request, send_file

from .auth import access_allowed
from .printing import (
    ACCEPT_EXTENSIONS,
    JOB_LIST_LIMIT,
    PREVIEW_TTL,
    PrintError,
    cancel_job,
    create_preview,
    discard_preview,
    print_preview,
    print_stream,
    printer_status,
    preview_layout,
    preview_page,
    preview_sheet,
    recent_jobs,
)

bp = Blueprint("lanprint", __name__)


def _config():
    return current_app.config["LANPRINT"]


def _settings():
    return current_app.config["LANPRINT_SETTINGS"]


@bp.before_request
def _require_access_password():
    if request.path.startswith("/api/") and not access_allowed(_settings(), request.headers.get("X-LanPrint-Code", "")):
        return jsonify(error="密码不正确"), 401


@bp.get("/")
def index():
    cfg = _config()
    return render_template(
        "index.html",
        access_required=_settings().access_required,
        access_hint=cfg.access_hint,
        max_file_mb=cfg.max_file_mb,
        job_limit=JOB_LIST_LIMIT,
        accept=",".join(f".{ext}" for ext in ACCEPT_EXTENSIONS),
    )


@bp.get("/healthz")
def healthz():
    return "ok"


@bp.get("/api/status")
def status():
    return jsonify(printer=printer_status(_config().printer), jobs=recent_jobs())


@bp.post("/api/previews")
def preview_create():
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        raise PrintError("没有收到文件")
    return jsonify(create_preview(upload.stream, upload.filename, _config())), 201


@bp.get("/api/previews/<preview_id>/pages/<int:page>")
def preview_page_image(preview_id, page):
    large = request.args.get("size") == "large"
    return send_file(preview_page(preview_id, page, _config(), large), mimetype="image/png", max_age=PREVIEW_TTL)


@bp.get("/api/previews/<preview_id>/layout")
def preview_layout_info(preview_id):
    return jsonify(preview_layout(preview_id, request.args, _config()))


@bp.get("/api/previews/<preview_id>/sheets/<token>/<int:sheet>")
def preview_sheet_image(preview_id, token, sheet):
    large = request.args.get("size") == "large"
    return send_file(
        preview_sheet(preview_id, token, sheet, _config(), large), mimetype="image/png", max_age=PREVIEW_TTL,
    )


@bp.delete("/api/previews/<preview_id>")
def preview_delete(preview_id):
    discard_preview(preview_id, _config())
    return jsonify(message="已删除")


@bp.post("/api/print")
def print_file():
    preview_id = request.form.get("preview_id")
    if preview_id:
        result = print_preview(preview_id, request.form, _config(), request.remote_addr or "")
    else:
        upload = request.files.get("file")
        if upload is None or not upload.filename:
            raise PrintError("没有收到文件")
        result = print_stream(upload.stream, upload.filename, request.form, _config(), request.remote_addr or "")
    return jsonify(message="已提交打印", **result)


@bp.post("/api/jobs/<int:job_id>/cancel")
def cancel(job_id: int):
    cancel_job(job_id)
    return jsonify(message="已取消")


@bp.errorhandler(PrintError)
def _print_error(exc: PrintError):
    return jsonify(error=str(exc)), exc.status


@bp.errorhandler(413)
def _too_large(exc):
    return jsonify(error=f"文件超过 {_config().max_file_mb} MB 限制"), 413
