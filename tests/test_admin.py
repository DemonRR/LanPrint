import json
import re

import pytest
from conftest import make_config

from lanprint import create_app
from lanprint.auth import Settings, access_allowed, forget_access_passwords, hash_password, verify_password


def make_app(tmp_path, **overrides):
    return create_app(make_config(tmp_path, **overrides))


def login(client, password="admin-pw"):
    """登录后台，返回后台页面里当前会话的 CSRF 令牌。"""
    assert client.post("/admin/login", data={"password": password}).status_code == 302
    html = client.get("/admin/").get_data(as_text=True)
    return re.search(r'name="csrf_token" value="([0-9a-f]+)"', html).group(1)


# ------------------------------------------------------------------ 密码存储


def test_passwords_are_stored_as_hashes(tmp_path):
    settings = Settings.load(tmp_path / "settings.json", "office-pw", "admin-pw")

    assert settings.access_required
    assert settings.check_access("office-pw")
    assert not settings.check_access("wrong")
    assert settings.check_admin("admin-pw")
    assert not settings.check_admin("wrong")

    saved = (tmp_path / "settings.json").read_text(encoding="utf-8")
    assert "office-pw" not in saved
    assert "admin-pw" not in saved


def test_settings_survive_restart_and_env_values_only_seed_them(tmp_path):
    path = tmp_path / "settings.json"
    Settings.load(path, "office-pw", "admin-pw")

    settings = Settings.load(path, "ignored-pw", "ignored-admin")
    settings.set_access_password("new-pw")

    again = Settings.load(path, "ignored-pw", "ignored-admin")
    assert again.check_access("new-pw")
    assert not again.check_access("office-pw")
    assert again.check_admin("admin-pw")


def test_empty_access_password_means_open_access(tmp_path):
    settings = Settings.load(tmp_path / "settings.json", "", "admin-pw")

    assert not settings.access_required
    assert settings.check_access("") and settings.check_access("anything")


def test_generated_admin_password_is_logged_and_works(tmp_path, caplog):
    with caplog.at_level("WARNING"):
        Settings.load(tmp_path / "settings.json", "", "")

    generated = re.search(r"已生成后台初始密码：(\S+)", caplog.text).group(1)
    assert Settings.load(tmp_path / "settings.json", "", "").check_admin(generated)


def test_corrupted_settings_file_starts_over(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text("{not json", encoding="utf-8")

    settings = Settings.load(path, "office-pw", "admin-pw")

    assert settings.check_access("office-pw")
    assert json.loads(path.read_text(encoding="utf-8"))["access_pw"]


def test_verify_password_rejects_malformed_hash():
    assert not verify_password("garbage", "x")
    assert not verify_password("pbkdf2_sha256$1$zz$zz", "x")
    assert not verify_password("", "x")


def test_verified_access_passwords_are_cached_until_changed(tmp_path, monkeypatch):
    settings = Settings.load(tmp_path / "settings.json", "office-pw", "admin-pw")
    forget_access_passwords()
    calls = []
    real_check = settings.check_access
    monkeypatch.setattr(settings, "check_access", lambda password: calls.append(password) or real_check(password))

    assert access_allowed(settings, "office-pw")
    assert access_allowed(settings, "office-pw")
    assert calls == ["office-pw"]  # 第二次直接命中缓存，不再算 PBKDF2

    assert not access_allowed(settings, "wrong")
    assert calls == ["office-pw", "wrong"]  # 不对的密码不进缓存

    forget_access_passwords()
    assert access_allowed(settings, "office-pw")
    assert calls == ["office-pw", "wrong", "office-pw"]


# ------------------------------------------------------------------ 后台页面


def test_admin_pages_require_login(tmp_path):
    client = make_app(tmp_path).test_client()

    assert client.get("/admin/login").status_code == 200
    redirected = client.get("/admin/")
    assert redirected.status_code == 302
    assert redirected.headers["Location"].endswith("/admin/login")
    # 没登录时不能改密码、删记录
    assert client.post("/admin/access-password", data={}).status_code == 302
    assert client.post("/admin/jobs/clear", data={}).status_code == 302


def test_login_rejects_wrong_password(tmp_path):
    client = make_app(tmp_path).test_client()

    res = client.post("/admin/login", data={"password": "nope"})

    assert res.status_code == 401
    assert "密码不正确" in res.get_data(as_text=True)


def test_dashboard_shows_printer_and_jobs(tmp_path, fake_cups):
    fake_cups["printer"] = {"printer-state": 3, "printer-info": "HP Laser 105a (USB)", "printer-state-reasons": ["none"]}
    fake_cups["jobs"] = {4: {"job-id": 4, "job-name": "通知.docx", "job-state": 9, "time-at-creation": 1796180000,
                            "job-impressions-completed": 2, "job-k-octets": 10}}
    client = make_app(tmp_path, access_hint="密码同办公网密码").test_client()
    login(client)

    html = client.get("/admin/").get_data(as_text=True)

    assert "HP Laser 105a (USB)" in html and "空闲" in html
    assert "通知.docx" in html and "已完成" in html
    assert "密码同办公网密码" in html


def test_dashboard_survives_printer_being_unavailable(tmp_path):
    client = make_app(tmp_path).test_client()
    login(client)

    assert client.get("/admin/").status_code == 200


def test_logout(tmp_path):
    client = make_app(tmp_path).test_client()
    token = login(client)

    assert client.post("/admin/logout", data={"csrf_token": token}).status_code == 302
    assert client.get("/admin/").status_code == 302


def test_post_without_csrf_token_is_rejected(tmp_path):
    client = make_app(tmp_path).test_client()
    token = login(client)

    res = client.post("/admin/access-password", data={"new_password": "abcd", "confirm_password": "abcd"})

    assert res.status_code == 400


def test_post_right_after_login_is_rejected(tmp_path):
    # 刚登录、还没打开过后台页面时，会话里没有令牌；这时不带令牌的请求也必须拒绝
    client = make_app(tmp_path).test_client()
    client.post("/admin/login", data={"password": "admin-pw"})

    res = client.post("/admin/access-password", data={"new_password": "abcd", "confirm_password": "abcd"})

    assert res.status_code == 400
    assert not client.application.config["LANPRINT_SETTINGS"].access_required


def test_change_access_password(tmp_path, fake_cups):
    app = make_app(tmp_path, access_code="old-pw")
    client = app.test_client()
    assert client.get("/api/status", headers={"X-LanPrint-Code": "old-pw"}).status_code == 200
    token = login(client)

    res = client.post("/admin/access-password", data={
        "csrf_token": token, "new_password": "new-pw", "confirm_password": "new-pw",
    })

    assert res.status_code == 302
    assert "访问密码已更新" in client.get("/admin/").get_data(as_text=True)
    assert client.get("/api/status", headers={"X-LanPrint-Code": "old-pw"}).status_code == 401
    assert client.get("/api/status", headers={"X-LanPrint-Code": "new-pw"}).status_code == 200


@pytest.mark.parametrize("new,confirm,expected", [
    ("abcd", "dcba", "两次输入的密码不一致"),
    ("ab", "ab", "密码长度须在"),
])
def test_change_access_password_validates_input(tmp_path, new, confirm, expected):
    client = make_app(tmp_path).test_client()
    token = login(client)

    client.post("/admin/access-password", data={"csrf_token": token, "new_password": new, "confirm_password": confirm})

    assert expected in client.get("/admin/").get_data(as_text=True)


def test_change_admin_password(tmp_path):
    client = make_app(tmp_path).test_client()
    token = login(client)
    form = {"csrf_token": token, "new_password": "changed", "confirm_password": "changed"}

    client.post("/admin/admin-password", data={**form, "current_password": "wrong"})
    assert "当前密码不正确" in client.get("/admin/").get_data(as_text=True)

    client.post("/admin/admin-password", data={**form, "current_password": "admin-pw"})
    fresh = make_app(tmp_path).test_client()
    assert fresh.post("/admin/login", data={"password": "admin-pw"}).status_code == 401
    assert fresh.post("/admin/login", data={"password": "changed"}).status_code == 302


def test_delete_and_clear_job_records(tmp_path, fake_cups):
    fake_cups["jobs"] = {1: {"job-id": 1, "job-name": "a.pdf", "job-state": 9, "time-at-creation": 1},
                         2: {"job-id": 2, "job-name": "b.pdf", "job-state": 9, "time-at-creation": 2}}
    client = make_app(tmp_path).test_client()
    token = login(client)

    res = client.post("/admin/jobs/1/delete", data={"csrf_token": token})

    assert res.status_code == 302
    html = client.get("/admin/").get_data(as_text=True)
    assert "已删除打印记录 #1" in html
    assert "a.pdf" not in html and "b.pdf" in html

    client.post("/admin/jobs/clear", data={"csrf_token": token})
    html = client.get("/admin/").get_data(as_text=True)
    assert "已清空 1 条打印记录" in html
    assert "b.pdf" not in html


def test_deleting_unknown_record_is_reported(tmp_path, fake_cups):
    client = make_app(tmp_path).test_client()
    token = login(client)

    client.post("/admin/jobs/99/delete", data={"csrf_token": token})

    assert "任务不存在或已经结束" in client.get("/admin/").get_data(as_text=True)
