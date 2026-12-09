import io
import logging
import subprocess
import zipfile
from pathlib import Path

import pytest
from conftest import make_config

from lanprint import create_app, printing
from lanprint.printing import (
    ACCEPT_EXTENSIONS,
    PrintError,
    classify,
    clean_title,
    is_blank_page,
    parse_print_spec,
    print_stream,
    recorded_page_count,
    trim_trailing_blank_pages,
)

PDF_HEAD = b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n"
ZIP_HEAD = b"PK\x03\x04\x14\x00\x06\x00"
OLE_HEAD = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1\x00\x00"


# ------------------------------------------------------------------ 文件识别


def test_content_wins_over_extension():
    assert classify("扫描件.jpg", PDF_HEAD) == ("native", "pdf")
    assert classify("report.pdf", PDF_HEAD) == ("native", "pdf")


@pytest.mark.parametrize(
    "filename,head",
    [
        ("方案.docx", ZIP_HEAD),
        ("表格.xls", OLE_HEAD),
        ("名单.csv", "姓名,部门\n".encode()),
        ("文章.rtf", b"{\\rtf1\\ansi"),
    ],
)
def test_office_documents(filename, head):
    assert classify(filename, head)[0] == "office"


@pytest.mark.parametrize("filename", ["便签.txt", "说明.md", "日志.log", "readme.text"])
def test_text_files_are_rejected(filename):
    # 纯文本没有预览、打印效果也差，选文件时就不收
    with pytest.raises(PrintError) as exc:
        classify(filename, "你好\n".encode("gbk"))
    assert "不支持文本文件" in str(exc.value)


@pytest.mark.parametrize(
    "filename,head",
    [
        ("图.ps", b"%!PS-Adobe-3.0"),
        ("图.eps", bytes([0xC5, 0xD0, 0xD3, 0xC6]) + b"0" * 16),
    ],
)
def test_postscript_files_are_rejected(filename, head):
    # PostScript 算不出页数、没有预览，也要求先转成 PDF
    with pytest.raises(PrintError) as exc:
        classify(filename, head)
    assert "不支持 PostScript" in str(exc.value)


@pytest.mark.parametrize(
    "filename,head",
    [
        ("setup.exe", b"MZ\x90\x00\x03"),
        ("archive.zip", ZIP_HEAD),
        ("book.epub", ZIP_HEAD),
        ("tool.msi", OLE_HEAD),
        ("photo.jpg", b"MZ\x90\x00"),
        ("noext", b"hello"),
        # OOXML 一定是 ZIP 容器；不拦的话 LibreOffice 会把它当文本打出一页乱码
        ("fake.docx", b"MZ\x90\x00\x03"),
        ("fake.xlsx", b"col1,col2\n"),
    ],
)
def test_rejects_disguised_or_unknown_files(filename, head):
    with pytest.raises(PrintError):
        classify(filename, head)


@pytest.mark.parametrize(
    "filename,head",
    [("照片.jpg", b"\xff\xd8\xff\xe0"), ("截图.png", b"\x89PNG\r\n\x1a\n"), ("扫描.bmp", b"BM\x00\x00")],
)
def test_images_are_rejected(filename, head):
    with pytest.raises(PrintError, match="不支持图片"):
        classify(filename, head)
    assert not {"jpg", "jpeg", "png", "gif", "bmp", "tif", "tiff"} & set(ACCEPT_EXTENSIONS)


def test_legacy_office_extensions_accept_any_content():
    # 很多业务系统导出的 .xls 其实是 HTML 表格，LibreOffice 认扩展名就能打开，不能按魔数收紧
    assert classify("导出数据.xls", b"<html><table><tr><td>1</td></tr></table></html>")[0] == "office"


# ---------------------------------------------------------------------- 标题


def test_clean_title():
    assert clean_title(r"C:\fakepath\报表.docx") == "报表.docx"
    assert clean_title("a\nb\x00c.pdf") == "abc.pdf"
    assert clean_title("") == "未命名文件"


def test_clean_title_is_truncated_on_character_boundary():
    title = clean_title("很" * 300 + ".pdf")
    assert len(title.encode()) <= 200
    # 截断不能切坏多字节字符
    title.encode().decode("utf-8")


# ------------------------------------------------------------------ 打印参数


def test_default_options():
    assert parse_print_spec("1", "").cups_options() == {"copies": "1"}
    assert parse_print_spec("1", "  ").cups_options() == {"copies": "1"}


def test_page_ranges_are_normalized():
    assert parse_print_spec("2", " 5-3 , 7 , 9-9 ").cups_options() == {"copies": "2", "page-ranges": "3-5,7,9"}


@pytest.mark.parametrize(
    "copies,ranges",
    [
        ("0", ""),
        ("100", ""),
        ("abc", ""),
        ("1", "a"),
        ("1", "0"),
        ("1", "1-"),
    ],
)
def test_rejects_bad_options(copies, ranges):
    with pytest.raises(PrintError):
        parse_print_spec(copies, ranges)


# -------------------------------------------------------------------- 空白页


def page_image(*boxes):
    """一张 50 dpi 的 A4 白纸（414×585 像素），上面画几个黑块。"""
    image_module, draw_module = pytest.importorskip("PIL.Image"), pytest.importorskip("PIL.ImageDraw")
    image = image_module.new("L", (414, 585), 255)
    draw = draw_module.Draw(image)
    for box in boxes:
        draw.rectangle(box, fill=0)
    return image


def test_pure_white_page_is_blank():
    assert is_blank_page(page_image())


@pytest.mark.parametrize("page_number", [(204, 560, 209, 568), (200, 572, 214, 580)])
def test_footer_with_only_a_page_number_is_blank(page_number):
    assert is_blank_page(page_image(page_number))


def test_page_number_must_be_centered():
    assert not is_blank_page(page_image((10, 560, 15, 568)))


def test_page_number_must_be_a_single_short_line():
    assert not is_blank_page(page_image((200, 545, 210, 583)))
    assert not is_blank_page(page_image((40, 560, 374, 568)))


def test_any_body_content_keeps_the_page():
    body = (60, 60, 350, 70)
    assert not is_blank_page(page_image(body))
    assert not is_blank_page(page_image(body, (204, 560, 209, 568)))
    # 正文就在页面最顶上（页边距很窄的文档）也不能当成空白
    assert not is_blank_page(page_image((60, 2, 350, 12)))


def test_scanned_noise_is_not_blank():
    speckles = [(5, 5, 8, 8), (400, 10, 405, 14), (10, 570, 14, 574), (200, 300, 203, 303)]
    assert not is_blank_page(page_image(*speckles))


def blank_pdf(tmp_path, pages):
    pypdf = pytest.importorskip("pypdf")
    writer = pypdf.PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=595, height=842)
    path = tmp_path / f"doc-{pages}.pdf"
    with path.open("wb") as out:
        writer.write(out)
    return path


def page_count(path):
    import pypdf

    return len(pypdf.PdfReader(str(path)).pages)


def test_trim_removes_only_trailing_blank_pages(tmp_path, monkeypatch):
    pdf = blank_pdf(tmp_path, 5)
    content, blank = page_image((60, 60, 350, 500)), page_image()
    # 第 2 页是夹在中间的空白页，不能动
    pages = {1: content, 2: blank, 3: content, 4: blank, 5: blank}
    monkeypatch.setattr(printing, "_render_page", lambda path, page, workdir: pages[page])

    result, removed = trim_trailing_blank_pages(pdf, tmp_path)

    assert removed == 2
    assert page_count(result) == 3


def test_trim_leaves_document_untouched_when_last_page_has_content(tmp_path, monkeypatch):
    pdf = blank_pdf(tmp_path, 3)
    monkeypatch.setattr(printing, "_render_page", lambda path, page, workdir: page_image((10, 10, 300, 300)))

    result, removed = trim_trailing_blank_pages(pdf, tmp_path)

    assert (result, removed) == (pdf, 0)


def test_trim_never_empties_a_document(tmp_path, monkeypatch):
    pdf = blank_pdf(tmp_path, 4)
    monkeypatch.setattr(printing, "_render_page", lambda path, page, workdir: page_image())

    result, removed = trim_trailing_blank_pages(pdf, tmp_path)

    assert removed == 3
    assert page_count(result) == 1


def test_trim_stops_at_a_page_that_cannot_be_rendered(tmp_path, monkeypatch):
    pdf = blank_pdf(tmp_path, 3)

    def render(path, page, workdir):
        if page != 3:
            raise RuntimeError("pdftoppm missing")
        return page_image()

    monkeypatch.setattr(printing, "_render_page", render)

    result, removed = trim_trailing_blank_pages(pdf, tmp_path)

    # 第 3 页确认是空白，往上一页渲染失败就不再继续，只去掉已经确认的那一页
    assert removed == 1
    assert page_count(result) == 2


def test_trim_skips_broken_pdf(tmp_path, monkeypatch):
    def unexpected(path, page, workdir):
        raise AssertionError("损坏的 PDF 不应该被渲染")

    monkeypatch.setattr(printing, "_render_page", unexpected)
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"%PDF-1.7\nnot really a pdf")

    assert trim_trailing_blank_pages(broken, tmp_path) == (broken, 0)


# ------------------------------------------------------------- LibreOffice 转换


def fake_soffice(monkeypatch, produce):
    """替身 soffice：记下每次的导出写法，produce 决定这一次转不转得出 PDF。"""
    calls = []

    def run(cmd, **options):
        target = cmd[cmd.index("--convert-to") + 1]
        calls.append(target)
        if produce(target):
            outdir = Path(cmd[cmd.index("--outdir") + 1])
            (outdir / f"{Path(cmd[-1]).stem}.pdf").write_bytes(PDF_HEAD)
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(printing.shutil, "which", lambda name: "/usr/bin/soffice" if name == "soffice" else None)
    monkeypatch.setattr(printing.subprocess, "run", run)
    return calls


@pytest.mark.parametrize(
    "filename,filter_name",
    [("方案.pptx", "impress_pdf_Export"), ("报告.docx", "writer_pdf_Export"), ("表格.xlsx", "calc_pdf_Export")],
)
def test_office_is_exported_without_downscaling_images(tmp_path, monkeypatch, filename, filter_name):
    # 缩小位图是 LibreOffice 导出里最慢的一步，图片多的文档要多花十来秒；打印机只有 600 dpi，原样保留足够
    outdir = tmp_path / "out"
    outdir.mkdir()
    calls = fake_soffice(monkeypatch, lambda target: True)

    pdf = printing.office_to_pdf(tmp_path / filename, tmp_path / "profile", outdir, 60)

    assert pdf == outdir / f"{Path(filename).stem}.pdf" and pdf.is_file()
    target, = calls
    assert target.startswith(f"pdf:{filter_name}:")
    assert '"ReduceImageResolution":{"type":"boolean","value":"false"}' in target


def test_conversion_falls_back_to_plain_pdf_when_export_options_are_not_understood(tmp_path, monkeypatch):
    # 旧版本的 LibreOffice 不认参数：不出文件也不报错，要按默认方式再转一遍
    outdir = tmp_path / "out"
    outdir.mkdir()
    calls = fake_soffice(monkeypatch, lambda target: target == "pdf")

    pdf = printing.office_to_pdf(tmp_path / "方案.pptx", tmp_path / "profile", outdir, 60)

    assert pdf.is_file()
    assert len(calls) == 2 and calls[1] == "pdf"


def test_conversion_fails_when_libreoffice_cannot_convert(tmp_path, monkeypatch):
    outdir = tmp_path / "out"
    outdir.mkdir()
    fake_soffice(monkeypatch, lambda target: False)

    with pytest.raises(PrintError) as exc:
        printing.office_to_pdf(tmp_path / "方案.pptx", tmp_path / "profile", outdir, 60)

    assert exc.value.status == 422 and "转换失败" in str(exc.value)


def test_conversion_time_is_logged(tmp_path, monkeypatch, caplog):
    # 大文档转换要几十秒，用时记进日志，嫌慢的时候有数可查
    outdir = tmp_path / "spool"
    outdir.mkdir(exist_ok=True)
    fake_soffice(monkeypatch, lambda target: True)

    with caplog.at_level(logging.INFO, logger="lanprint"):
        printing.stage(io.BytesIO(ZIP_HEAD), "方案.pptx", make_config(tmp_path))

    assert "方案.pptx" in caplog.text and "秒" in caplog.text


# ------------------------------------------------------------------ 完整提交流程


def test_print_stream_trims_converted_office_document(tmp_path, monkeypatch):
    converted = []
    trimmed = []

    def fake_convert(src, profile_dir, outdir, timeout):
        converted.append(src.name)
        pdf = outdir / "document.pdf"
        pdf.write_bytes(PDF_HEAD)
        return pdf

    def fake_trim(path, workdir):
        trimmed.append(path.name)
        return path, 1

    monkeypatch.setattr(printing, "office_to_pdf", fake_convert)
    monkeypatch.setattr(printing, "trim_trailing_blank_pages", fake_trim)
    monkeypatch.setattr(printing, "submit", lambda path, title, options, printer: 7)

    result = print_stream(io.BytesIO(ZIP_HEAD), "表格.XLSX", {}, make_config(tmp_path), "10.0.0.1")

    assert converted == ["document.xlsx"]
    assert trimmed == ["document.pdf"]
    assert result == {"job_id": 7, "title": "表格.XLSX", "blank_pages_removed": 1, "layout_warning": ""}


def word_docx(path, pages=None):
    """最小的 docx：只有 docProps/app.xml 里的页数是有意义的。"""
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", "<document/>")
        if pages is not None:
            archive.writestr("docProps/app.xml", f"<Properties><Pages>{pages}</Pages></Properties>")
    return path


def pdf_with_pages(path, count):
    pypdf = pytest.importorskip("pypdf")
    writer = pypdf.PdfWriter()
    for _ in range(count):
        writer.add_blank_page(width=595, height=842)
    with path.open("wb") as out:
        writer.write(out)
    return path


def test_recorded_page_count(tmp_path):
    assert recorded_page_count(word_docx(tmp_path / "a.docx", pages=3)) == 3
    # 没有页数信息、页数为 0、文件损坏时都读不出页数
    assert recorded_page_count(word_docx(tmp_path / "b.docx")) is None
    assert recorded_page_count(word_docx(tmp_path / "c.docx", pages=0)) is None
    broken = tmp_path / "broken.docx"
    broken.write_bytes(b"PK\x03\x04not a zip")
    assert recorded_page_count(broken) is None
    assert recorded_page_count(tmp_path / "missing.docx") is None


def run_word_print(tmp_path, monkeypatch, recorded_pages, converted_pages, blank_removed=0):
    pypdf = pytest.importorskip("pypdf")

    def fake_convert(src, profile_dir, outdir, timeout):
        return pdf_with_pages(outdir / "document.pdf", converted_pages + blank_removed)

    def fake_trim(path, workdir):
        # 真的把末尾 blank_removed 页去掉，和线上的处理顺序一致
        writer = pypdf.PdfWriter()
        for page in pypdf.PdfReader(str(path)).pages[:converted_pages]:
            writer.add_page(page)
        kept = workdir / "trimmed.pdf"
        with kept.open("wb") as out:
            writer.write(out)
        return kept, blank_removed

    monkeypatch.setattr(printing, "office_to_pdf", fake_convert)
    monkeypatch.setattr(printing, "trim_trailing_blank_pages", fake_trim)
    monkeypatch.setattr(printing, "submit", lambda path, title, options, printer: 7)
    docx = tmp_path / "登记表.docx"
    word_docx(docx, pages=recorded_pages)
    return print_stream(io.BytesIO(docx.read_bytes()), "登记表.docx", {}, make_config(tmp_path), "")


def test_print_stream_warns_when_layout_drifts(tmp_path, monkeypatch):
    # 服务器上转出来 2 页，而文档保存时是 1 页：排版走样了，要告诉用户
    result = run_word_print(tmp_path, monkeypatch, recorded_pages=1, converted_pages=2)
    assert "2 页" in result["layout_warning"] and "1 页" in result["layout_warning"]


def test_print_stream_is_quiet_when_pages_match(tmp_path, monkeypatch):
    result = run_word_print(tmp_path, monkeypatch, recorded_pages=2, converted_pages=2)
    assert result["layout_warning"] == ""


def test_print_stream_is_quiet_without_recorded_pages(tmp_path, monkeypatch):
    result = run_word_print(tmp_path, monkeypatch, recorded_pages=None, converted_pages=2)
    assert result["layout_warning"] == ""


def test_print_stream_is_quiet_when_only_a_trailing_blank_page_was_added(tmp_path, monkeypatch):
    # 保存时 3 页，服务器上多转出一张末尾空白页：这一页本来就会被去掉，不算排版走样
    result = run_word_print(tmp_path, monkeypatch, recorded_pages=3, converted_pages=3, blank_removed=1)
    assert result["layout_warning"] == ""
    assert result["blank_pages_removed"] == 1


def test_print_stream_is_quiet_when_word_already_showed_the_blank_page(tmp_path, monkeypatch):
    # 保存时 4 页（Word 里末尾本来就有一张空白页），去掉之后剩 3 页：同样不用提醒
    result = run_word_print(tmp_path, monkeypatch, recorded_pages=4, converted_pages=3, blank_removed=1)
    assert result["layout_warning"] == ""


def test_print_stream_warns_with_page_count_after_trimming(tmp_path, monkeypatch):
    # 保存时 2 页，去掉末尾空白页之后还有 3 页正文：按去掉之后的页数提醒
    result = run_word_print(tmp_path, monkeypatch, recorded_pages=2, converted_pages=3, blank_removed=1)
    assert "3 页" in result["layout_warning"] and "2 页" in result["layout_warning"]


def test_print_stream_trims_uploaded_pdf(tmp_path, monkeypatch):
    seen = {}

    def fake_trim(path, workdir):
        # 临时文件在提交后就会被删掉，要在这里读
        seen["bytes"] = path.read_bytes()
        return path, 0

    monkeypatch.setattr(printing, "trim_trailing_blank_pages", fake_trim)
    monkeypatch.setattr(printing, "submit", lambda path, title, options, printer: 8)

    result = print_stream(io.BytesIO(PDF_HEAD + b"rest"), "报告.pdf", {}, make_config(tmp_path), "")

    assert seen["bytes"] == PDF_HEAD + b"rest"
    assert result["blank_pages_removed"] == 0


def test_print_stream_rejects_empty_file(tmp_path):
    with pytest.raises(PrintError):
        print_stream(io.BytesIO(b""), "x.pdf", {}, make_config(tmp_path), "")


def test_print_stream_rejects_images(tmp_path):
    with pytest.raises(PrintError, match="不支持图片"):
        print_stream(io.BytesIO(b"\x89PNG\r\n\x1a\n" + b"\x00" * 20), "截图.png", {}, make_config(tmp_path), "")


# ---------------------------------------------------------------------- Web 接口


def test_index_page_is_public_but_api_needs_access_password(tmp_path):
    app = create_app(make_config(tmp_path, access_code="1234", access_hint="密码同办公网密码"))
    client = app.test_client()

    page = client.get("/")
    assert page.status_code == 200
    assert "密码同办公网密码" in page.get_data(as_text=True)
    assert 'data-auth-required="1"' in page.get_data(as_text=True)
    assert client.get("/healthz").status_code == 200
    assert client.post("/api/print", data={}).status_code == 401
    assert client.get("/api/status", headers={"X-LanPrint-Code": "0000"}).status_code == 401
    # 密码正确后能进入业务逻辑；这里没有 CUPS，所以不是 200，但绝不是 401
    assert client.get("/api/status", headers={"X-LanPrint-Code": "1234"}).status_code != 401


def test_upload_over_limit_is_rejected(tmp_path):
    app = create_app(make_config(tmp_path, max_file_mb=1))
    too_big = io.BytesIO(b"x" * (1024 * 1024 + 1))

    res = app.test_client().post(
        "/api/print", data={"file": (too_big, "big.pdf")}, content_type="multipart/form-data"
    )

    assert res.status_code == 413
    assert "1 MB" in res.get_json()["error"]
