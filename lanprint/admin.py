"""简易后台：修改访问密码和后台密码，删除打印记录。"""
import time

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, session, url_for

from .auth import (
    MAX_PASSWORD_LENGTH,
    MIN_PASSWORD_LENGTH,
    admin_required,
    csrf_ok,
    csrf_token,
    forget_access_passwords,
)
from .printing import PrintError, clear_jobs, delete_job, printer_status, recent_jobs

bp = Blueprint("admin", __name__, url_prefix="/admin")


def _config():
    return current_app.config["LANPRINT"]


def _settings():
    return current_app.config["LANPRINT_SETTINGS"]


@bp.app_context_processor
def _template_globals():
    return {"csrf_token": csrf_token}


@bp.app_template_filter("datetime")
def _format_datetime(epoch: int) -> str:
    return time.strftime("%m-%d %H:%M:%S", time.localtime(epoch)) if epoch else ""


def _password_error(new: str, confirm: str) -> str | None:
    if new != confirm:
        return "两次输入的密码不一致"
    if not MIN_PASSWORD_LENGTH <= len(new) <= MAX_PASSWORD_LENGTH:
        return f"密码长度须在 {MIN_PASSWORD_LENGTH} 到 {MAX_PASSWORD_LENGTH} 个字符之间"
    return None


@bp.get("/login")
def login():
    if session.get("admin"):
        return redirect(url_for("admin.index"))
    return render_template("admin/login.html")


@bp.post("/login")
def login_submit():
    if _settings().check_admin(request.form.get("password", "")):
        session.clear()
        session["admin"] = True
        return redirect(url_for("admin.index"))
    time.sleep(0.5)  # 拖慢暴力猜测
    return render_template("admin/login.html", error="密码不正确"), 401


@bp.post("/logout")
@admin_required
def logout():
    session.clear()
    return redirect(url_for("admin.login"))


@bp.get("/")
@admin_required
def index():
    # CUPS 没在运行时后台也要能打开，否则没法改密码
    jobs, printer, load_error = [], None, None
    try:
        printer = printer_status(_config().printer)
        jobs = recent_jobs()
    except PrintError as exc:
        load_error = str(exc)
    return render_template(
        "admin/index.html",
        printer=printer,
        load_error=load_error,
        jobs=jobs,
        access_hint=_config().access_hint,
    )


@bp.post("/access-password")
@admin_required
def access_password():
    form = request.form
    if not csrf_ok(form):
        abort(400)
    error = _password_error(form.get("new_password", ""), form.get("confirm_password", ""))
    if error:
        flash(error, "error")
    else:
        _settings().set_access_password(form["new_password"])
        forget_access_passwords()
        flash("访问密码已更新", "ok")
    return redirect(url_for("admin.index"))


@bp.post("/admin-password")
@admin_required
def admin_password():
    form = request.form
    if not csrf_ok(form):
        abort(400)
    error = None
    if not _settings().check_admin(form.get("current_password", "")):
        error = "当前密码不正确"
    else:
        error = _password_error(form.get("new_password", ""), form.get("confirm_password", ""))
    if error:
        flash(error, "error")
    else:
        _settings().set_admin_password(form["new_password"])
        flash("后台密码已更新", "ok")
    return redirect(url_for("admin.index"))


@bp.post("/jobs/<int:job_id>/delete")
@admin_required
def job_delete(job_id: int):
    if not csrf_ok(request.form):
        abort(400)
    try:
        delete_job(job_id)
        flash(f"已删除打印记录 #{job_id}", "ok")
    except PrintError as exc:
        flash(f"删除打印记录 #{job_id} 失败：{exc}", "error")
    return redirect(url_for("admin.index"))


@bp.post("/jobs/clear")
@admin_required
def jobs_clear():
    if not csrf_ok(request.form):
        abort(400)
    try:
        flash(f"已清空 {clear_jobs()} 条打印记录", "ok")
    except PrintError as exc:
        flash(f"清空打印记录失败：{exc}", "error")
    return redirect(url_for("admin.index"))
