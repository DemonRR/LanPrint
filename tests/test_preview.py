import io
import os
import re
import time
from pathlib import Path

import pytest
from conftest import make_config

from lanprint import create_app, printing
from lanprint.printing import PREVIEW_WIDTH, PrintError, parse_print_spec, print_stream

ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


def pdf_with_pages(path, count):
    """每一页的宽度都不一样（501、502…），看宽度就知道是第几页。"""
    pypdf = pytest.importorskip("pypdf")
    writer = pypdf.PdfWriter()
    for index in range(count):
        writer.add_blank_page(width=500 + index, height=842)
    with Path(path).open("wb") as out:
        writer.write(out)
    return Path(path)


def page_numbers(path):
    pypdf = pytest.importorskip("pypdf")

    return [int(float(page.mediabox.width)) - 499 for page in pypdf.PdfReader(str(path)).pages]


@pytest.fixture
def no_trimming(monkeypatch):
    """这些测试关心的是预览和选页。末尾空白页的检查要用 pdftoppm，开发机上没有。"""
    monkeypatch.setattr(printing, "trim_trailing_blank_pages", lambda path, workdir: (path, 0))


@pytest.fixture
def fake_render(monkeypatch):
    rendered = []

    def render(pdf, page, image, width):
        rendered.append((pdf.name, page, image.name, width))
        image.write_bytes(b"png")

    monkeypatch.setattr(printing, "render_pdf_page", render)
    return rendered


def make_preview(tmp_path, count=3, filename="登记表.pdf", **overrides):
    source = pdf_with_pages(tmp_path / "source.pdf", count)
    cfg = make_config(tmp_path, **overrides)
    preview = printing.create_preview(io.BytesIO(source.read_bytes()), filename, cfg)
    return cfg, preview


# ---------------------------------------------------------------------- 选页


@pytest.mark.parametrize(
    "total,ranges,expected",
    [
        (6, "", [1, 2, 3, 4, 5, 6]),
        (6, "2-4", [2, 3, 4]),
        # 倒着写、重复、超出总页数的页码都没关系
        (6, "4-2,2,9", [2, 3, 4]),
        (6, "1,3,5", [1, 3, 5]),
        (6, "5-4", [4, 5]),
        (6, "1-999", [1, 2, 3, 4, 5, 6]),
        (6, "9", []),
        (6, "7-9", []),
    ],
)
def test_selected_pages(total, ranges, expected):
    assert parse_print_spec("1", ranges).selected_pages(total) == expected


def test_page_ranges_go_to_cups_unchanged(tmp_path, monkeypatch, no_trimming):
    seen = {}

    def fake_submit(path, title, options, printer):
        seen.update(name=path.name, options=options, title=title)
        return 7

    monkeypatch.setattr(printing, "submit", fake_submit)
    source = pdf_with_pages(tmp_path / "in.pdf", 6)

    result = print_stream(
        io.BytesIO(source.read_bytes()), "文件.PDF", {"page_ranges": "4-2,6", "copies": "3"}, make_config(tmp_path), "",
    )

    # 选页由 CUPS 做，提交的就是上传上来的那个文件
    assert result["job_id"] == 7 and result["title"] == "文件.PDF"
    assert seen == {"name": "upload", "options": {"copies": "3", "page-ranges": "2-4,6"}, "title": "文件.PDF"}
    assert list((tmp_path / "spool").iterdir()) == []


def test_nothing_to_print_is_reported_instead_of_submitting_an_empty_job(tmp_path, monkeypatch, no_trimming):
    monkeypatch.setattr(printing, "submit", lambda *args: pytest.fail("空任务不应该提交"))
    source = pdf_with_pages(tmp_path / "in.pdf", 6)

    with pytest.raises(PrintError) as exc:
        print_stream(io.BytesIO(source.read_bytes()), "文件.pdf", {"page_ranges": "9"}, make_config(tmp_path), "")

    assert "没有可打印的页" in str(exc.value)
    assert list((tmp_path / "spool").iterdir()) == []


@pytest.mark.parametrize(
    "filename,data",
    [
        # 文本文件的页数要到打印服务排版时才知道
        ("便签.txt", "你好\n".encode()),
        # 读不出页数的 PDF 交给 CUPS 去报错
        ("文件.pdf", b"%PDF-1.7\nnot really a pdf"),
    ],
)
def test_page_ranges_are_not_checked_when_the_page_count_is_unknown(tmp_path, monkeypatch, filename, data):
    seen = {}

    def fake_submit(path, title, options, printer):
        seen.update(options=options)
        return 1

    monkeypatch.setattr(printing, "submit", fake_submit)

    print_stream(io.BytesIO(data), filename, {"page_ranges": "9"}, make_config(tmp_path), "")

    assert seen == {"options": {"copies": "1", "page-ranges": "9"}}


# ---------------------------------------------------------------------- 预览


def test_create_preview_keeps_the_file_on_the_server(tmp_path, no_trimming):
    cfg, preview = make_preview(tmp_path)

    assert ID_PATTERN.match(preview["id"])
    assert preview["is_pdf"] and preview["pages"] == 3
    assert preview["title"] == "登记表.pdf" and preview["layout_warning"] == "" and preview["blank_pages_removed"] == 0
    assert preview["page_sizes"] == [[500.0, 842.0], [501.0, 842.0], [502.0, 842.0]]
    # 文件在服务器上的位置不告诉页面
    assert "file" not in preview
    directory = cfg.spool_dir / "previews" / preview["id"]
    assert sorted(path.name for path in directory.iterdir()) == ["meta.json", "upload"]
    assert page_numbers(directory / "upload") == [1, 2, 3]


def test_text_files_have_no_page_preview(tmp_path):
    cfg = make_config(tmp_path)

    preview = printing.create_preview(io.BytesIO("你好\n".encode()), "便签.txt", cfg)

    assert preview["is_pdf"] is False and preview["pages"] is None and preview["page_sizes"] is None
    with pytest.raises(PrintError) as exc:
        printing.preview_page(preview["id"], 1, cfg)
    assert (exc.value.status, str(exc.value)) == (404, "这个文件没有页面预览")


def test_failed_upload_leaves_nothing_behind(tmp_path):
    cfg = make_config(tmp_path)

    with pytest.raises(PrintError):
        printing.create_preview(io.BytesIO(b"MZ\x90\x00"), "setup.exe", cfg)

    assert list((tmp_path / "spool").iterdir()) == []


def test_page_images_are_rendered_once_and_cached(tmp_path, no_trimming, fake_render):
    cfg, preview = make_preview(tmp_path)

    assert printing.preview_page(preview["id"], 2, cfg).read_bytes() == b"png"
    printing.preview_page(preview["id"], 2, cfg)

    assert fake_render == [("upload", 2, f"2-{PREVIEW_WIDTH}.png", PREVIEW_WIDTH)]
    # 放大看的大图是另一份
    printing.preview_page(preview["id"], 2, cfg, large=True)
    assert fake_render[-1][2:] == (f"2-{PREVIEW_WIDTH * 2}.png", PREVIEW_WIDTH * 2)


@pytest.mark.parametrize("page", [0, 4, -1])
def test_pages_outside_the_document_are_not_found(tmp_path, no_trimming, page):
    cfg, preview = make_preview(tmp_path)

    with pytest.raises(PrintError) as exc:
        printing.preview_page(preview["id"], page, cfg)
    assert exc.value.status == 404


@pytest.mark.parametrize("bad_id", ["a" * 16, "x", "../" + "a" * 16, "", "/etc/passwd" + "a" * 8])
def test_unknown_or_malformed_preview_ids_are_rejected(tmp_path, bad_id):
    cfg = make_config(tmp_path)

    with pytest.raises(PrintError) as exc:
        printing.preview_page(bad_id, 1, cfg)
    assert exc.value.status == 404

    # 删除时也不往磁盘上碰这个“编号”
    printing.discard_preview(bad_id, cfg)
    assert not (cfg.spool_dir / "previews").exists()


def test_print_preview_submits_the_staged_file_and_removes_it(tmp_path, monkeypatch, fake_cups, no_trimming):
    cfg, preview = make_preview(tmp_path, count=6)
    submitted = []
    real_submit = printing.submit

    def spy(path, title, options, printer):
        submitted.append((Path(path).name, Path(path).parent, title, options))
        return real_submit(path, title, options, printer)

    monkeypatch.setattr(printing, "submit", spy)
    directory = cfg.spool_dir / "previews" / preview["id"]

    result = printing.print_preview(preview["id"], {"page_ranges": "2,4", "copies": "2"}, cfg, "10.0.0.9")

    assert result == {"job_id": 99, "title": "登记表.pdf", "blank_pages_removed": 0, "layout_warning": ""}
    assert submitted == [("upload", directory, "登记表.pdf", {"copies": "2", "page-ranges": "2,4"})]
    assert printing.lookup(99) == {"client": "10.0.0.9"}
    # 打印过了，服务器上不再留这份文件
    assert not directory.exists()
    with pytest.raises(PrintError) as exc:
        printing.print_preview(preview["id"], {}, cfg, "")
    assert exc.value.status == 404


def test_failed_submission_keeps_the_preview_for_a_retry(tmp_path, fake_cups, no_trimming, fake_render):
    cfg, preview = make_preview(tmp_path, count=6)
    fake_cups["down"] = True

    with pytest.raises(PrintError):
        printing.print_preview(preview["id"], {}, cfg, "")
    with pytest.raises(PrintError):  # 选的页码里没有页，也留着
        printing.print_preview(preview["id"], {"page_ranges": "9"}, cfg, "")
    assert printing.preview_page(preview["id"], 1, cfg).is_file()

    fake_cups["down"] = False
    assert printing.print_preview(preview["id"], {}, cfg, "")["job_id"] == 99


def test_discard_preview_removes_the_files(tmp_path, no_trimming):
    cfg, preview = make_preview(tmp_path)

    printing.discard_preview(preview["id"], cfg)

    assert not (cfg.spool_dir / "previews" / preview["id"]).exists()
    # 重复删除不算错
    printing.discard_preview(preview["id"], cfg)


def test_expired_previews_are_removed_when_a_new_one_is_created(tmp_path, monkeypatch, no_trimming):
    cfg, old = make_preview(tmp_path)
    stale = cfg.spool_dir / "previews" / old["id"]
    expired = time.time() - printing.PREVIEW_TTL - 60
    os.utime(stale / "meta.json", (expired, expired))
    # 另一个目录缺了说明文件，是写到一半留下的
    (cfg.spool_dir / "previews" / ("a" * 16)).mkdir()
    monkeypatch.setattr(printing, "_last_preview_sweep", 0.0)

    _, fresh = make_preview(tmp_path)

    assert not stale.exists()
    assert (cfg.spool_dir / "previews" / fresh["id"]).is_dir()
    assert sorted(path.name for path in (cfg.spool_dir / "previews").iterdir()) == [fresh["id"]]


def test_sweep_does_not_run_on_every_request(tmp_path, monkeypatch, no_trimming):
    cfg, old = make_preview(tmp_path)
    stale = cfg.spool_dir / "previews" / old["id"]
    expired = time.time() - printing.PREVIEW_TTL - 60
    os.utime(stale / "meta.json", (expired, expired))
    monkeypatch.setattr(printing, "_last_preview_sweep", time.monotonic())

    make_preview(tmp_path)

    assert stale.is_dir()  # 刚清理过，过期的先留着，到下一个间隔再清


# ------------------------------------------------------------------ 页面接口


@pytest.fixture
def client(tmp_path, monkeypatch, fake_cups, no_trimming):
    rendered = []

    def render(pdf, page, image, width):
        rendered.append(page)
        image.write_bytes(b"png")

    monkeypatch.setattr(printing, "render_pdf_page", render)
    submitted = []
    real_submit = printing.submit

    def spy(path, title, options, printer):
        submitted.append((Path(path).name, options))
        return real_submit(path, title, options, printer)

    monkeypatch.setattr(printing, "submit", spy)
    app = create_app(make_config(tmp_path, access_code="office-pw"))
    app.config["TESTING"] = True
    return app.test_client(), {"X-LanPrint-Code": "office-pw"}, submitted, rendered


def upload(client, source, filename="登记表.pdf", headers=None):
    return client.post("/api/previews", data={"file": (io.BytesIO(source.read_bytes()), filename)}, headers=headers)


def test_preview_pages_require_the_access_password(tmp_path, client):
    browser, headers, _, _ = client
    source = pdf_with_pages(tmp_path / "source.pdf", 2)
    assert upload(browser, source).status_code == 401

    preview = upload(browser, source, headers=headers).get_json()
    assert browser.get(f"/api/previews/{preview['id']}/pages/1").status_code == 401
    assert browser.delete(f"/api/previews/{preview['id']}").status_code == 401
    assert browser.post("/api/print", data={"preview_id": preview["id"]}).status_code == 401


def test_preview_then_print_over_http(tmp_path, client):
    browser, headers, submitted, rendered = client
    source = pdf_with_pages(tmp_path / "source.pdf", 6)

    res = upload(browser, source, headers=headers)
    assert res.status_code == 201
    preview = res.get_json()
    assert preview["pages"] == 6 and preview["title"] == "登记表.pdf"

    image = browser.get(f"/api/previews/{preview['id']}/pages/1", headers=headers)
    assert image.status_code == 200 and image.mimetype == "image/png" and image.data == b"png"
    assert browser.get(f"/api/previews/{preview['id']}/pages/7", headers=headers).status_code == 404
    assert rendered == [1]

    res = browser.post("/api/print", data={"preview_id": preview["id"], "page_ranges": "2-3"}, headers=headers)
    assert res.status_code == 200
    assert res.get_json() == {
        "message": "已提交打印", "job_id": 99, "title": "登记表.pdf", "blank_pages_removed": 0, "layout_warning": "",
    }
    assert submitted == [("upload", {"copies": "1", "page-ranges": "2-3"})]
    # 打印过以后预览就删了
    assert browser.get(f"/api/previews/{preview['id']}/pages/1", headers=headers).status_code == 404


def test_delete_preview_over_http(tmp_path, client):
    browser, headers, _, _ = client
    source = pdf_with_pages(tmp_path / "source.pdf", 2)
    preview = upload(browser, source, headers=headers).get_json()

    assert browser.delete(f"/api/previews/{preview['id']}", headers=headers).status_code == 200
    assert browser.get(f"/api/previews/{preview['id']}/pages/1", headers=headers).status_code == 404


def test_print_rejects_an_unknown_preview(tmp_path, client):
    browser, headers, submitted, _ = client

    res = browser.post("/api/print", data={"preview_id": "a" * 16}, headers=headers)

    assert res.status_code == 404 and "预览不存在" in res.get_json()["error"]
    assert submitted == []
