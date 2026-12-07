"""文件识别、打印参数校验，以及经 pycups 提交、查询、删除打印任务。"""
import logging
import re
import shutil
import subprocess
import threading
import unicodedata
import uuid
import zipfile
from pathlib import Path

try:
    import cups
except ImportError:  # 开发机上通常没有 pycups，只有 CUPS 相关的函数需要它
    cups = None

from .config import Config

LOG = logging.getLogger("lanprint")


class PrintError(Exception):
    """可以直接展示给用户的错误。"""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


MAX_COPIES = 99
NUMBER_UP_CHOICES = (1, 2, 4, 6, 9)
PAGE_SET_CHOICES = {"all", "odd", "even"}
JOB_LIST_LIMIT = 50

# 页面上“选择文件”允许的类型。只收文档，不收图片
ACCEPT_EXTENSIONS = (
    "pdf", "doc", "docx", "rtf", "odt", "xls", "xlsx", "csv", "ods",
    "ppt", "pptx", "odp", "txt", "log", "md", "ps", "eps",
)
TEXT_EXTENSIONS = {"txt", "text", "log", "md", "asc"}
# 这些类型都先交给 LibreOffice 转成 PDF
OFFICE_EXTENSIONS = {
    "doc", "docx", "dot", "dotx", "odt", "rtf",
    "xls", "xlsx", "xltx", "ods", "csv",
    "ppt", "pptx", "potx", "odp",
}
# 其中这些一定是 ZIP 容器。LibreOffice 对不认识的内容也会当文本导入并照常输出，
# 所以光看扩展名会把改了后缀的任意文件打成一张乱码页
_ZIP_OFFICE_EXTENSIONS = {"docx", "dotx", "xlsx", "xltx", "pptx", "potx", "odt", "ods", "odp"}
# Word 文档的 docProps/app.xml 里记着保存时的页数，可以拿来核对服务器上的排版有没有走样
_WORD_EXTENSIONS = {"docx", "dotx"}

PRINTER_STATE_LABEL = {3: "空闲", 4: "打印中", 5: "已停止"}
PRINTER_BADGE = {3: "ok", 4: "run"}
JOB_STATE_LABEL = {3: "排队中", 4: "已暂停", 5: "打印中", 6: "已停止", 7: "已取消", 8: "失败", 9: "已完成"}
JOB_BADGE = {3: "wait", 4: "hold", 5: "run", 6: "hold", 7: "bad", 8: "bad", 9: "ok"}

_JOB_ATTRS = [
    "job-id",  # pycups 靠它给结果建键，缺了它整个查询结果为空
    "job-name", "job-state", "job-state-reasons", "time-at-creation",
    "job-impressions-completed", "job-k-octets", "job-printer-state-message",
]

_ZIP_MAGIC = b"PK\x03\x04"
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_IMAGE_MAGICS = (
    b"\xff\xd8\xff",  # JPEG
    b"\x89PNG\r\n\x1a\n",
    b"GIF87a",
    b"GIF89a",
    b"BM",
    b"II*\x00",  # TIFF
    b"MM\x00*",
)
_TEXT_BOMS = (
    (b"\xff\xfe\x00\x00", "utf-32"),
    (b"\x00\x00\xfe\xff", "utf-32"),
    (b"\xff\xfe", "utf-16"),
    (b"\xfe\xff", "utf-16"),
)
_RANGE_ITEM = re.compile(r"^(\d{1,5})(?:\s*-\s*(\d{1,5}))?$")

# 用来认出“只剩一个居中页码”的页面。页码一般在页脚里，离纸底边不到 2.5 厘米；
# 正文不会进入底部页边距，所以只看纸底边附近那一小条，宁可不删，也不能误删正文
_PAGE_NUMBER_ZONE = 0.08
_PAGE_NUMBER_HEIGHT = 0.03
_PAGE_NUMBER_WIDTH = 0.3
_PAGE_NUMBER_INK = 0.001


# ---------------------------------------------------------------- 文件识别与转换


def classify(filename: str, head: bytes) -> tuple[str, str]:
    """判断文件该怎么处理，返回 (处理方式, 规范化扩展名)。

    处理方式为 native（CUPS 按内容直接识别）、text（转成 UTF-8 再交给 CUPS）
    或 office（先用 LibreOffice 转成 PDF）。内容优先于扩展名：改了后缀的 PDF
    照样按 PDF 打印，图片和伪装成文档的其它二进制文件则被拒绝。
    """
    ext = Path(filename.replace("\\", "/")).suffix.lower().lstrip(".")
    if b"%PDF-" in head[:1024]:
        return "native", "pdf"
    if head.startswith((b"%!PS", b"\xc5\xd0\xd3\xc6")):
        return "native", "ps"
    if head.startswith(_IMAGE_MAGICS):
        raise PrintError("只能打印文档，不支持图片。请先把图片转成 PDF 再上传")
    if head.startswith((_ZIP_MAGIC, _OLE_MAGIC)) and ext not in OFFICE_EXTENSIONS:
        raise PrintError(f"不支持的文件类型：.{ext or '无扩展名'}")
    if ext in _ZIP_OFFICE_EXTENSIONS and not head.startswith(_ZIP_MAGIC):
        raise PrintError(f"文件内容不是有效的 .{ext} 文档，请检查文件或先转成 PDF 再上传")
    if ext in OFFICE_EXTENSIONS:
        return "office", ext
    if head.startswith(b"{\\rtf"):
        return "office", "rtf"
    if ext in TEXT_EXTENSIONS:
        return "text", ext
    raise PrintError(f"不支持的文件类型：.{ext or '无扩展名'}")


def clean_title(filename: str) -> str:
    """把上传的文件名整理成可显示的任务名：去掉路径和控制字符，并限制长度。"""
    name = Path(filename.replace("\\", "/")).name
    name = "".join(ch for ch in name if ch.isprintable()).strip() or "未命名文件"
    # IPP 的 name 属性有长度上限，按字符边界截断
    while len(name.encode("utf-8")) > 200:
        name = name[:-1]
    return name


def _looks_like_text(text: str) -> bool:
    if not text:
        return False
    control = sum(1 for ch in text if unicodedata.category(ch) == "Cc" and ch not in "\t\r\n\f\v")
    return control / len(text) < 0.01


def decode_text(raw: bytes) -> str:
    """识别常见编码并解码成文本：带 BOM 的 UTF-16/32、UTF-8，然后是 GB18030（GBK 的超集）。"""
    try:
        text = None
        for bom, encoding in _TEXT_BOMS:
            if raw.startswith(bom):
                text = raw.decode(encoding)
                break
        if text is None:
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                # GB18030 几乎能解开任何字节序列，解完还得看它像不像文本
                text = raw.decode("gb18030", errors="replace")
    except UnicodeDecodeError:
        text = ""
    text = text.lstrip("\ufeff")
    if not _looks_like_text(text):
        raise PrintError("无法识别文件的文本编码，或者它不是文本文件")
    return text


def normalize_text(raw: bytes, dst: Path) -> Path:
    # 结尾的换行和换页符去掉，免得正文后面多出一张空白页
    dst.write_text(decode_text(raw).rstrip(), encoding="utf-8", newline="\n")
    return dst


_soffice_lock = threading.Lock()


def office_to_pdf(src: Path, profile_dir: Path, outdir: Path, timeout: int) -> Path:
    exe = shutil.which("soffice") or shutil.which("libreoffice")
    if not exe:
        raise PrintError("服务器没有安装 LibreOffice，无法直接打印 Office 文档，请先转成 PDF 再上传", 422)
    profile_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        exe, f"-env:UserInstallation={profile_dir.resolve().as_uri()}",
        "--headless", "--norestore", "--nolockcheck", "--nodefault",
        "--convert-to", "pdf", "--outdir", str(outdir), str(src),
    ]
    try:
        # 同一个配置目录只能跑一个 soffice 实例，转换只能串行
        with _soffice_lock:
            proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise PrintError(f"文档转换超过 {timeout} 秒仍未完成，请先转成 PDF 再上传", 422)
    pdf = outdir / f"{src.stem}.pdf"
    if proc.returncode != 0 or not pdf.is_file():
        raise PrintError("文档转换失败，文件可能已损坏或设有打开密码，请先转成 PDF 再上传", 422)
    return pdf


def recorded_page_count(docx: Path) -> int | None:
    """读取 Word/WPS 保存文档时记下的页数（docProps/app.xml 里的 Pages），读不到返回 None。"""
    try:
        with zipfile.ZipFile(docx) as archive:
            app_xml = archive.read("docProps/app.xml").decode("utf-8", errors="replace")
        pages = int(re.search(r"<Pages>(\d+)</Pages>", app_xml).group(1))
    except (OSError, ValueError, AttributeError, KeyError, zipfile.BadZipFile):
        return None
    return pages or None


def page_count(pdf: Path) -> int | None:
    try:
        from pypdf import PdfReader

        return len(PdfReader(str(pdf)).pages)
    except Exception:
        return None


def layout_warning(converted: Path, source: Path, blank_removed: int = 0) -> str:
    """服务器上是用 LibreOffice 排版的，和 Word 不一定一致；页数对不上时提醒用户。

    最常见的原因是服务器缺文档用到的字体，被别的字体顶替后行高变了。
    converted 是去掉末尾空白页之后的文件；blank_removed 是去掉的页数。去掉之前的页数
    （Word 里能看到那张空白页）和去掉之后的页数（Word 里没有）只要有一个和保存时对得上，就不算走样。
    """
    expected, actual = recorded_page_count(source), page_count(converted)
    if not expected or not actual or expected in (actual, actual + blank_removed):
        return ""
    return f"注意：转换后为 {actual} 页，文档保存时为 {expected} 页，排版可能有出入，建议转成 PDF 后再上传"


# ------------------------------------------------------------------ 末尾空白页


def _render_page(pdf: Path, page: int, workdir: Path):
    """把 PDF 的一页渲染成灰度位图。50 dpi 足够判断页面上有没有东西。"""
    from PIL import Image

    prefix = workdir / f"page-{page}"
    subprocess.run(
        ["pdftoppm", "-f", str(page), "-l", str(page), "-r", "50", "-gray", "-png", str(pdf), str(prefix)],
        check=True, stdin=subprocess.DEVNULL, capture_output=True, timeout=60,
    )
    rendered = next(workdir.glob(f"page-{page}-*.png"))
    with Image.open(rendered) as im:
        gray = im.convert("L")
    rendered.unlink()
    return gray


def is_blank_page(gray) -> bool:
    """整页没有墨迹算空白；只剩页脚里居中的一个小页码也算。

    只要正文区域有一点内容就不算，宁可多打一张空白页，也不能丢掉正文。
    """
    from PIL import ImageOps

    width, height = gray.size
    box = ImageOps.invert(gray).getbbox()
    if box is None:
        return True
    left, top, right, bottom = box
    in_footer = top >= (1 - _PAGE_NUMBER_ZONE) * height
    centered = abs((left + right) / 2 - width / 2) <= 0.1 * width
    small = right - left <= _PAGE_NUMBER_WIDTH * width and bottom - top <= _PAGE_NUMBER_HEIGHT * height
    ink = sum(gray.histogram()[:160])
    return in_footer and centered and small and ink / (width * height) <= _PAGE_NUMBER_INK


def trim_trailing_blank_pages(pdf: Path, workdir: Path) -> tuple[Path, int]:
    """去掉文档末尾的空白页，返回 (用来打印的文件, 去掉的页数)。

    Word 文档结尾常多出一个空段落或分页符，转成 PDF 后正好挤成一张空白页。
    """
    try:
        from pypdf import PdfReader, PdfWriter

        reader = PdfReader(str(pdf))
        total = len(reader.pages)
    except Exception:
        return pdf, 0  # 加密或损坏的 PDF 交给 CUPS 去报错

    blank = 0
    for page in range(total, 1, -1):  # 不看第 1 页，保证不会把文档删空
        try:
            if not is_blank_page(_render_page(pdf, page, workdir)):
                break
        except Exception as exc:
            LOG.warning("第 %d 页无法渲染，不再检查末尾空白页：%s", page, exc)
            break
        blank += 1
    if not blank:
        return pdf, 0

    writer = PdfWriter()
    for page in reader.pages[: total - blank]:
        writer.add_page(page)
    trimmed = workdir / "trimmed.pdf"
    with trimmed.open("wb") as out:
        writer.write(out)
    return trimmed, blank


# -------------------------------------------------------------------- 打印参数


def build_options(copies: str, page_ranges: str, number_up: str, page_set: str) -> dict[str, str]:
    """把表单参数整理成 CUPS 作业选项，不合法的值直接报错。"""
    try:
        n_copies = int((copies or "1").strip())
    except ValueError:
        raise PrintError("份数必须是整数")
    if not 1 <= n_copies <= MAX_COPIES:
        raise PrintError(f"份数须在 1 到 {MAX_COPIES} 之间")

    ranges = []
    if page_ranges.strip():
        for item in page_ranges.split(","):
            match = _RANGE_ITEM.match(item.strip())
            if not match:
                raise PrintError("页码范围格式不正确，示例：1-3,5")
            first, last = int(match.group(1)), int(match.group(2) or match.group(1))
            if first == 0 or last == 0:
                raise PrintError("页码从 1 开始")
            low, high = sorted((first, last))
            ranges.append(str(low) if low == high else f"{low}-{high}")

    try:
        n_up = int(number_up or "1")
    except ValueError:
        raise PrintError("每张页数的取值不正确")
    if n_up not in NUMBER_UP_CHOICES:
        raise PrintError("一张纸打几页，只能是 1、2、4、6 或 9")

    page_set = (page_set or "all").strip()
    if page_set not in PAGE_SET_CHOICES:
        raise PrintError("奇偶页选项不正确")

    options = {"copies": str(n_copies)}
    if ranges:
        options["page-ranges"] = ",".join(ranges)
    if n_up > 1:
        options["number-up"] = str(n_up)
    if page_set != "all":
        options["page-set"] = page_set
    return options


# ------------------------------------------------------------------- CUPS 操作

_job_meta: dict[int, dict] = {}


def remember(job_id: int, client: str) -> None:
    """记下任务来自哪台设备；CUPS 的任务属性里没有客户端地址。"""
    _job_meta[job_id] = {"client": client}


def lookup(job_id: int) -> dict:
    return _job_meta.get(job_id, {})


def _run(action, fallback: str):
    if cups is None:
        raise PrintError("这台机器上没有安装 pycups，无法操作打印机", 503)
    try:
        return action(cups.Connection())
    except cups.IPPError as exc:
        status = exc.args[0] if exc.args else 0
        if status == getattr(cups, "IPP_NOT_FOUND", -1):
            raise PrintError("任务不存在或已经结束", 404)
        if status in {getattr(cups, name, -1) for name in ("IPP_NOT_AUTHORIZED", "IPP_FORBIDDEN", "IPP_NOT_AUTHENTICATED")}:
            raise PrintError("打印服务拒绝了这次操作（权限不足）", 403)
        detail = exc.args[1] if len(exc.args) > 1 else exc
        raise PrintError(f"{fallback}：{detail}", 502)
    except RuntimeError:
        raise PrintError("连不上打印服务（CUPS），请检查它是否在运行", 503)


def _queue_name(conn, configured: str | None) -> str:
    name = configured or conn.getDefault()
    if not name:
        raise PrintError("没有可用的打印队列，请在配置里设置 LANPRINT_PRINTER", 503)
    return name


def _keywords(value) -> list[str]:
    """pycups 对单值关键字属性返回 str，多值返回 list，这里统一成 list。"""
    if not value:
        return []
    return value.split() if isinstance(value, str) else [str(v) for v in value]


def printer_status(printer: str | None) -> dict:
    printers = _run(lambda conn: conn.getPrinters(), "读取打印机状态失败")
    name = printer or _run(lambda conn: conn.getDefault(), "读取打印机状态失败")
    if not name:
        raise PrintError("没有可用的打印队列，请在配置里设置 LANPRINT_PRINTER", 503)
    attrs = printers.get(name)
    if attrs is None:
        raise PrintError(f"打印队列 {name} 不存在，请检查 LANPRINT_PRINTER 配置", 503)
    state = attrs.get("printer-state", 3)
    return {
        "name": name,
        "label": attrs.get("printer-info") or name,
        "state": state,
        "state_label": PRINTER_STATE_LABEL.get(state, "未知"),
        "badge": PRINTER_BADGE.get(state, "bad"),
        "reasons": [r for r in _keywords(attrs.get("printer-state-reasons")) if r != "none"],
        "message": attrs.get("printer-state-message") or "",
        "accepting": bool(attrs.get("printer-is-accepting-jobs", True)),
    }


def recent_jobs(limit: int = JOB_LIST_LIMIT) -> list[dict]:
    raw = _run(
        lambda conn: conn.getJobs(which_jobs="all", my_jobs=True, limit=limit, requested_attributes=_JOB_ATTRS),
        "读取打印任务失败",
    )
    jobs = []
    for job_id in sorted(raw, reverse=True)[:limit]:
        attrs = raw[job_id]
        state = attrs.get("job-state")
        jobs.append({
            "id": job_id,
            "title": attrs.get("job-name", ""),
            "state": state,
            "state_label": JOB_STATE_LABEL.get(state, "未知"),
            "badge": JOB_BADGE.get(state, "hold"),
            "reasons": _keywords(attrs.get("job-state-reasons")),
            "message": attrs.get("job-printer-state-message") or "",
            "pages": attrs.get("job-impressions-completed", 0),
            "created": attrs.get("time-at-creation", 0),
            "size": attrs.get("job-k-octets", 0) * 1024,
            "client": lookup(job_id).get("client", ""),
        })
    for job_id in set(_job_meta) - set(raw):
        _job_meta.pop(job_id, None)
    return jobs


def submit(path: Path, title: str, options: dict[str, str], printer: str | None) -> int:
    def action(conn):
        name = _queue_name(conn, printer)
        return conn.printFile(name, str(path), title, options)

    return _run(action, "提交打印任务失败")


def cancel_job(job_id: int) -> None:
    _run(lambda conn: conn.cancelJob(job_id), "取消任务失败")


def delete_job(job_id: int) -> None:
    """取消（如果还在排队）并删除这条打印记录。"""
    _run(lambda conn: conn.cancelJob(job_id, purge_job=True), "删除打印记录失败")
    _job_meta.pop(job_id, None)


def clear_jobs() -> int:
    raw = _run(
        lambda conn: conn.getJobs(which_jobs="all", my_jobs=True, requested_attributes=["job-id"]),
        "读取打印任务失败",
    )
    for job_id in list(raw):
        delete_job(job_id)
    return len(raw)


def print_stream(stream, filename: str, form, cfg: Config, client: str) -> dict:
    """保存并识别上传的文件，按需转换后交给 CUPS，返回任务号。"""
    title = clean_title(filename)
    workdir = cfg.spool_dir / uuid.uuid4().hex
    workdir.mkdir(parents=True)
    try:
        raw = workdir / "upload"
        with raw.open("wb") as out:
            shutil.copyfileobj(stream, out)
        if raw.stat().st_size == 0:
            raise PrintError("文件是空的")
        with raw.open("rb") as src:
            kind, ext = classify(filename, src.read(1024))

        blank_removed, warning = 0, ""
        if kind == "office":
            office_src = workdir / f"document.{ext}"
            raw.rename(office_src)
            path = office_to_pdf(office_src, cfg.spool_dir / "lo-profile", workdir, cfg.office_timeout)
            path, blank_removed = trim_trailing_blank_pages(path, workdir)
            if ext in _WORD_EXTENSIONS:
                warning = layout_warning(path, office_src, blank_removed)
        elif kind == "text":
            path = normalize_text(raw.read_bytes(), workdir / "document.txt")
        elif ext == "pdf":
            path, blank_removed = trim_trailing_blank_pages(raw, workdir)
        else:
            path = raw

        options = build_options(
            form.get("copies", "1"), form.get("page_ranges", ""),
            form.get("number_up", "1"), form.get("page_set", "all"),
        )
        job_id = submit(path, title, options, cfg.printer)
        remember(job_id, client)
        return {
            "job_id": job_id, "title": title, "blank_pages_removed": blank_removed, "layout_warning": warning,
        }
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
