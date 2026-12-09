"""文件识别、打印参数校验、提交前的文件处理与预览，以及经 pycups 提交、查询、删除打印任务。"""
import hashlib
import json
import logging
import math
import re
import secrets
import shutil
import subprocess
import threading
import time
import uuid
import zipfile
from dataclasses import asdict, dataclass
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
JOB_LIST_LIMIT = 50
PREVIEW_TTL = 3600  # 预览用的文件在服务器上最多保留这么久（秒）
PREVIEW_WIDTH = 1000  # 预览缩略图的宽度（像素）
_PREVIEW_SWEEP_INTERVAL = 300  # 清理过期预览的最小间隔（秒）
_PREVIEW_ID = re.compile(r"^[A-Za-z0-9_-]{16,64}$")

# 页面上“选择文件”允许的类型。只收能直接打印、能预览的文档，不收图片、纯文本和 PostScript
ACCEPT_EXTENSIONS = (
    "pdf", "doc", "docx", "rtf", "odt", "xls", "xlsx", "csv", "ods",
    "ppt", "pptx", "odp",
)
# 纯文本打出来是整页等宽字体，又没有预览，所以一律不收，提示用户先转成 PDF
_TEXT_EXTENSIONS = {"txt", "text", "log", "md", "asc"}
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

    处理方式为 native（CUPS 按内容直接识别）或 office（先用 LibreOffice 转成 PDF）。
    内容优先于扩展名：改了后缀的 PDF 照样按 PDF 打印，图片和伪装成文档的其它二进制
    文件则被拒绝。纯文本和 PostScript 没有预览、打印效果也差，一并拒绝。
    """
    ext = Path(filename.replace("\\", "/")).suffix.lower().lstrip(".")
    if b"%PDF-" in head[:1024]:
        return "native", "pdf"
    # PostScript（.ps / .eps）一般来自 LaTeX 或设计软件，算不出页数也没法预览
    if head.startswith((b"%!PS", b"\xc5\xd0\xd3\xc6")):
        raise PrintError("不支持 PostScript 文件，请先转成 PDF 再上传")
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
    if ext in _TEXT_EXTENSIONS:
        raise PrintError("不支持文本文件，请先转成 PDF 再上传")
    raise PrintError(f"不支持的文件类型：.{ext or '无扩展名'}")


def clean_title(filename: str) -> str:
    """把上传的文件名整理成可显示的任务名：去掉路径和控制字符，并限制长度。"""
    name = Path(filename.replace("\\", "/")).name
    name = "".join(ch for ch in name if ch.isprintable()).strip() or "未命名文件"
    # IPP 的 name 属性有长度上限，按字符边界截断
    while len(name.encode("utf-8")) > 200:
        name = name[:-1]
    return name


_soffice_lock = threading.Lock()

# LibreOffice 导出 PDF 时默认会把超过 300 dpi 的位图缩小。带阴影的形状、带透明通道的图片都是先栅格化成
# 高分辨率位图再逐张缩小，几十页的 PPT 光这一步就要十来秒。打印机是 600 dpi 的黑白机，图片保持原来的
# 像素已经足够清楚，所以关掉它。参数要跟在过滤器名后面，三类文档的过滤器名各不相同
_PDF_EXPORT_FILTER = {
    **dict.fromkeys(("doc", "docx", "dot", "dotx", "odt", "rtf"), "writer_pdf_Export"),
    **dict.fromkeys(("xls", "xlsx", "xltx", "ods", "csv"), "calc_pdf_Export"),
    **dict.fromkeys(("ppt", "pptx", "potx", "odp"), "impress_pdf_Export"),
}
_PDF_EXPORT_OPTIONS = (
    '{"ReduceImageResolution":{"type":"boolean","value":"false"},"Quality":{"type":"long","value":"90"}}'
)


def office_to_pdf(src: Path, profile_dir: Path, outdir: Path, timeout: int) -> Path:
    exe = shutil.which("soffice") or shutil.which("libreoffice")
    if not exe:
        raise PrintError("服务器没有安装 LibreOffice，无法直接打印 Office 文档，请先转成 PDF 再上传", 422)
    profile_dir.mkdir(parents=True, exist_ok=True)
    command = [
        exe, f"-env:UserInstallation={profile_dir.resolve().as_uri()}",
        "--headless", "--norestore", "--nolockcheck", "--nodefault",
    ]
    pdf = outdir / f"{src.stem}.pdf"
    export_filter = _PDF_EXPORT_FILTER.get(src.suffix[1:].lower(), "")
    try:
        # 同一个配置目录只能跑一个 soffice 实例，转换只能串行
        with _soffice_lock:
            # 带参数的写法 LibreOffice 7.4 起才认；不认时不出文件也不报错，所以再按默认方式转一遍
            for target in (f"pdf:{export_filter}:{_PDF_EXPORT_OPTIONS}", "pdf"):
                proc = subprocess.run(
                    command + ["--convert-to", target, "--outdir", str(outdir), str(src)],
                    stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
                )
                if proc.returncode == 0 and pdf.is_file():
                    return pdf
    except subprocess.TimeoutExpired:
        raise PrintError(f"文档转换超过 {timeout} 秒仍未完成，请先转成 PDF 再上传", 422)
    raise PrintError("文档转换失败，文件可能已损坏或设有打开密码，请先转成 PDF 再上传", 422)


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

NUMBER_UP_CHOICES = (1, 2, 4, 6, 9)
PAGE_SET_CHOICES = {"all", "odd", "even"}
# 一张纸打多页时，页面的排布顺序：Z 字形、倒 Z、N 字形、倒 N
LAYOUT_CHOICES = {"lrtb", "rlbt", "tblr", "btlr"}
BORDER_CHOICES = {"none", "single", "double"}
ORIENTATION_CHOICES = {"portrait", "landscape"}
SCALING_CHOICES = {"auto", "none"}  # auto：内容比纸大时缩小；none：实际大小，超出部分裁掉


@dataclass(frozen=True)
class PrintSpec:
    """页面上选的打印参数，已经校验过。"""

    copies: int
    ranges: tuple[tuple[int, int], ...]  # 页码范围（闭区间）
    page_set: str = "all"
    reverse: bool = False
    number_up: int = 1
    layout: str = "lrtb"
    border: str = "none"
    orientation: str = "portrait"
    scaling: str = "auto"

    def cups_options(self, pages_selected: bool = False) -> dict[str, str]:
        """交给 CUPS 的作业选项。

        pages_selected 表示页码和奇偶页已经由 LanPrint 选好（PDF 会另存一份只含这些页的文件），
        这时不能再把 page-ranges / page-set 交给 CUPS，否则会选两次。
        """
        options = {"copies": str(self.copies)}
        if not pages_selected:
            if self.ranges:
                options["page-ranges"] = ",".join(
                    f"{low}-{high}" if low != high else str(low) for low, high in self.ranges)
            if self.page_set != "all":
                options["page-set"] = self.page_set
        if self.number_up > 1:
            options["number-up"] = str(self.number_up)
            options["number-up-layout"] = self.layout
        if self.border != "none":
            options["page-border"] = self.border
        # 拼版时 CUPS 自己会旋转版面，再叠加 orientation-requested 会多转 90°（甚至上下颠倒），
        # 所以横向只在每张一页时交给 CUPS；拼版的方向由页面顺序决定
        if self.orientation == "landscape" and self.number_up == 1:
            options["orientation-requested"] = "4"
        if self.scaling == "none":
            options["print-scaling"] = "none"
        return options

    def selected_pages(self, total: int) -> list[int]:
        """算出要打印的页，以及它们的顺序。

        先按页码范围选（留空就是全部），再按页面的奇偶筛（奇数页 / 偶数页，手动双面用），
        需要逆序时把结果倒过来。重复的和超出总页数的页码都不要。
        """
        if self.ranges:
            pages = sorted({page for low, high in self.ranges for page in range(low, min(high, total) + 1)})
        else:
            pages = list(range(1, total + 1))
        if self.page_set != "all":
            wanted = 1 if self.page_set == "odd" else 0
            pages = [page for page in pages if page % 2 == wanted]
        if self.reverse:
            pages.reverse()
        return pages


def parse_print_spec(copies: str, page_ranges: str, page_set: str = "all", reverse: str = "",
                     number_up: str = "1", layout: str = "lrtb", border: str = "none",
                     orientation: str = "portrait", scaling: str = "auto") -> PrintSpec:
    """校验表单里的打印参数，不合法的值直接报错。"""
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
            ranges.append(tuple(sorted((first, last))))

    page_set = (page_set or "all").strip()
    if page_set not in PAGE_SET_CHOICES:
        raise PrintError("奇偶页选项不正确")

    try:
        n_up = int(number_up or "1")
    except ValueError:
        raise PrintError("每张页数的取值不正确")
    if n_up not in NUMBER_UP_CHOICES:
        raise PrintError("一张纸打几页，只能是 1、2、4、6 或 9")

    layout = (layout or "lrtb").strip()
    if layout not in LAYOUT_CHOICES:
        raise PrintError("页面顺序的取值不正确")

    border = (border or "none").strip()
    if border not in BORDER_CHOICES:
        raise PrintError("打印边框的取值不正确")

    orientation = (orientation or "portrait").strip()
    if orientation not in ORIENTATION_CHOICES:
        raise PrintError("纸张方向的取值不正确")

    scaling = (scaling or "auto").strip()
    if scaling not in SCALING_CHOICES:
        raise PrintError("缩放的取值不正确")

    return PrintSpec(
        copies=n_copies, ranges=tuple(ranges), page_set=page_set,
        reverse=str(reverse).strip().lower() in {"1", "true", "on", "yes"},
        number_up=n_up, layout=layout, border=border, orientation=orientation, scaling=scaling,
    )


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


# CUPS 打印过程中会把过滤器的日志写进 printer-state-message，正常完成的记录也写。
# 这些不是给用户看的提示，页面上一律不显示；真正的错误（如 Filter failed）照常显示
_BENIGN_MESSAGE = re.compile(
    r"(exited with no errors"
    r"|Processing page \d+"
    r"|Started filter"
    r"|Sending data to printer"
    r"|Print file was successfully transmitted"
    r"|Ready to print"
    r"|Job .* completed)",
    re.IGNORECASE,
)


def _printer_message(value) -> str:
    text = (value or "").strip() if isinstance(value, str) else ""
    if not text or _BENIGN_MESSAGE.search(text):
        return ""
    return text


def usb_printer_present(root: Path = Path("/sys/bus/usb/devices")) -> bool | None:
    """USB 总线上有没有打印机类的设备（USB 设备类 07）。HP Laser 105a 只走 USB，插着就在。

    拔了线 CUPS 也不会改队列状态，网页得自己看实情。读不到 USB 设备树的环境（非 Linux）
    返回 None，这时照旧只信 CUPS。
    """
    if not root.is_dir():
        return None
    for entry in root.iterdir():
        try:
            if (entry / "bInterfaceClass").read_text().strip() == "07":
                return True
        except OSError:
            continue
    return False


def printer_status(printer: str | None) -> dict:
    printers = _run(lambda conn: conn.getPrinters(), "读取打印机状态失败")
    name = printer or _run(lambda conn: conn.getDefault(), "读取打印机状态失败")
    if not name:
        raise PrintError("没有可用的打印队列，请在配置里设置 LANPRINT_PRINTER", 503)
    attrs = printers.get(name)
    if attrs is None:
        raise PrintError(f"打印队列 {name} 不存在，请检查 LANPRINT_PRINTER 配置", 503)
    state = attrs.get("printer-state", 3)
    reasons = [r for r in _keywords(attrs.get("printer-state-reasons")) if r != "none"]
    usb = usb_printer_present()
    if usb is False:
        reasons.append("usb-absent")
    return {
        "name": name,
        "label": attrs.get("printer-info") or name,
        "state": state,
        "state_label": PRINTER_STATE_LABEL.get(state, "未知"),
        "badge": PRINTER_BADGE.get(state, "bad"),
        "reasons": reasons,
        "message": _printer_message(attrs.get("printer-state-message")),
        "accepting": bool(attrs.get("printer-is-accepting-jobs", True)),
        "usb_present": usb,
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


# ----------------------------------------------------------- 提交前的处理与预览


@dataclass(frozen=True)
class Staged:
    """已经处理好、随时可以交给 CUPS 的文件。"""

    path: Path
    workdir: Path
    title: str
    is_pdf: bool
    pages: int | None  # PDF 的页数；读不出来是 None
    blank_pages_removed: int
    layout_warning: str


def stage(stream, filename: str, cfg: Config) -> Staged:
    """保存并识别上传的文件，按需转换、去掉末尾空白页。

    这一步不碰打印机。预览和打印用的都是它的结果，所以预览里看到的就是要打印的文件。
    """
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
            started = time.monotonic()
            path = office_to_pdf(office_src, cfg.spool_dir / "lo-profile", workdir, cfg.office_timeout)
            path, blank_removed = trim_trailing_blank_pages(path, workdir)
            LOG.info("“%s”转成 %d 页 PDF 用了 %.1f 秒", title, page_count(path) or 0, time.monotonic() - started)
            if ext in _WORD_EXTENSIONS:
                warning = layout_warning(path, office_src, blank_removed)
        elif ext == "pdf":
            path, blank_removed = trim_trailing_blank_pages(raw, workdir)
        else:
            path = raw

        is_pdf = kind == "office" or ext == "pdf"
        return Staged(
            path, workdir, title, is_pdf, page_count(path) if is_pdf else None, blank_removed, warning,
        )
    except BaseException:
        shutil.rmtree(workdir, ignore_errors=True)
        raise


def _extract_pages(pdf: Path, pages: list[int], workdir: Path, name: str = "selected.pdf") -> Path:
    """按给定顺序把 PDF 里的这些页另存一份。"""
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter()
    writer.append(PdfReader(str(pdf)), pages=[page - 1 for page in pages], import_outline=False)
    selected = workdir / name
    with selected.open("wb") as out:
        writer.write(out)
    return selected


# ------------------------------------------------------------ 按设置排版

# 交给 CUPS 的 pdftopdf 拼版时，横向和拼版的效果都由 CUPS 决定：横向只是把内容转 90° 印在
# 竖纸上，每张 2 页固定左右并排，出纸后常常得转纸才能读。这里改成自己排版：纸张方向真的决定
# 纸张横竖，每张多页按行列排，预览和打印用的是同一份排好的 PDF。
A4_POINTS = (595.0, 842.0)
PRINT_MARGIN = 12.5  # PPD 的 ImageableArea：左右各 12.5 磅，超出会被打印机裁掉
_SHEET_GRID = {1: (1, 1), 2: (2, 1), 4: (2, 2), 6: (3, 2), 9: (3, 3)}  # (行, 列)


def _multiply(first, second):
    """两个 PDF 变换矩阵相乘（先应用 second，再应用 first）。"""
    a1, b1, c1, d1, e1, f1 = first
    a2, b2, c2, d2, e2, f2 = second
    return (a1 * a2 + c1 * b2, b1 * a2 + d1 * b2,
            a1 * c2 + c1 * d2, b1 * c2 + d1 * d2,
            a1 * e2 + c1 * f2 + e1, b1 * e2 + d1 * f2 + f1)


def _shift(x, y):
    return (1.0, 0.0, 0.0, 1.0, x, y)


def _rotate(degrees):
    radians = math.radians(degrees)
    cosine, sine = math.cos(radians), math.sin(radians)
    return (cosine, sine, -sine, cosine, 0.0, 0.0)


def _scale(factor):
    return (factor, 0.0, 0.0, factor, 0.0, 0.0)


def _sheet_slots(number_up, layout):
    """每一页放在哪一格。lrtb 按行从左到右（Z 字形），tblr 按列从上到下（N 字形）。"""
    rows, columns = _SHEET_GRID[number_up]
    slots = []
    if layout in ("lrtb", "rlbt"):
        for row in range(rows):
            across = range(columns) if layout == "lrtb" else range(columns - 1, -1, -1)
            slots += [(row, column) for column in across]
    else:
        for column in range(columns):
            down = range(rows) if layout == "tblr" else range(rows - 1, -1, -1)
            slots += [(row, column) for row in down]
    return slots


def _page_turned(width, height, cell_width, cell_height, scaling):
    """页面放进格子里时要不要转 90°（横版内容放进竖格子时利用率更高）。"""
    if scaling == "none":
        return False
    straight = min(cell_width / width, cell_height / height)
    sideways = min(cell_width / height, cell_height / width)
    return sideways > straight + 1e-6


def _draw_border(sheet, x, y, width, height, border):
    """在格子的边界画一圈线（双线是两圈）。"""
    from pypdf import PageObject
    from pypdf.generic import DecodedStreamObject, NameObject

    commands = ["q", "0.6 w", "0 0 0 RG", f"{x:.2f} {y:.2f} {width:.2f} {height:.2f} re S"]
    if border == "double":
        inset = 2.0
        commands.append(f"{x + inset:.2f} {y + inset:.2f} {width - 2 * inset:.2f} {height - 2 * inset:.2f} re S")
    commands.append("Q")
    overlay = PageObject.create_blank_page(width=float(sheet.mediabox.width), height=float(sheet.mediabox.height))
    stream = DecodedStreamObject()
    stream.set_data(chr(10).join(commands).encode())
    overlay[NameObject("/Contents")] = stream
    sheet.merge_page(overlay)


def _compose_sheets(source: Path, pages: list[int], spec: PrintSpec, target: Path) -> list[bool]:
    """把选中的页按纸张方向、每张页数、边框和缩放排到纸上，返回哪些纸上的内容是转着的。

    缩放为“实际大小”时不缩放，只把页面居中放到格子里，超出纸张的部分会被裁掉。
    默认按格子等比缩放；页面比例和格子差得多时把页面转 90°，让内容尽量占满。
    """
    from pypdf import PdfReader, PdfWriter, Transformation

    reader = PdfReader(str(source))
    page_width, page_height = (A4_POINTS[1], A4_POINTS[0]) if spec.orientation == "landscape" else A4_POINTS
    inner_width, inner_height = page_width - 2 * PRINT_MARGIN, page_height - 2 * PRINT_MARGIN
    rows, columns = _SHEET_GRID[spec.number_up]
    cell_width, cell_height = inner_width / columns, inner_height / rows
    order = _sheet_slots(spec.number_up, spec.layout)
    writer = PdfWriter()
    turned = []
    for start in range(0, len(pages), spec.number_up):
        sheet = writer.add_blank_page(width=page_width, height=page_height)
        sheet_turned = False
        for slot, number in enumerate(pages[start:start + spec.number_up]):
            row, column = order[slot]
            x = PRINT_MARGIN + column * cell_width
            y = PRINT_MARGIN + (rows - 1 - row) * cell_height
            page = reader.pages[number - 1]
            page.transfer_rotation_to_content()
            box = page.cropbox
            width, height = float(box.width), float(box.height)
            left, bottom = float(box.left), float(box.bottom)
            if _page_turned(width, height, cell_width, cell_height, spec.scaling):
                factor, angle = min(cell_width / height, cell_height / width), 90
            elif spec.scaling == "none":
                factor, angle = 1.0, 0
            else:
                factor, angle = min(cell_width / width, cell_height / height), 0
            if angle:
                sheet_turned = True
            center_x, center_y = x + cell_width / 2, y + cell_height / 2
            matrix = _multiply(
                _multiply(_multiply(_shift(center_x, center_y), _rotate(angle)), _scale(factor)),
                _multiply(_shift(-width / 2, -height / 2), _shift(-left, -bottom)),
            )
            sheet.merge_transformed_page(page, Transformation(matrix))
            if spec.border != "none":
                _draw_border(sheet, x, y, cell_width, cell_height, spec.border)
        turned.append(sheet_turned)
    with target.open("wb") as out:
        writer.write(out)
    return turned


def _physical_pdf(logical: Path, target: Path) -> None:
    """把横向排好的纸顺时针转 90° 放回竖版 A4——打印机只会竖着进纸，出纸后把纸转过来看。"""
    from pypdf import PdfReader, PdfWriter, Transformation

    reader = PdfReader(str(logical))
    writer = PdfWriter()
    for page in reader.pages:
        width, height = float(page.mediabox.width), float(page.mediabox.height)
        physical = writer.add_blank_page(width=height, height=width)
        physical.merge_transformed_page(page, Transformation(_multiply(_shift(0, width), _rotate(-90))))
    with target.open("wb") as out:
        writer.write(out)


def _prepare_job(staged: Staged, spec: PrintSpec) -> tuple[Path, dict[str, str]]:
    """按参数准备好要提交的文件和 CUPS 选项。

    PDF 由 LanPrint 自己选页、排版，交给 CUPS 的已经是“一张纸一页”的文件，
    所以只发份数。读不出页数的 PDF 排不了版，仍把选项交给 CUPS。
    """
    if not staged.is_pdf or not staged.pages:
        return staged.path, spec.cups_options()
    pages = spec.selected_pages(staged.pages)
    if not pages:
        raise PrintError("所选的页码范围里没有可打印的页")
    composed = staged.workdir / "composed.pdf"
    try:
        _compose_sheets(staged.path, pages, spec, composed)
        path = composed
        if spec.orientation == "landscape":
            physical = staged.workdir / "composed-print.pdf"
            _physical_pdf(composed, physical)
            path = physical
        return path, {"copies": str(spec.copies), "print-scaling": "none"}
    except Exception as exc:
        # 这个 PDF 排不了版（加密、结构损坏等），退回让 CUPS 按选项处理
        LOG.warning("无法按设置排版，改由 CUPS 处理：%s", exc)
        composed.unlink(missing_ok=True)
        if pages == list(range(1, staged.pages + 1)):
            return staged.path, spec.cups_options()
        try:
            return _extract_pages(staged.path, pages, staged.workdir), spec.cups_options(pages_selected=True)
        except Exception as split_exc:
            LOG.warning("无法按页码拆分 PDF，改由 CUPS 选页：%s", split_exc)
            return staged.path, spec.cups_options()


def submit_staged(staged: Staged, form, cfg: Config, client: str) -> dict:
    """按表单里的打印参数把暂存的文件交给 CUPS，返回任务号等信息。"""
    spec = parse_print_spec(
        form.get("copies", "1"), form.get("page_ranges", ""), form.get("page_set", "all"),
        form.get("reverse", ""), form.get("number_up", "1"), form.get("layout", "lrtb"),
        form.get("border", "none"), form.get("orientation", "portrait"), form.get("scaling", "auto"),
    )
    path, options = _prepare_job(staged, spec)
    job_id = submit(path, staged.title, options, cfg.printer)
    remember(job_id, client)
    return {
        "job_id": job_id, "title": staged.title,
        "blank_pages_removed": staged.blank_pages_removed, "layout_warning": staged.layout_warning,
    }


def print_stream(stream, filename: str, form, cfg: Config, client: str) -> dict:
    """收到文件立刻打印（不经过预览），返回任务号等信息。"""
    staged = stage(stream, filename, cfg)
    try:
        return submit_staged(staged, form, cfg, client)
    finally:
        shutil.rmtree(staged.workdir, ignore_errors=True)


# ------------------------------------------------------------------------ 预览


def pdf_page_sizes(pdf: Path) -> list[list[float]] | None:
    """每页显示出来的宽和高（磅）。页面用它先占好位置，图片加载出来时版面不会跳动。读不出来返回 None。"""
    try:
        from pypdf import PdfReader

        sizes = []
        for page in PdfReader(str(pdf)).pages:
            box = page.cropbox
            width, height = float(box.width), float(box.height)
            if page.rotation % 180:
                width, height = height, width
            sizes.append([round(width, 1), round(height, 1)])
        return sizes
    except Exception:
        return None


_last_preview_sweep = 0.0


def _previews_dir(cfg: Config) -> Path:
    return cfg.spool_dir / "previews"


def _sweep_previews(cfg: Config) -> None:
    """删掉过期的预览。新建预览时顺带做，不用另起定时任务。"""
    global _last_preview_sweep
    now = time.monotonic()
    if now - _last_preview_sweep < _PREVIEW_SWEEP_INTERVAL:
        return
    _last_preview_sweep = now
    root = _previews_dir(cfg)
    if not root.is_dir():
        return
    for directory in root.iterdir():
        try:
            expired = time.time() - (directory / "meta.json").stat().st_mtime > PREVIEW_TTL
        except OSError:
            expired = True  # 目录是整个改名过来的，缺了说明文件就只会是写到一半留下的
        if expired:
            shutil.rmtree(directory, ignore_errors=True)


def _preview_record(preview_id: str, cfg: Config) -> tuple[Path, dict]:
    # 编号会被拼进路径，先确认它就是自己生成的那个样子
    if not _PREVIEW_ID.match(preview_id or ""):
        raise PrintError("预览不存在或已过期，请重新选择文件", 404)
    directory = _previews_dir(cfg) / preview_id
    try:
        meta = json.loads((directory / "meta.json").read_text(encoding="utf-8"))
        if not (directory / meta["file"]).is_file():
            raise OSError("暂存的文件不在了")
    except (OSError, ValueError, KeyError):
        raise PrintError("预览不存在或已过期，请重新选择文件", 404)
    return directory, meta


def create_preview(stream, filename: str, cfg: Config) -> dict:
    """收下文件并准备好预览。文件留在服务器上，打印时直接用它，不再上传和转换一遍。"""
    _sweep_previews(cfg)
    staged = stage(stream, filename, cfg)
    preview_id = secrets.token_urlsafe(16)
    meta = {
        "title": staged.title,
        "file": staged.path.name,
        "is_pdf": staged.is_pdf,
        "pages": staged.pages,
        "page_sizes": pdf_page_sizes(staged.path) if staged.pages else None,
        "blank_pages_removed": staged.blank_pages_removed,
        "layout_warning": staged.layout_warning,
    }
    try:
        # 先写说明文件再把整个目录改名过去，别的请求看到的预览一定是完整的
        (staged.workdir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        _previews_dir(cfg).mkdir(exist_ok=True)
        staged.workdir.rename(_previews_dir(cfg) / preview_id)
    except OSError as exc:
        shutil.rmtree(staged.workdir, ignore_errors=True)
        raise PrintError(f"保存预览失败：{exc}", 507) from exc
    return {"id": preview_id, **{key: value for key, value in meta.items() if key != "file"}}


def render_pdf_page(pdf: Path, page: int, image: Path, width: int) -> None:
    """把 PDF 的一页渲染成指定宽度的 PNG。先写临时文件再改名，同时请求同一页时不会读到半截图片。"""
    scratch = image.with_name(f"{image.stem}.{uuid.uuid4().hex}.png")
    try:
        subprocess.run(
            [
                "pdftoppm", "-f", str(page), "-l", str(page), "-singlefile", "-cropbox", "-png",
                "-scale-to-x", str(width), "-scale-to-y", "-1", str(pdf), str(scratch.with_suffix("")),
            ],
            check=True, stdin=subprocess.DEVNULL, capture_output=True, timeout=120,
        )
        scratch.replace(image)
    except subprocess.TimeoutExpired:
        raise PrintError("这一页渲染超时，请稍后重试", 504)
    except subprocess.CalledProcessError:
        raise PrintError("这一页渲染不出来，无法预览", 422)
    except OSError:
        raise PrintError("服务器没有安装 poppler-utils，无法生成预览", 503)
    finally:
        scratch.unlink(missing_ok=True)


def preview_page(preview_id: str, page: int, cfg: Config, large: bool = False) -> Path:
    """预览里某一页的图片。第一次访问时渲染，之后直接用渲染好的。"""
    directory, meta = _preview_record(preview_id, cfg)
    if not meta["is_pdf"] or not meta["pages"]:
        raise PrintError("这个文件没有页面预览", 404)
    if not 1 <= page <= meta["pages"]:
        raise PrintError("没有这一页", 404)
    width = PREVIEW_WIDTH * (2 if large else 1)
    image = directory / "pages" / f"{page}-{width}.png"
    if not image.is_file():
        image.parent.mkdir(exist_ok=True)
        render_pdf_page(directory / meta["file"], page, image, width)
    return image


def discard_preview(preview_id: str, cfg: Config) -> None:
    """删掉预览。换文件、打印完成时都会调用，文件不会在服务器上多留。"""
    if not _PREVIEW_ID.match(preview_id or ""):
        return
    shutil.rmtree(_previews_dir(cfg) / preview_id, ignore_errors=True)


# ------------------------------------------------- 按打印设置生成“实际出纸”的预览


def _layout_token(pages: list[int], spec: PrintSpec) -> str:
    """同一份文件、同样的选页和版式设置得到同一个编号，生成一次就能反复用。"""
    payload = json.dumps(
        ["compose-1", pages, spec.number_up, spec.layout, spec.border, spec.orientation, spec.scaling],
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


def preview_layout(preview_id: str, params, cfg: Config) -> dict:
    """算出每一张纸上有哪些页、多大、要不要转纸，不排整份文件。

    真正打开某一张时才用排那一张（见 preview_sheet）。几十页的文档打开第一页时，
    不用等所有页都排一遍。
    """
    directory, meta = _preview_record(preview_id, cfg)
    if not meta["is_pdf"] or not meta["pages"]:
        raise PrintError("这个文件没有页面预览", 404)
    spec = parse_print_spec(
        params.get("copies", "1"), params.get("page_ranges", ""), params.get("page_set", "all"),
        params.get("reverse", ""), params.get("number_up", "1"), params.get("layout", "lrtb"),
        params.get("border", "none"), params.get("orientation", "portrait"), params.get("scaling", "auto"),
    )
    pages = spec.selected_pages(meta["pages"])
    if not pages:
        raise PrintError("所选的页码范围里没有可打印的页")

    token = _layout_token(pages, spec)
    record_file = directory / f"layout-{token}.json"
    if not record_file.is_file():
        # 记下这次选了哪些页、用了什么设置，翻页时按它排那一张
        record_file.write_text(
            json.dumps({"pages": pages, "spec": asdict(spec)}, ensure_ascii=False), encoding="utf-8")
        for old in directory.glob("layout-*"):
            if old != record_file:
                old.unlink(missing_ok=True)
        for old in (directory / "sheets").glob("*.png"):
            if not old.name.startswith(f"{token}-"):
                old.unlink(missing_ok=True)

    page_width, page_height = (A4_POINTS[1], A4_POINTS[0]) if spec.orientation == "landscape" else A4_POINTS
    rows, columns = _SHEET_GRID[spec.number_up]
    cell_width = (page_width - 2 * PRINT_MARGIN) / columns
    cell_height = (page_height - 2 * PRINT_MARGIN) / rows
    groups = [pages[index:index + spec.number_up] for index in range(0, len(pages), spec.number_up)]
    source_sizes = meta.get("page_sizes") or []
    rotated = []
    for group in groups:
        if spec.orientation == "landscape":
            rotated.append(True)  # 横向的纸打印在竖纸上，出纸后要转 90°
            continue
        turned = False
        for number in group:
            size = source_sizes[number - 1] if number - 1 < len(source_sizes) else A4_POINTS
            if _page_turned(size[0], size[1], cell_width, cell_height, spec.scaling):
                turned = True
                break
        rotated.append(turned)
    return {
        "token": token,
        "sheets": len(groups),
        "page_sizes": [[page_width, page_height] for _ in groups],
        "groups": groups,
        "printed_pages": len(pages),
        "total_pages": meta["pages"],
        "rotated": rotated,
    }


def _stored_spec(record) -> PrintSpec:
    """从预览记录里还原排版设置（只用到和排版有关的几项）。"""
    stored = record["spec"]
    return PrintSpec(
        copies=1, ranges=(), page_set=stored.get("page_set", "all"), reverse=bool(stored.get("reverse")),
        number_up=int(stored["number_up"]), layout=stored["layout"], border=stored["border"],
        orientation=stored["orientation"], scaling=stored["scaling"],
    )


def preview_sheet(preview_id: str, token: str, sheet: int, cfg: Config, large: bool = False) -> Path:
    """预览里第几张纸的图片。第一次要看时只排这一张，之后直接用渲染好的。"""
    directory, meta = _preview_record(preview_id, cfg)
    if not re.fullmatch(r"[0-9a-f]{12}", token or ""):
        raise PrintError("预览已更新，请重新加载", 404)
    record_file = directory / f"layout-{token}.json"
    try:
        record = json.loads(record_file.read_text(encoding="utf-8"))
        pages = [int(number) for number in record["pages"]]
        spec = _stored_spec(record)
    except (OSError, ValueError, KeyError, TypeError):
        raise PrintError("预览已更新，请重新加载", 404)
    groups = [pages[index:index + spec.number_up] for index in range(0, len(pages), spec.number_up)]
    if not 1 <= sheet <= len(groups):
        raise PrintError("没有这一张", 404)

    width = PREVIEW_WIDTH * (2 if large else 1)
    image = directory / "sheets" / f"{token}-{sheet}-{width}.png"
    if not image.is_file():
        scratch = directory / f"sheet-{token}-{sheet}-{uuid.uuid4().hex}.pdf"
        try:
            _compose_sheets(directory / meta["file"], groups[sheet - 1], spec, scratch)
        except Exception as exc:
            LOG.warning("无法按打印设置排版：%s", exc)
            raise PrintError("这一张排不出来，可以直接打印或换一份 PDF 再试", 422) from exc
        try:
            image.parent.mkdir(exist_ok=True)
            render_pdf_page(scratch, 1, image, width)
        finally:
            scratch.unlink(missing_ok=True)
    return image


def print_preview(preview_id: str, form, cfg: Config, client: str) -> dict:
    """打印一个预览过的文件。没提交成功时保留预览，改一下参数还能接着打。"""
    directory, meta = _preview_record(preview_id, cfg)
    staged = Staged(
        directory / meta["file"], directory, meta["title"], meta["is_pdf"], meta["pages"],
        meta["blank_pages_removed"], meta["layout_warning"],
    )
    result = submit_staged(staged, form, cfg, client)
    shutil.rmtree(directory, ignore_errors=True)
    return result
