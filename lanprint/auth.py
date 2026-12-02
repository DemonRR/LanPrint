"""访问密码与后台密码的保存、校验，以及后台的登录会话和 CSRF 防护。"""
import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
from datetime import timedelta
from functools import wraps
from pathlib import Path

from flask import redirect, request, session, url_for

LOG = logging.getLogger("lanprint")

PBKDF2_ITERATIONS = 120_000
MIN_PASSWORD_LENGTH = 4
MAX_PASSWORD_LENGTH = 64


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(stored: str, password: str) -> bool:
    try:
        scheme, iterations, salt, digest = stored.split("$")
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(iterations))
    except (AttributeError, ValueError):
        return False
    return scheme == "pbkdf2_sha256" and hmac.compare_digest(actual.hex(), digest)


class Settings:
    """保存在状态文件里的设置：访问密码和后台密码，都只存哈希。"""

    def __init__(self, path: Path, data: dict):
        self.path = path
        self._data = data
        self._lock = threading.Lock()

    @classmethod
    def load(cls, path: Path, initial_access: str, initial_admin: str) -> "Settings":
        data = {}
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                LOG.warning("设置文件 %s 读不出来，按首次启动处理", path)
        if not isinstance(data, dict):
            data = {}
        if "access_pw" not in data:
            data["access_pw"] = hash_password(initial_access) if initial_access else ""
        if "admin_pw" not in data:
            generated = initial_admin or secrets.token_urlsafe(9)
            data["admin_pw"] = hash_password(generated)
            if not initial_admin:
                LOG.warning("已生成后台初始密码：%s 请登录后台修改", generated)
        settings = cls(path, data)
        settings._write()
        return settings

    def _write(self) -> None:
        with self._lock:
            tmp = self.path.with_name(self.path.name + ".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                out.write(json.dumps(self._data, ensure_ascii=False, indent=2) + "\n")
            os.replace(tmp, self.path)

    @property
    def access_required(self) -> bool:
        return bool(self._data["access_pw"])

    def check_access(self, password: str) -> bool:
        return not self.access_required or verify_password(self._data["access_pw"], password)

    def set_access_password(self, password: str) -> None:
        self._data["access_pw"] = hash_password(password)
        self._write()

    def check_admin(self, password: str) -> bool:
        return verify_password(self._data["admin_pw"], password)

    def set_admin_password(self, password: str) -> None:
        self._data["admin_pw"] = hash_password(password)
        self._write()


_verified_access: set[str] = set()  # 已校验通过的访问密码的摘要；页面每几秒轮询一次，不能每次都算 PBKDF2


def access_allowed(settings: Settings, password: str) -> bool:
    if not settings.access_required:
        return True
    digest = hashlib.sha256(password.encode()).hexdigest()
    if digest not in _verified_access and settings.check_access(password):
        _verified_access.add(digest)
    return digest in _verified_access


def forget_access_passwords() -> None:
    _verified_access.clear()


def configure_sessions(app, state_dir: Path) -> None:
    key_file = state_dir / "secret_key"
    if not key_file.is_file():
        fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(secrets.token_hex(32))
    app.secret_key = key_file.read_text(encoding="utf-8").strip()
    app.permanent_session_lifetime = timedelta(hours=12)
    app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")


def csrf_token() -> str:
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_hex(16)
    return session["_csrf"]


def csrf_ok(form) -> bool:
    # 会话里还没有令牌时必须拒绝：否则两边都是空串，比较会误判为通过
    token = session.get("_csrf", "")
    return bool(token) and hmac.compare_digest(token, form.get("csrf_token", ""))


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("admin"):
            return redirect(url_for("admin.login"))
        return view(*args, **kwargs)

    return wrapped
