(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const AUTH_REQUIRED = document.body.dataset.authRequired === "1";
  const CODE_KEY = "lanprint.accessCode";
  // IPP 的 job-state：3 排队、4 暂停、5 打印中、6 停止，这几种状态下任务还可以取消
  const ACTIVE_STATES = new Set([3, 4, 5, 6]);
  const PRINTER_REASON_HINTS = {
    "media-empty": "打印机缺纸",
    "media-low": "打印机纸量不足",
    "media-needed": "打印机缺纸",
    "toner-low": "碳粉不足",
    "toner-empty": "碳粉已用完",
    "marker-supply-low": "耗材不足",
    "marker-supply-empty": "耗材已用完",
    "cover-open": "打印机盖未合上",
    "offline": "打印机离线（关机或数据线没接好）",
    "paused": "打印队列已暂停",
    "connecting-to-device": "正在连接打印机",
    "input-tray-missing": "纸盒没装好",
    "jammed": "打印机卡纸",
  };
  const JOB_REASON_HINTS = {
    "job-hold-until-specified": "已暂停，等待放行",
    "printer-stopped": "打印队列已停止",
    "service-off-line": "打印机离线",
    "document-format-error": "打印机不支持该文件格式",
    "processing-to-stop-point": "正在停止",
    "job-completed-with-errors": "打印过程中出错",
    "job-completed-with-warnings": "打印完成，但有警告",
  };
  // 页码范围的写法，和服务器上校验用的是同一条规则
  const RANGE_ITEM = /^(\d{1,5})(?:\s*-\s*(\d{1,5}))?$/;
  // 页面显示不出来时按 A4 的比例先占位
  const FALLBACK_RATIO = [595, 842];

  const els = {
    dropzone: $("dropzone"),
    fileInput: $("file-input"),
    copies: $("copies"),
    ranges: $("page-ranges"),
    pageSet: $("page-set"),
    reverse: $("reverse"),
    nup: $("number-up"),
    layout: $("layout"),
    border: $("border"),
    orientation: $("orientation"),
    scaling: $("scaling"),
    printBtn: $("print-btn"),
    queue: $("queue-list"),
    previewCard: $("preview-card"),
    previewEmpty: $("preview-empty"),
    previewList: $("preview-list"),
    viewer: $("viewer"),
    viewerImg: $("viewer-img"),
    viewerCaption: $("viewer-caption"),
    viewerPrev: $("viewer-prev"),
    viewerNext: $("viewer-next"),
    viewerClose: $("viewer-close"),
    printerName: $("printer-name"),
    printerState: $("printer-state"),
    note: $("printer-note"),
    jobs: $("jobs"),
    jobsEmpty: $("jobs-empty"),
    overlay: $("auth-overlay"),
    authForm: $("auth-form"),
    authCode: $("auth-code"),
    authError: $("auth-error"),
  };

  // 每一项是 { file, status, preview, pending, error, section, figures, urls }。
  // preview 是服务器返回的预览信息，pending 是还没完成的预览请求，urls 是图片占用的 blob 地址
  let queue = [];
  let busy = false;
  let printerReady = false;
  let refreshing = false;
  let timer = null;
  let wantsPrint = false; // 因为密码不对而中断的打印，输完密码接着打
  let viewerItem = null;
  let viewerPage = 0;
  const owners = new WeakMap(); // 缩略图 <img> -> 它所属的文件

  // ------------------------------------------------------------------ 访问密码

  // 后台可能随时开启或修改密码，所以不管页面加载时要不要密码，都把存过的密码带上
  function accessCode() {
    return localStorage.getItem(CODE_KEY) || "";
  }

  function showAuth(message) {
    els.authError.textContent = message || "";
    els.authError.hidden = !message;
    els.overlay.hidden = false;
    els.authCode.focus();
  }

  function authError(message) {
    showAuth(message);
    const err = new Error(message || "请输入密码");
    err.auth = true;
    return err;
  }

  // 服务器明确说明了原因的错误（文件不支持、转换失败、参数不对……）记在 err.server 上。
  // 预览和打印走的是同一套处理，这种错再试一次结果也一样
  function requestError(status, data) {
    const err = new Error(data.error || `请求失败（HTTP ${status}）`);
    err.server = status < 500 && Object.keys(data).length > 0;
    return err;
  }

  async function api(path, options = {}) {
    const headers = Object.assign({}, options.headers);
    if (accessCode()) headers["X-LanPrint-Code"] = accessCode();
    const res = await fetch(path, Object.assign({}, options, { headers }));
    const data = await res.json().catch(() => ({}));
    if (res.status === 401) throw authError(data.error);
    if (!res.ok) throw requestError(res.status, data);
    return data;
  }

  function postForm(url, form, status, waiting) {
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", url);
      if (accessCode()) xhr.setRequestHeader("X-LanPrint-Code", accessCode());
      xhr.upload.onprogress = (event) => {
        if (event.lengthComputable) setStatus(status, `上传 ${Math.round((event.loaded / event.total) * 100)}%`);
      };
      xhr.upload.onload = () => setStatus(status, waiting);
      xhr.onload = () => {
        let data = {};
        try {
          data = JSON.parse(xhr.responseText);
        } catch (err) {
          // 不是 JSON 时按错误处理
        }
        if (xhr.status === 401) reject(authError(data.error));
        else if (xhr.status >= 300) reject(requestError(xhr.status, data));
        else resolve(data);
      };
      xhr.onerror = () => reject(new Error("网络错误，上传中断"));
      xhr.send(form);
    });
  }

  // ---------------------------------------------------------------------- 预览

  function setStatus(el, text, kind) {
    el.textContent = text;
    el.className = `status${kind ? ` ${kind}` : ""}`;
  }

  // 选好文件就先上传并转换。预览和打印用的是服务器上同一份结果：点打印时只是把它交给打印机，
  // 不用再上传、再转换一遍，所以预览里看到的就是打出来的样子
  function addFiles(fileList) {
    const files = Array.from(fileList);
    if (!files.length || busy) return;
    // 换了文件，旧文件的预览就没用了，让服务器删掉
    for (const item of queue) {
      if (item.preview) api(`/api/previews/${item.preview.id}`, { method: "DELETE" }).catch(() => {});
      for (const url of item.urls) URL.revokeObjectURL(url);
    }
    if (els.viewer.open) els.viewer.close();
    els.queue.replaceChildren();
    els.previewList.replaceChildren();
    els.previewEmpty.hidden = false;
    queue = files.map((file) => {
      const row = document.createElement("li");
      const name = document.createElement("span");
      name.className = "name";
      name.textContent = file.name;
      const status = document.createElement("span");
      status.className = "status";
      status.textContent = formatSize(file.size);
      row.append(name, status);
      els.queue.append(row);
      return { file, status, preview: null, pending: null, error: null, section: null, figures: [], urls: new Set() };
    });
    for (const item of queue) startPreview(item);
    updateButtons();
  }

  function startPreview(item) {
    const form = new FormData();
    form.append("file", item.file, item.file.name);
    setStatus(item.status, formatSize(item.file.size));
    item.error = null;
    item.pending = postForm("/api/previews", form, item.status, "转换中…")
      .then((preview) => {
        item.preview = preview;
        renderPreview(item);
      })
      .catch((err) => {
        item.error = err;
      })
      .finally(() => {
        item.pending = null;
        showPreviewState(item);
      });
    return item.pending;
  }

  function showPreviewState(item) {
    if (item.error) {
      setStatus(item.status, item.error.auth ? "等输入密码后继续" : item.error.message, item.error.auth ? "" : "bad");
    } else if (item.preview) {
      setStatus(item.status, item.preview.pages ? `${item.preview.pages} 页` : "没有预览，可以直接打印");
    }
  }

  function pageUrl(preview, page, large) {
    return `/api/previews/${preview.id}/pages/${page}${large ? "?size=large" : ""}`;
  }

  function sheetUrl(preview, token, sheet, large) {
    return `/api/previews/${preview.id}/sheets/${token}/${sheet}${large ? "?size=large" : ""}`;
  }

  function note(text, kind = "info") {
    const paragraph = document.createElement("p");
    paragraph.className = `preview-note ${kind}`;
    paragraph.textContent = text;
    return paragraph;
  }

  // 每张 1、2 页时页面顺序没有作用（2 页总是左右并排）；拼版时纸张方向由拼版决定
  function updateOptionStates() {
    const nUp = Number(els.nup.value);
    els.layout.disabled = nUp < 4;
    els.orientation.disabled = nUp > 1;
    if (nUp < 4) els.layout.value = "lrtb";
    if (nUp > 1) els.orientation.value = "portrait"; // 禁用时显示的值要和实际行为一致
    els.layout.title = nUp < 4 ? "每张 4 页以上，页面顺序才有区别" : "";
    els.orientation.title = nUp > 1 ? "拼版时纸张方向由拼版决定" : "";
  }

  function makeGrid(count) {
    const grid = document.createElement("div");
    grid.className = `preview-grid pages-${Math.min(count, 2)}`;
    return grid;
  }

  function makeFigure(item, url, width, height, caption, index) {
    const figure = document.createElement("figure");
    figure.className = "preview-page";
    const img = document.createElement("img");
    img.alt = "";
    img.decoding = "async";
    if (width && height) img.style.aspectRatio = `${width} / ${height}`;
    img.dataset.url = url;
    owners.set(img, item);
    pageObserver.observe(img);
    const label = document.createElement("figcaption");
    label.textContent = caption;
    figure.append(img, label);
    figure.addEventListener("click", () => openViewer(item, index));
    return figure;
  }

  function clearFigures(item) {
    for (const figure of item.figures) pageObserver.unobserve(figure.querySelector("img"));
    for (const url of item.urls) URL.revokeObjectURL(url);
    item.urls.clear();
    item.figures = [];
    if (viewerItem === item && els.viewer.open) els.viewer.close();
  }

  // 没生成“实际出纸”的预览时，显示原文档的每一页，并标出不会打印的页
  function fillPages(item) {
    const preview = item.preview;
    const sizes = preview.page_sizes || Array.from({ length: preview.pages }, () => FALLBACK_RATIO);
    clearFigures(item);
    const grid = makeGrid(sizes.length);
    item.figures = sizes.map(([width, height], index) =>
      makeFigure(item, pageUrl(preview, index + 1, false), width, height, `第 ${index + 1} 页`, index));
    grid.append(...item.figures);
    item.host.replaceChildren(grid);
    item.view = { mode: "pages" };
    item.hint.hidden = true;
    refreshSelection();
  }

  // 显示按当前设置拼好的每一张纸
  function fillSheets(item, layout) {
    const preview = item.preview;
    const sizes = layout.page_sizes || Array.from({ length: layout.sheets }, () => FALLBACK_RATIO);
    clearFigures(item);
    const grid = makeGrid(sizes.length);
    item.figures = sizes.map(([width, height], index) => {
      const pages = layout.groups[index] || [];
      const caption = pages.length === 1
        ? `第 ${index + 1} 张 · 第 ${pages[0]} 页`
        : `第 ${index + 1} 张 · 第 ${pages.join("、")} 页`;
      return makeFigure(item, sheetUrl(preview, layout.token, index + 1, false), width, height, caption, index);
    });
    grid.append(...item.figures);
    item.host.replaceChildren(grid);
    item.view = { mode: "sheets", token: layout.token, groups: layout.groups };
    const sheets = layout.sheets;
    item.summary.textContent = layout.printed_pages === layout.total_pages && sheets === layout.total_pages
      ? `共 ${layout.total_pages} 页`
      : `共 ${layout.total_pages} 页，将打印 ${layout.printed_pages} 页${sheets > 1 ? `，拼成 ${sheets} 张` : ""}`;
    const nUp = Number(els.nup.value);
    if (layout.rotated) {
      item.hint.textContent = "这张纸上的内容是旋转的，出纸后要转纸阅读。";
    } else if (nUp > 1) {
      item.hint.textContent = "每张纸拼了多页，纸还是 A4。";
    } else {
      item.hint.textContent = "";
    }
    item.hint.hidden = !item.hint.textContent;
  }

  function renderPreview(item) {
    const preview = item.preview;
    const section = document.createElement("section");
    section.className = "preview-doc";
    item.section = section;

    const head = document.createElement("div");
    head.className = "preview-head";
    const name = document.createElement("h3");
    name.textContent = preview.title;
    const summary = document.createElement("p");
    summary.className = "preview-summary";
    item.summary = summary;
    head.append(name, summary);
    section.append(head);
    if (preview.blank_pages_removed) section.append(note(`已去掉末尾 ${preview.blank_pages_removed} 页空白页`));
    if (preview.layout_warning) section.append(note(preview.layout_warning, "warning"));

    item.host = document.createElement("div");
    section.append(item.host);
    item.hint = note("");
    item.hint.hidden = true;
    section.append(item.hint);
    if (preview.pages) {
      fillPages(item);
    } else {
      item.host.append(note("这个文件没有预览，确认无误后可以直接打印"));
    }

    els.previewList.append(section);
    els.previewEmpty.hidden = true;
    if (preview.pages) scheduleLayout(0);
  }

  function removePreview(item) {
    if (item.section) item.section.remove();
    item.section = null;
    clearFigures(item);
    item.view = null;
    item.preview = null;
    if (viewerItem === item && els.viewer.open) els.viewer.close();
    els.previewEmpty.hidden = els.previewList.childElementCount > 0;
  }

  // 缩略图等到快滚进屏幕时再加载，几十页的文档不会一上来就全部下载
  const pageObserver = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      pageObserver.unobserve(entry.target);
      loadThumbnail(entry.target);
    }
  }, { rootMargin: "600px 0px" });

  async function fetchPageImage(url) {
    const headers = {};
    if (accessCode()) headers["X-LanPrint-Code"] = accessCode();
    const res = await fetch(url, { headers });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      if (res.status === 401) throw authError(data.error);
      throw requestError(res.status, data);
    }
    return URL.createObjectURL(await res.blob());
  }

  function loadThumbnail(img) {
    fetchPageImage(img.dataset.url)
      .then((url) => {
        owners.get(img).urls.add(url);
        img.src = url;
        img.alt = img.parentElement.querySelector("figcaption").textContent;
      })
      .catch((err) => {
        if (!err.auth) img.alt = "加载失败";
      });
  }

  // ------------------------------------------------------------ 哪些页会打印
  // 规则和服务器上选页的规则（PrintSpec.selected_pages）一致：
  // 页码从小到大，重复的和超出总页数的都不要；页码留空就是全部。

  // 返回页码范围的数组；格式不对时返回 null，这时不做标记，提交时由服务器报错
  function parseRanges(text) {
    if (!text.trim()) return [];
    const ranges = [];
    for (const part of text.split(",")) {
      const match = RANGE_ITEM.exec(part.trim());
      if (!match) return null;
      const first = Number(match[1]);
      const last = Number(match[2] || match[1]);
      if (first === 0 || last === 0) return null;
      ranges.push([Math.min(first, last), Math.max(first, last)]);
    }
    return ranges;
  }

  function planPages(ranges, total) {
    const pages = new Set();
    if (!ranges.length) {
      for (let page = 1; page <= total; page++) pages.add(page);
      return pages;
    }
    for (const [low, high] of ranges) {
      for (let page = low; page <= Math.min(high, total); page++) pages.add(page);
    }
    return pages;
  }

  // 和服务器上一样：先按页码范围选，再按页面的奇偶筛（逆序不改变哪些页会打印）
  function selectPages(ranges, total, pageSet) {
    let pages = [...planPages(ranges, total)].sort((a, b) => a - b);
    if (pageSet !== "all") {
      const wanted = pageSet === "odd" ? 1 : 0;
      pages = pages.filter((page) => page % 2 === wanted);
    }
    return pages;
  }

  function describe(pages, total, nUp) {
    if (pages.length === 0) return "按现在的设置没有可打印的页，请检查页码";
    const sheets = Math.ceil(pages.length / nUp);
    const layout = nUp > 1 ? `，拼成 ${sheets} 张` : "";
    if (pages.length === total) return `共 ${total} 页${layout}`;
    return `将打印 ${pages.length} 页${layout}，变暗的页不打印`;
  }

  // 改了页码、奇偶或每张页数之后，重新标出不打印的页（只在逐页预览时有用）
  function refreshSelection() {
    const ranges = parseRanges(els.ranges.value);
    const nUp = Number(els.nup.value);
    for (const item of queue) {
      if (!item.preview || !item.preview.pages) continue;
      if (!item.view || item.view.mode !== "pages") continue;
      const total = item.preview.pages;
      if (!ranges) {
        item.summary.textContent = "页码格式不正确，示例：1-3,5";
        item.figures.forEach((figure) => figure.classList.remove("skipped"));
        continue;
      }
      const pages = selectPages(ranges, total, els.pageSet.value);
      item.summary.textContent = describe(pages, total, nUp);
      const chosen = new Set(pages);
      item.figures.forEach((figure, index) => {
        figure.classList.toggle("skipped", !chosen.has(index + 1));
      });
    }
  }

  // -------------------------------------------------- 按设置生成“实际出纸”的预览

  let layoutTimer = null;

  function scheduleLayout(delay = 300) {
    clearTimeout(layoutTimer);
    layoutTimer = setTimeout(refreshLayout, delay);
  }

  // 每次设置变化都请服务器用 CUPS 的过滤器重新拼版，拿到每一张纸的样子
  async function refreshLayout() {
    for (const item of queue) {
      if (!item.preview || !item.preview.pages || !item.section) continue;
      const params = new URLSearchParams({
        page_ranges: els.ranges.value,
        page_set: els.pageSet.value,
        reverse: els.reverse.checked ? "1" : "",
        number_up: els.nup.value,
        layout: els.layout.value,
        border: els.border.value,
        orientation: els.orientation.value,
        scaling: els.scaling.value,
      });
      // 连续改设置时，只认最后一次请求的结果，避免旧的覆盖新的
      const seq = (item.layoutSeq = (item.layoutSeq || 0) + 1);
      try {
        const layout = await api(`/api/previews/${item.preview.id}/layout?${params}`);
        if (seq !== item.layoutSeq || !item.section) continue;
        fillSheets(item, layout);
      } catch (err) {
        if (err.auth || seq !== item.layoutSeq || !item.section) continue;
        // 生成不了“实际出纸”的预览时，退回显示原页面并标出不打印的页
        fillPages(item);
        item.summary.textContent = err.message;
      }
    }
  }

  // ------------------------------------------------------------------ 提交打印

  // 提交成功后，把“排版可能有出入”这类提醒单独放一行，别混在任务号里
  function setSubmitted(status, headline, warning) {
    status.className = `status ok${warning ? " with-warning" : ""}`;
    status.replaceChildren(document.createTextNode(headline));
    if (warning) {
      const line = document.createElement("span");
      line.className = "warning";
      line.textContent = warning;
      status.append(document.createElement("br"), line);
    }
  }

  function printForm(fields) {
    const form = new FormData();
    form.append("copies", els.copies.value);
    form.append("page_ranges", els.ranges.value);
    form.append("page_set", els.pageSet.value);
    if (els.reverse.checked) form.append("reverse", "1");
    form.append("number_up", els.nup.value);
    form.append("layout", els.layout.value);
    form.append("border", els.border.value);
    form.append("orientation", els.orientation.value);
    form.append("scaling", els.scaling.value);
    for (const [name, value] of Object.entries(fields)) form.append(name, value);
    return form;
  }

  // 预览没做成时走这里，按以前的办法直接上传打印。服务器已经明确说过不行的文件
  // （格式不支持、转换失败……）不再试：打印和预览是同一套处理，结果一样
  async function printDirectly(item) {
    if (item.error && item.error.server) throw item.error;
    const form = printForm({});
    form.append("file", item.file, item.file.name);
    return postForm("/api/print", form, item.status, "转换中…");
  }

  async function printAll() {
    if (busy || !queue.length) return;
    busy = true;
    updateButtons();
    let stoppedAt = -1;
    for (let i = 0; i < queue.length; i++) {
      const item = queue[i];
      try {
        if (item.pending) {
          setStatus(item.status, "等转换完成…");
          await item.pending;
        }
        if (item.error && item.error.auth) throw item.error;
        const result = item.preview
          ? await api("/api/print", { method: "POST", body: printForm({ preview_id: item.preview.id }) })
          : await printDirectly(item);
        const trimmed = result.blank_pages_removed ? `（已去掉末尾 ${result.blank_pages_removed} 页空白页）` : "";
        setSubmitted(item.status, `已提交 · 任务 #${result.job_id}${trimmed}`, result.layout_warning);
        removePreview(item);
      } catch (err) {
        // 密码不对：输完密码后从这个文件起继续
        if (err.auth) {
          stoppedAt = i;
          break;
        }
        setStatus(item.status, err.message, "bad");
      }
    }
    busy = false;
    wantsPrint = stoppedAt >= 0;
    queue = stoppedAt < 0 ? [] : queue.slice(stoppedAt);
    updateButtons();
    refresh();
  }

  // 输完密码后，把因为密码不对而没做成的预览重新做一遍；刚才要是点了打印，接着打
  function resume() {
    for (const item of queue) {
      if (!item.preview && item.error && item.error.auth) startPreview(item);
    }
    if (!wantsPrint) return;
    wantsPrint = false;
    printAll();
  }

  function updateButtons() {
    els.printBtn.disabled = busy || !queue.length || !printerReady;
    els.printBtn.textContent = busy ? "正在提交…" : `打印${queue.length > 1 ? ` ${queue.length} 个文件` : ""}`;
  }

  // -------------------------------------------------------------------- 放大看

  function openViewer(item, index) {
    viewerItem = item;
    showViewerPage(index);
    els.viewer.showModal();
  }

  function viewerCaption(item, index) {
    if (item.view.mode === "sheets") {
      const pages = item.view.groups[index] || [];
      const which = pages.length ? ` · 第 ${pages.join("、")} 页` : "";
      return `第 ${index + 1} 张${which} / 共 ${item.figures.length} 张`;
    }
    const skipped = item.figures[index].classList.contains("skipped");
    return `第 ${index + 1} 页 / 共 ${item.figures.length} 页${skipped ? "（这一页不会打印）" : ""}`;
  }

  function showViewerPage(index) {
    const item = viewerItem;
    const figure = item.figures[index];
    const thumbnail = figure.querySelector("img");
    viewerPage = index;
    // 先用缩略图顶着，更清楚的大图到了再换上
    if (thumbnail.src) els.viewerImg.src = thumbnail.src;
    else els.viewerImg.removeAttribute("src");
    els.viewerImg.alt = "";
    els.viewerCaption.textContent = viewerCaption(item, index);
    els.viewerPrev.disabled = index <= 0;
    els.viewerNext.disabled = index >= item.figures.length - 1;

    const request = item.view.mode === "sheets"
      ? sheetUrl(item.preview, item.view.token, index + 1, true)
      : pageUrl(item.preview, index + 1, true);
    item.largeRequest = request;
    fetchPageImage(request)
      .then((url) => {
        // 用户已经翻到别处或者关掉了，这张图就不用了
        if (item.largeRequest !== request) return;
        item.urls.add(url);
        els.viewerImg.src = url;
      })
      .catch((err) => {
        // 密码不对时要先关掉这个窗口，否则它挡在密码框前面
        if (err.auth) els.viewer.close();
      });
  }

  function stepViewer(offset) {
    if (!viewerItem) return;
    const index = viewerPage + offset;
    if (index >= 0 && index < viewerItem.figures.length) showViewerPage(index);
  }

  // -------------------------------------------------------------------- 状态

  function renderPrinter(printer) {
    els.printerName.textContent = printer.label;
    els.printerState.textContent = printer.state_label;
    els.printerState.className = `badge ${printer.badge}`;
    printerReady = printer.accepting && printer.state !== 5;

    const hints = printer.reasons.map((reason) => PRINTER_REASON_HINTS[reason] || reason);
    if (!printer.accepting) hints.unshift("打印队列暂不接受新任务");
    if (printer.message) hints.push(printer.message);
    els.note.hidden = hints.length === 0;
    els.note.textContent = hints.join("；");
    updateButtons();
  }

  function renderJobs(jobs) {
    const rows = jobs.map((job) => {
      const tr = document.createElement("tr");

      const state = document.createElement("td");
      const badge = document.createElement("span");
      badge.className = `badge ${job.badge}`;
      badge.textContent = job.state_label;
      state.append(badge);

      const title = document.createElement("td");
      title.className = "title";
      title.textContent = job.title;
      if ([4, 6, 8].includes(job.state)) {
        const detail = job.message || job.reasons.map((reason) => JOB_REASON_HINTS[reason] || "").filter(Boolean).join("；");
        if (detail) {
          const line = document.createElement("div");
          line.className = "detail";
          line.textContent = detail;
          title.append(line);
        }
      }

      const time = document.createElement("td");
      time.className = "meta";
      time.textContent = formatTime(job.created);

      const client = document.createElement("td");
      client.className = "meta";
      client.textContent = job.client || "";

      const action = document.createElement("td");
      action.className = "meta";
      if (ACTIVE_STATES.has(job.state)) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "btn btn-link";
        button.textContent = "取消";
        button.addEventListener("click", async () => {
          button.disabled = true;
          try {
            await api(`/api/jobs/${job.id}/cancel`, { method: "POST" });
          } catch (err) {
            button.textContent = err.message;
          }
          refresh();
        });
        action.append(button);
      }

      tr.append(state, title, time, client, action);
      return tr;
    });
    els.jobs.replaceChildren(...rows);
    els.jobsEmpty.hidden = jobs.length > 0;
  }

  async function refresh() {
    if (refreshing) return;
    refreshing = true;
    try {
      const status = await api("/api/status");
      renderPrinter(status.printer);
      renderJobs(status.jobs);
      schedule(status.jobs.some((job) => ACTIVE_STATES.has(job.state)) ? 2000 : 10000);
    } catch (err) {
      if (!err.auth) {
        els.printerName.textContent = "连不上打印服务，正在重试…";
        printerReady = false;
        updateButtons();
      }
      schedule(5000);
    } finally {
      refreshing = false;
    }
  }

  function schedule(delay) {
    clearTimeout(timer);
    if (!document.hidden) timer = setTimeout(refresh, delay);
  }

  // ------------------------------------------------------------------ 工具函数

  function pad(n) {
    return String(n).padStart(2, "0");
  }

  function formatTime(epoch) {
    if (!epoch) return "";
    const d = new Date(epoch * 1000);
    const hm = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
    return d.toDateString() === new Date().toDateString() ? `${hm}:${pad(d.getSeconds())}` : `${d.getMonth() + 1}-${d.getDate()} ${hm}`;
  }

  function formatSize(bytes) {
    if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
    return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
  }

  // -------------------------------------------------------------------- 事件绑定

  els.printBtn.addEventListener("click", printAll);
  updateOptionStates();
  els.fileInput.addEventListener("change", () => {
    addFiles(els.fileInput.files);
    els.fileInput.value = "";
  });

  for (const event of ["dragenter", "dragover"]) {
    els.dropzone.addEventListener(event, () => els.dropzone.classList.add("dragging"));
  }
  for (const event of ["dragleave", "drop"]) {
    els.dropzone.addEventListener(event, () => els.dropzone.classList.remove("dragging"));
  }
  els.dropzone.addEventListener("drop", (event) => addFiles(event.dataTransfer.files));
  // 防止把文件拖到页面其它位置时，浏览器直接打开这个文件
  for (const event of ["dragover", "drop"]) {
    document.addEventListener(event, (event) => event.preventDefault());
  }

  for (const event of ["input", "change"]) {
    els.ranges.addEventListener(event, refreshSelection);
    els.pageSet.addEventListener(event, refreshSelection);
    els.nup.addEventListener(event, refreshSelection);
    for (const el of [els.ranges, els.pageSet, els.reverse, els.nup, els.layout, els.border, els.orientation, els.scaling]) {
      el.addEventListener(event, () => scheduleLayout());
    }
    els.nup.addEventListener(event, updateOptionStates);
  }

  els.viewerPrev.addEventListener("click", () => stepViewer(-1));
  els.viewerNext.addEventListener("click", () => stepViewer(1));
  els.viewerClose.addEventListener("click", () => els.viewer.close());
  // 点图片以外的空白处关闭；左右方向键翻页，Esc 由浏览器处理
  els.viewer.addEventListener("click", (event) => {
    if (event.target === els.viewer) els.viewer.close();
  });
  els.viewer.addEventListener("keydown", (event) => {
    if (event.key === "ArrowLeft") stepViewer(-1);
    if (event.key === "ArrowRight") stepViewer(1);
  });
  els.viewer.addEventListener("close", () => {
    viewerItem = null;
  });

  els.authForm.addEventListener("submit", (event) => {
    event.preventDefault();
    localStorage.setItem(CODE_KEY, els.authCode.value.trim());
    els.overlay.hidden = true;
    refresh();
    resume();
  });

  document.addEventListener("visibilitychange", () => {
    if (document.hidden) clearTimeout(timer);
    else refresh();
  });

  if (AUTH_REQUIRED && !accessCode()) showAuth();
  refresh();
})();
