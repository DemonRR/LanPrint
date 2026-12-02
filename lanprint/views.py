from flask import Blueprint, current_app, jsonify, render_template, request

from .auth import access_allowed
from .printing import (
    ACCEPT_EXTENSIONS,
    JOB_LIST_LIMIT,
    PrintError,
    cancel_job,
    print_stream,
    printer_status,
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


@bp.post("/api/print")
def print_file():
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
