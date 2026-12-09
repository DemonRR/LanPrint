(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const AUTH_REQUIRED = document.body.dataset.authRequired === "1";
  const CODE_KEY = "lanprint.accessCode";
  // 服务端认的文件类型；选文件、拖文件时先在这里拦一道，不支持的文件不会传上去
  const ACCEPTED = new Set(
    (document.body.dataset.accept || "").split(",")
      .map((item) => item.trim().replace(/^\./, "").toLowerCase())
      .filter(Boolean));
  const MAX_FILE_MB = Number(document.body.dataset.maxFileMb || 0);
  const TYPE_HINT = "只支持 PDF、Word、Excel 和 PPT 文件";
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
    "usb-absent": "打印机未连接（USB 线被拔掉或没插好）",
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
  const A4 = [595, 842]; // 页面尺寸读不出来时按 A4 的比例先占位
  // 服务器上普通预览图的宽度（像素），和 printing.PREVIEW_WIDTH 一致；屏幕上要显示得更宽时改取大图
  const THUMB_WIDTH = 1000;
  const SHEET_GAP = 28; // 纸和画布边缘至少留出的空白
  const JOBS_KEY = "lanprint.jobsOpen"; // 打印任务列表上次是点开的还是收着的
  const SLOW_AFTER = 8; // 转换超过这么多秒时，提示可以先在电脑上转成 PDF
  const ICON = {
    file: '<svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/></svg>',
    files: '<svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M8 7V5a2 2 0 0 1 2-2h4l5 5v9a2 2 0 0 1-2 2h-1"/><path d="M13 3v4h5"/><path d="M5 9h4l5 5v7a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V10a1 1 0 0 1 1-1z"/></svg>',
    check: '<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6 9 17l-5-5"/></svg>',
    alert: '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M12 7.5v5.5M12 16.5h.01"/></svg>',
    info: '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M12 11v5.5M12 7.5h.01"/></svg>',
    x: '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><path d="M18 6 6 18M6 6l12 12"/></svg>',
  };
  // 文件名后缀 → 图标上的字和颜色
  const FILE_BADGES = {
    pdf: ["pdf", "PDF"], doc: ["doc", "W"], docx: ["doc", "W"], xls: ["xls", "X"], xlsx: ["xls", "X"],
    csv: ["xls", "X"], ods: ["xls", "X"], ppt: ["ppt", "P"], pptx: ["ppt", "P"], odp: ["ppt", "P"],
  };
  const DOC_GLYPH = '<svg viewBox="0 0 16 16" width="12" height="12" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"><path d="M4 1.5h5l3.5 3.5v9.5H4z"/><path d="M9 1.5V5h3.5"/></svg>';

  const els = {
    dropzone: $("dropzone"),
    fileInput: $("file-input"),
    replaceBtn: $("replace-btn"),
    copies: $("copies"),
    ranges: $("page-ranges"),
    rangesRow: $("ranges-row"),
    rangesError: $("ranges-error"),
    pageSet: $("page-set"),
    reverse: $("reverse"),
    layout: $("layout"),
    layoutRow: $("layout-row"),
    printBtn: $("print-btn"),
    cancelBtn: $("cancel-btn"),
    fileTabs: $("file-tabs"),
    zoomBtn: $("zoom-btn"),
    banners: $("banners"),
    stage: $("stage"),
    sheet: $("sheet"),
    sheetImg: $("sheet-img"),
    stageStatus: $("stage-status"),
    stageProgress: $("stage-progress"),
    stageDrop: $("stage-drop"),
    pager: $("pager"),
    sheetCaption: $("sheet-caption"),
    rotateNote: $("rotate-note"),
    pageInput: $("page-input"),
    pageTotal: $("page-total"),
    firstBtn: $("first-btn"),
    prevBtn: $("prev-btn"),
    nextBtn: $("next-btn"),
    lastBtn: $("last-btn"),
    actionIcon: $("action-icon"),
    actionTitle: $("action-title"),
    actionStatus: $("action-status"),
    actionSummary: $("action-summary"),
    viewer: $("viewer"),
    viewerImg: $("viewer-img"),
    viewerCaption: $("viewer-caption"),
    viewerPrev: $("viewer-prev"),
    viewerNext: $("viewer-next"),
    viewerClose: $("viewer-close"),
    printerName: $("printer-name"),
    printerState: $("printer-state"),
    note: $("printer-note"),
    noteText: $("printer-note-text"),
    jobs: $("jobs"),
    jobsEmpty: $("jobs-empty"),
    jobsPanel: $("jobs-panel"),
    jobsHint: $("jobs-hint"),
    overlay: $("auth-overlay"),
    authForm: $("auth-form"),
    authCode: $("auth-code"),
    authError: $("auth-error"),
  };

  // 选中的文件。每一项是 { file, preview, pending, error, view, index, cache, urls, jobId, tab }：
  // preview 是服务器返回的预览信息，pending 是还没完成的上传，view 是现在显示的这一叠纸
  // （实际出纸的每一张，或退回显示的原文档页面），index 是正在看的第几张，cache 是取回来的图片
  let files = [];
  let active = 0; // 预览里正在显示第几个文件
  let busy = false;
  let waiting = false; // 点了打印、还在等文件转换完：任务没提交，可以取消
  let cancelWait = null;
  let cancelled = false;
  let printerReady = false;
  let refreshing = false;
  let timer = null;
  let layoutTimer = null;
  let wantsPrint = false; // 因为密码不对而中断的打印，输完密码接着打
  let viewerItem = null;
  let sheetRatio = A4[0] / A4[1];
  let dragDepth = 0;
  let touchX = 0;
  let touchY = 0;
  let swiped = false;
  let rejectedNotice = ""; // 选了不支持的文件时，预览上方要显示的提示
  let lastJobs = []; // 最近一次拿到的打印任务；任务列表平时收着，点开时直接用
  const myJobs = new Set(); // 这次在页面上提交的任务号，任务表里高亮

  // ------------------------------------------------------------------ 访问密码

  // 后台可能随时开启或修改密码，所以不管页面加载时要不要密码，都把存过的密码带上
  function accessCode() {
    return localStorage.getItem(CODE_KEY) || "";
  }

  function showAuth(message) {
    if (els.viewer.open) els.viewer.close(); // 放大窗口是模态的，会挡在密码框前面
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
    err.status = status;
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

  function postForm(url, form, report, waiting) {
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", url);
      if (accessCode()) xhr.setRequestHeader("X-LanPrint-Code", accessCode());
      xhr.upload.onprogress = (event) => {
        if (event.lengthComputable) report(`上传 ${Math.round((event.loaded / event.total) * 100)}%`);
      };
      xhr.upload.onload = () => report(waiting);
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

  // ------------------------------------------------------------------ 打印设置

  // 分段控件是一组同名的单选框，选中的那个就是现在的值
  const checked = (name) => document.querySelector(`input[name="${name}"]:checked`);

  function settings() {
    return {
      page_ranges: checked("range-mode").value === "custom" ? els.ranges.value : "",
      page_set: els.pageSet.value,
      reverse: els.reverse.checked ? "1" : "",
      number_up: checked("number-up").value,
      layout: els.layout.value,
      border: checked("border").value,
      orientation: checked("orientation").value,
      scaling: checked("scaling").value,
    };
  }

  // 每张 1、2 页时“页面顺序”没有区别，收起来；纸张方向在拼版时仍然有用
  function updateOptionStates() {
    const nUp = Number(checked("number-up").value);
    els.layoutRow.hidden = nUp < 4;
    if (nUp < 4) els.layout.value = "lrtb";
  }

  function refreshRangesField() {
    els.rangesRow.hidden = checked("range-mode").value !== "custom";
  }

  function onSettingsChange() {
    updateOptionStates();
    refreshRangesField();
    renderBanners(activeItem()); // 页码写得对不对，输入的时候就指出来
    clearTimeout(layoutTimer);
    layoutTimer = setTimeout(refreshLayout, 250);
  }

  // 返回页码范围的数组；格式不对时返回 null，提交时由服务器报错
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

  // 和服务器上选页的规则（PrintSpec.selected_pages）一致：先按页码范围选，再按奇偶筛
  function selectPages(ranges, total, pageSet) {
    const pages = new Set();
    if (!ranges.length) {
      for (let page = 1; page <= total; page++) pages.add(page);
    } else {
      for (const [low, high] of ranges) {
        for (let page = low; page <= Math.min(high, total); page++) pages.add(page);
      }
    }
    if (pageSet !== "all") {
      const wanted = pageSet === "odd" ? 1 : 0;
      for (const page of [...pages]) {
        if (page % 2 !== wanted) pages.delete(page);
      }
    }
    return pages;
  }

  // ---------------------------------------------------------------- 选中的文件

  function makeItem(file) {
    return {
      file, preview: null, pending: null, progress: "", elapsed: 0, error: null,
      view: null, layoutError: null, layoutSeq: 0, layoutRequest: null, layoutPending: false,
      index: 0, imgSeq: 0, cache: new Map(), urls: new Set(),
      jobId: 0, job: null, jobSeen: false, cancelError: null, printError: null, tab: null,
    };
  }

  const activeItem = () => files[active] || null;

  function fileIcon(name, large) {
    const [kind, text] = FILE_BADGES[name.split(".").pop().toLowerCase()] || [];
    return `<span class="ftype${large ? " lg" : ""}${kind ? ` ${kind}` : ""}" aria-hidden="true">${text || DOC_GLYPH}</span>`;
  }

  // 文件类型和大小在本地先检查，不合格的直接说，不传给服务器
  function fileProblem(file) {
    const dot = file.name.lastIndexOf(".");
    const ext = dot >= 0 ? file.name.slice(dot + 1).toLowerCase() : "";
    if (!ACCEPTED.has(ext)) return `${file.name}：不支持这种文件`;
    if (MAX_FILE_MB && file.size > MAX_FILE_MB * 1024 * 1024) return `${file.name}：超过 ${MAX_FILE_MB} MB`;
    return "";
  }

  function noticeRejected(problems) {
    rejectedNotice = problems.length ? `${problems.join("；")}。${TYPE_HINT}` : "";
    renderBanners(activeItem());
  }

  // 选好文件就先上传并转换。预览和打印用的是服务器上同一份结果：点打印时只是把它交给打印机，
  // 不用再上传、再转换一遍，所以预览里看到的就是打出来的样子
  function addFiles(fileList) {
    const chosen = Array.from(fileList);
    if (!chosen.length || busy) return;
    const problems = [];
    const accepted = chosen.filter((file) => {
      const problem = fileProblem(file);
      if (problem) problems.push(problem);
      return !problem;
    });
    noticeRejected(problems);
    if (!accepted.length) return; // 全都不合格：现在选中的文件保持不动
    files.forEach(discard);
    files = accepted.map(makeItem);
    active = 0;
    renderTabs();
    draw();
    for (const item of files) startPreview(item);
    updateActionbar();
  }

  function startPreview(item) {
    const form = new FormData();
    form.append("file", item.file, item.file.name);
    const converting = "预览生成中…";
    let startedAt = 0;
    let ticker = null;
    const report = (text) => {
      clearInterval(ticker);
      if (text === converting) {
        // 转换期间每秒更新一次，几十页的文档不会看起来像卡住了
        startedAt = Date.now();
        ticker = setInterval(() => {
          if (!item.pending) return clearInterval(ticker);
          item.elapsed = Math.round((Date.now() - startedAt) / 1000);
          item.progress = `预览生成中，已用 ${item.elapsed} 秒…`;
          refreshItem(item);
        }, 1000);
      }
      item.progress = text;
      refreshItem(item);
    };
    item.error = null;
    item.printError = null;
    item.preview = null;
    item.elapsed = 0;
    report("正在上传…");
    item.pending = postForm("/api/previews", form, report, converting)
      .then((preview) => {
        item.preview = preview;
        if (preview.pages) requestLayout(item);
      })
      .catch((err) => {
        item.error = err;
      })
      .finally(() => {
        clearInterval(ticker);
        item.pending = null;
        item.progress = "";
        item.elapsed = 0;
        refreshItem(item);
      });
  }

  // 换了文件、打印完成时都让服务器把预览用的文件删掉
  function discard(item) {
    if (item.preview && !item.jobId) api(`/api/previews/${item.preview.id}`, { method: "DELETE" }).catch(() => {});
    forgetImages(item, "\u0000");
  }

  function removeFile(index) {
    if (busy) return;
    const [item] = files.splice(index, 1);
    discard(item);
    active = Math.max(0, Math.min(active, files.length - 1));
    renderTabs();
    draw();
    updateActionbar();
  }

  function refreshItem(item) {
    updateTab(item);
    updateActionbar();
    if (item === activeItem()) draw();
  }

  function renderTabs() {
    const tabs = files.map((item, index) => {
      const tab = document.createElement("div");
      tab.className = "file-tab";
      tab.setAttribute("role", "tab");
      const main = document.createElement("button");
      main.type = "button";
      main.className = "tab-main";
      main.title = item.file.name;
      main.innerHTML = fileIcon(item.file.name);
      const name = document.createElement("span");
      name.className = "tab-name";
      name.textContent = item.file.name;
      const state = document.createElement("span");
      state.className = "tab-state";
      main.append(name, state);
      main.addEventListener("click", () => setActive(index));
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "tab-remove";
      remove.title = "从列表里移除";
      remove.innerHTML = ICON.x;
      remove.addEventListener("click", () => removeFile(index));
      tab.append(main, remove);
      item.tab = tab;
      return tab;
    });
    els.fileTabs.replaceChildren(...tabs);
    files.forEach(updateTab);
    setActive(active);
    updateTabsOverflow();
  }

  function updateTabsOverflow() {
    const box = els.fileTabs;
    const start = box.scrollLeft <= 1;
    const end = box.scrollLeft + box.clientWidth >= box.scrollWidth - 1;
    box.classList.toggle("overflow", !(start && end));
    box.classList.toggle("at-start", start);
    box.classList.toggle("at-end", end);
  }

  // 标签上的小状态：转换中转圈，有问题标红，提交了打勾，平时显示页数
  function updateTab(item) {
    if (!item.tab) return;
    let key = "";
    let kind = "";
    let content = item.preview && item.preview.pages ? `${item.preview.pages} 页` : "";
    if (item.jobId) {
      key = "job";
      kind = "ok";
      content = ICON.check;
    } else if (item.printError || item.error || item.layoutError) {
      key = "bad";
      kind = item.error && item.error.auth ? "" : "bad";
      content = ICON.alert;
    } else if (item.pending) {
      key = "busy";
      content = '<span class="spinner"></span>';
    }
    const state = item.tab.querySelector(".tab-state");
    if (state.dataset.key !== key) {
      state.dataset.key = key;
      state.innerHTML = content;
    }
    state.className = `tab-state ${kind}`;
    item.tab.querySelector(".tab-remove").disabled = busy;
  }

  function setActive(index) {
    active = index;
    files.forEach((item, position) => {
      item.tab.classList.toggle("active", position === index);
      item.tab.setAttribute("aria-selected", position === index);
    });
    // 标签太多时把它滚到看得见的地方
    const box = els.fileTabs;
    const tab = files[index] && files[index].tab;
    if (tab) {
      if (tab.offsetLeft < box.scrollLeft) box.scrollLeft = tab.offsetLeft;
      else if (tab.offsetLeft + tab.offsetWidth > box.scrollLeft + box.clientWidth) {
        box.scrollLeft = tab.offsetLeft + tab.offsetWidth - box.clientWidth;
      }
    }
    draw();
    updateActionbar();
  }

  // ---------------------------------------------------------------------- 预览

  function stageMode(mode) {
    els.dropzone.hidden = mode !== "empty";
    els.sheet.hidden = mode !== "sheet";
    els.stageStatus.hidden = mode !== "status";
    els.pager.hidden = mode !== "sheet";
  }

  // 画布中间的说明：图标、标题、一行说明，可以再带一行小字和一个按钮
  function showStatus(kind, { title, text = "", note = "", action = null }) {
    stageMode("status");
    // 说明文字单独更新（进度一直在变），其余部分没变就不重画，免得转圈的一直重新开始
    const signature = `${kind}|${title}|${note}|${action ? action.label : ""}`;
    if (els.stageStatus.dataset.signature === signature) {
      els.stageStatus.querySelector(".status-text").textContent = text;
      return;
    }
    els.stageStatus.dataset.signature = signature;
    const icons = { ok: ICON.check, bad: ICON.alert, info: ICON.info };
    const icon = document.createElement("span");
    icon.className = `status-icon ${kind}`;
    icon.innerHTML = kind === "loading" ? '<span class="spinner lg"></span>' : icons[kind] || ICON.file;
    const heading = document.createElement("p");
    heading.className = "status-title";
    heading.textContent = title;
    const detail = document.createElement("p");
    detail.className = "status-text";
    detail.textContent = text;
    const parts = [icon, heading, detail];
    if (note) {
      const tip = document.createElement("p");
      tip.className = "status-note";
      tip.textContent = note;
      parts.push(tip);
    }
    // 画布里有打印按钮时（转换期间），说明文字不再是灰色小字，要让人看见“不用等预览”
    els.stageStatus.classList.toggle("can-print", Boolean(action && action.primary));
    if (action) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = `btn ${action.primary ? "btn-primary" : "btn-secondary"}`;
      button.textContent = action.label;
      button.addEventListener("click", action.run);
      parts.push(button);
    }
    els.stageStatus.replaceChildren(...parts);
  }

  function renderBanners(item) {
    const custom = checked("range-mode").value === "custom";
    const syntaxError = custom && !parseRanges(els.ranges.value);
    // 页码的问题直接写在输入框下面；没开“自定义”时的问题（少见）才显示在预览上方
    const rangeError = custom && item && item.layoutError ? item.layoutError.message : "";
    const fieldError = syntaxError ? "格式不正确，示例：1-3,5" : rangeError;
    els.ranges.classList.toggle("invalid", Boolean(fieldError));
    els.rangesError.hidden = !fieldError;
    els.rangesError.textContent = fieldError;
    const notes = [];
    if (rejectedNotice) notes.push(["error", ICON.alert, rejectedNotice]);
    if (item) {
      if (item.layoutError && !custom) notes.push(["error", ICON.alert, item.layoutError.message]);
      if (item.view && item.view.notice) notes.push(["", ICON.info, item.view.notice]);
      if (item.preview && item.preview.layout_warning) notes.push(["warning", ICON.alert, item.preview.layout_warning]);
      if (item.preview && item.preview.blank_pages_removed) {
        notes.push(["", ICON.info, `已去掉末尾 ${item.preview.blank_pages_removed} 页空白页`]);
      }
    }
    const signature = JSON.stringify(notes);
    if (els.banners.dataset.signature === signature) return;
    els.banners.dataset.signature = signature;
    els.banners.replaceChildren(...notes.map(([kind, icon, text]) => {
      const note = document.createElement("p");
      note.className = `banner ${kind}`;
      note.innerHTML = icon;
      note.append(text);
      return note;
    }));
  }

  function draw() {
    const item = activeItem();
    renderBanners(item);
    els.zoomBtn.hidden = !item || !item.view || item.jobId || item.printError;
    els.replaceBtn.hidden = !item;
    els.stageProgress.hidden = !(item && item.layoutPending && item.view);
    if (!item) return stageMode("empty");
    if (item.jobId) return drawSubmitted(item);
    if (item.printError) {
      return showStatus("bad", { title: "没有提交成功", text: item.printError.message, action: { label: "重试", run: () => retryPrint(item) } });
    }
    if (!item.preview) {
      if (item.error) {
        return showStatus("bad", { title: item.error.auth ? "需要访问密码" : "这个文件没法打印", text: item.error.message });
      }
      // 标题固定，进度写在下面一行：转圈不会被每秒重建，看起来不抖。
      // 打印只用转换好的文件，不等预览图，所以转换期间就能点打印。有人会以为要等预览出来，
      // 所以这里写明“不用等预览”，画布里直接放一个打印按钮
      const progress = item.elapsed ? `已用 ${item.elapsed} 秒…` : item.progress;
      if (waiting) return showStatus("loading", { title: "转换完就自动打印", text: progress });
      const printable = !busy && printerReady;
      const count = files.filter(canPrint).length;
      return showStatus("loading", {
        title: "正在生成预览…",
        text: printable ? `${progress}，不用等预览出来就能打印` : progress,
        note: item.elapsed >= SLOW_AFTER ? "页数多、图片多的文档转得慢。在电脑上另存为 PDF 再上传，就没有这一步的等待" : "",
        action: printable ? { label: count > 1 ? `打印 ${count} 个文件` : "直接打印", primary: true, run: printAll } : null,
      });
    }
    if (!item.preview.pages) {
      return showStatus("info", { title: "这个文件没有预览", text: "这个 PDF 的页数读不出来，确认无误后可以直接打印" });
    }
    if (!item.view) {
      if (item.layoutError) return showStatus("bad", { title: item.layoutError.message, text: "请检查页码范围和奇偶页面的设置" });
      return drawPlaceholder();
    }
    drawSheet(item, 0);
  }

  function drawPlaceholder() {
    fitSheet(A4[0] / A4[1]);
    stageMode("sheet");
    els.sheet.classList.add("loading");
    els.sheet.classList.remove("skipped");
    els.sheetImg.className = "";
    els.sheetCaption.textContent = "正在生成预览…";
    els.pageInput.value = "1";
    els.pageTotal.textContent = "/ 1";
    setPagerEnabled(false);
    els.rotateNote.hidden = true;
  }

  // 画布上一次只放一张纸，翻页时换图
  function drawSheet(item, direction) {
    const view = item.view;
    const [width, height] = view.page_sizes[item.index] || A4;
    fitSheet(width / height);
    stageMode("sheet");
    els.sheet.classList.toggle("skipped", Boolean(view.skipped && !view.skipped.has(item.index + 1)));
    updatePager(item);

    const seq = (item.imgSeq += 1);
    const large = needsLarge();
    const key = imageKey(item, item.index + 1, large);
    els.sheet.classList.remove("loading");
    // 这一张已经摆在画布上了（比如只是份数变了）就不用再取
    if (els.sheetImg.dataset.key === key) return;
    els.sheet.classList.add("loading");
    els.sheetImg.className = "";
    delete els.sheetImg.dataset.key;
    loadImage(item, item.index + 1, large)
      .then((url) => {
        if (seq !== item.imgSeq) return; // 已经翻到别的页
        els.sheetImg.src = url;
        els.sheetImg.alt = els.sheetCaption.textContent;
        els.sheetImg.dataset.key = key;
        els.sheetImg.className = direction > 0 ? "ready from-right" : direction < 0 ? "ready from-left" : "ready";
        els.sheet.classList.remove("loading");
      })
      .catch((err) => {
        if (seq !== item.imgSeq || err.auth) return;
        showStatus("bad", { title: "这一张显示不出来", text: err.message, action: { label: "重试", run: draw } });
      });
    // 旁边的一张先取回来，翻页时就不用等
    for (const number of [item.index, item.index + 2]) {
      if (number >= 1 && number <= view.sheets) loadImage(item, number, large).catch(() => {});
    }
  }

  const imageKey = (item, number, large) => `${item.view.token || ""}/${number}${large ? "/l" : ""}`;

  // 纸按画布的大小摆好，长宽比和出纸的一致
  function fitSheet(ratio) {
    sheetRatio = ratio;
    const width = els.stage.clientWidth - SHEET_GAP * 2;
    const height = els.stage.clientHeight - SHEET_GAP * 2;
    const sheetWidth = Math.max(120, Math.min(width, height * ratio));
    els.sheet.style.width = `${Math.round(sheetWidth)}px`;
    els.sheet.style.height = `${Math.round(sheetWidth / ratio)}px`;
  }

  // 屏幕上显示的宽度超过了普通预览图的宽度（高分屏上常见）时取大图
  const needsLarge = () => els.sheet.clientWidth * (window.devicePixelRatio || 1) > THUMB_WIDTH;

  function updatePager(item) {
    const view = item.view;
    const last = view.sheets - 1;
    els.pageInput.value = item.index + 1;
    els.pageTotal.textContent = `/ ${view.sheets}`;
    els.firstBtn.disabled = els.prevBtn.disabled = item.index <= 0;
    els.nextBtn.disabled = els.lastBtn.disabled = item.index >= last;
    els.sheetCaption.textContent = sheetCaption(item);
    els.rotateNote.hidden = !view.rotated[item.index];
  }

  function setPagerEnabled(enabled) {
    for (const control of [els.firstBtn, els.prevBtn, els.nextBtn, els.lastBtn, els.pageInput]) control.disabled = !enabled;
  }

  function sheetCaption(item) {
    const view = item.view;
    const number = item.index + 1;
    if (view.mode !== "sheets") {
      const skipped = view.skipped && !view.skipped.has(number);
      return `第 ${number} 页，共 ${view.sheets} 页${skipped ? "（不打印）" : ""}`;
    }
    const pages = view.groups[item.index] || [];
    return `第 ${number} 张，共 ${view.sheets} 张 · 第 ${pages.join("、")} 页`;
  }

  function goTo(index) {
    const item = activeItem();
    if (!item || !item.view || item.view.mode === "none") return;
    if (!Number.isFinite(index)) return updatePager(item);
    const target = Math.max(0, Math.min(index, item.view.sheets - 1));
    if (target === item.index) return updatePager(item);
    const direction = target > item.index ? 1 : -1;
    item.index = target;
    drawSheet(item, direction);
  }

  const step = (delta) => {
    const item = activeItem();
    if (item) goTo(item.index + delta);
  };

  // 取回来的图片按“版式编号/第几张”记在文件上，翻回来看过的一张时马上能显示
  function loadImage(item, number, large) {
    const key = imageKey(item, number, large);
    let entry = item.cache.get(key);
    if (!entry) {
      const query = large ? "?size=large" : "";
      const url = item.view.mode === "sheets"
        ? `/api/previews/${item.preview.id}/sheets/${item.view.token}/${number}${query}`
        : `/api/previews/${item.preview.id}/pages/${number}${query}`;
      entry = fetchPageImage(url).then((blobUrl) => {
        item.urls.add(blobUrl);
        return blobUrl;
      });
      item.cache.set(key, entry);
      entry.catch(() => { // 没取到的下次再试
        if (item.cache.get(key) === entry) item.cache.delete(key);
      });
    }
    return entry;
  }

  // 版式换了，旧版式的图片就没用了；keep 为空串时全部丢掉
  function forgetImages(item, token) {
    for (const [key, entry] of item.cache) {
      if (key.startsWith(`${token}/`)) continue;
      item.cache.delete(key);
      entry.then((url) => {
        item.urls.delete(url);
        URL.revokeObjectURL(url);
      }, () => {});
    }
    if (viewerItem === item && els.viewer.open) els.viewer.close();
  }

  function pagesView(item, notice) {
    // 生成不了“实际出纸”的预览时用：显示原文档的每一页，并标出不会打印的页
    const values = settings();
    const pages = item.preview.pages;
    const selected = selectPages(parseRanges(values.page_ranges) || [], pages, values.page_set);
    return {
      mode: "pages", token: "", notice, sheets: pages, groups: Array.from({ length: pages }, (_, i) => [i + 1]),
      page_sizes: item.preview.page_sizes || Array.from({ length: pages }, () => A4),
      printed_pages: selected.size, total_pages: pages,
      rotated: Array.from({ length: pages }, () => false), skipped: selected,
    };
  }

  // 换成新的预览时，还停在用户正在看的那一页所在的纸上
  function setView(item, view) {
    const old = item.view;
    const keep = old && old.groups[old.index] && old.groups[old.index][0];
    forgetImages(item, view.token || "");
    item.view = view;
    const index = keep ? view.groups.findIndex((pages) => pages.includes(keep)) : -1;
    item.index = index >= 0 ? index : Math.max(0, Math.min(item.index, view.sheets - 1));
  }

  // -------------------------------------------------- 按设置生成“实际出纸”的预览

  // 现在的设置拼成查询串；页码格式不对时返回 null
  function layoutParams() {
    const values = settings();
    if (!parseRanges(values.page_ranges)) return null;
    return new URLSearchParams(values).toString();
  }

  function refreshLayout() {
    for (const item of files) {
      if (item.preview && item.preview.pages && !item.jobId) requestLayout(item);
    }
  }

  // 每次设置变化都请服务器按新设置重新排版，拿到每一张纸的样子
  async function requestLayout(item) {
    const params = layoutParams();
    const seq = (item.layoutSeq += 1);
    item.layoutPending = true;
    item.layoutError = null;
    if (item.view) item.view.notice = "";
    refreshItem(item);
    item.layoutRequest = (async () => {
      if (!params) {
        item.layoutError = new Error("页码格式不正确，示例：1-3,5"); // 不用等服务器说
        return;
      }
      try {
        const layout = await api(`/api/previews/${item.preview.id}/layout?${params}`);
        if (seq !== item.layoutSeq) return; // 连续改设置时只认最后一次的结果
        setView(item, Object.assign({ mode: "sheets" }, layout));
      } catch (err) {
        if (seq !== item.layoutSeq || err.auth) return;
        if (err.status === 400) {
          // 服务器认定现在的设置不对（比如页码里没有可打印的页）：上一次的预览先留着，提交时由它报错
          item.layoutError = err;
        } else {
          setView(item, pagesView(item, err.message));
        }
      }
    })();
    await item.layoutRequest;
    if (seq === item.layoutSeq) {
      item.layoutPending = false;
      refreshItem(item);
    }
  }

  // ------------------------------------------------------------------ 提交打印

  // 能提交的：还在上传的也算，提交时会等它；提交过的、服务器说过不行的、按现在的设置没得打的都不算
  const canPrint = (item) => Boolean(item) && !item.jobId && !item.error && !item.printError && !item.layoutError;

  function printForm(fields) {
    const form = new FormData();
    form.append("copies", els.copies.value);
    for (const [name, value] of Object.entries(settings())) {
      if (value !== "") form.append(name, value);
    }
    for (const [name, value] of Object.entries(fields)) form.append(name, value);
    return form;
  }

  // 预览没做成时走这里，按以前的办法直接上传打印。服务器已经明确说过不行的文件
  // （格式不支持、转换失败……）到不了这里：打印和预览是同一套处理，结果一样
  async function printDirectly(item) {
    const form = printForm({});
    form.append("file", item.file, item.file.name);
    return postForm("/api/print", form, () => {}, "转换中…");
  }

  // 点了打印之后等文件转换完。这期间任务还没提交，点了“取消打印”就不再提交，转换照常做完留给预览
  function waitFor(item) {
    waiting = true;
    files.forEach(refreshItem);
    const cancel = new Promise((resolve) => { cancelWait = resolve; });
    return Promise.race([item.pending, cancel]).then(() => {
      cancelWait = null;
      waiting = false;
    });
  }

  function cancelPrint() {
    if (!waiting) return;
    cancelled = true;
    cancelWait();
  }

  async function printAll() {
    if (busy) return;
    const targets = files.filter(canPrint);
    if (!targets.length) return;
    busy = true;
    cancelled = false;
    files.forEach(refreshItem);
    let interrupted = false;
    for (const item of targets) {
      try {
        if (item.pending) await waitFor(item); // 等文件传完、按现在的设置算完页，再提交
        if (cancelled) break;
        if (item.layoutRequest) await item.layoutRequest;
        if (item.error) throw item.error;
        if (item.layoutError) throw item.layoutError;
        const result = item.preview
          ? await api("/api/print", { method: "POST", body: printForm({ preview_id: item.preview.id }) })
          : await printDirectly(item);
        item.jobId = result.job_id;
        myJobs.add(result.job_id);
        forgetImages(item, "\u0000"); // 服务器那边已经把文件删了
      } catch (err) {
        // 密码不对：输完密码后从这个文件起继续
        if (err.auth) {
          interrupted = true;
          break;
        }
        item.printError = err;
      }
    }
    busy = false;
    cancelled = false;
    wantsPrint = interrupted;
    files.forEach(refreshItem);
    refresh();
  }

  // 提交失败后再试一次；服务器上已经没有这份文件了（比如放得太久）就重新上传
  function retryPrint(item) {
    const gone = Boolean(item.preview) && item.printError && item.printError.status === 404;
    item.printError = null;
    if (gone) startPreview(item);
    else printAll();
  }

  // 输完密码后，把因为密码不对而没做成的预览重新做一遍；刚才要是点了打印，接着打
  function resume() {
    for (const item of files) {
      if (!item.preview && item.error && item.error.auth) startPreview(item);
      else if (item.preview && item.preview.pages && !item.view && !item.jobId) requestLayout(item);
    }
    draw();
    if (!wantsPrint) return;
    wantsPrint = false;
    printAll();
  }

  // 提交之后画布上显示任务的进度。任务列表平时收着，所以还没打完的任务在这里就能取消
  function drawSubmitted(item) {
    const job = item.job;
    const ended = { 6: "任务已停止", 7: "任务已取消", 8: "打印出错" };
    return showStatus(job && job.badge === "bad" ? "bad" : "ok", {
      title: (job && ended[job.state]) || "已提交打印",
      text: jobLine(item),
      note: item.cancelError || (job && [4, 6, 8].includes(job.state) ? jobDetail(job) : ""),
      action: job && ACTIVE_STATES.has(job.state) ? { label: "取消打印", run: () => cancelSubmitted(item) } : null,
    });
  }

  // 取消还没打完的任务；没取消成功时把原因写在画布上
  async function cancelSubmitted(item) {
    try {
      await api(`/api/jobs/${item.jobId}/cancel`, { method: "POST" });
      // 有的队列不保留被取消的任务，刷新时它可能已经不在列表里，所以先记下结果
      item.job = { ...(item.job || {}), state: 7, badge: "bad", state_label: "已取消" };
    } catch (err) {
      if (!err.auth) item.cancelError = `没有取消成功：${err.message}`;
    }
    files.forEach(refreshItem);
    refresh();
  }

  // 任务被暂停、停止或出错的原因：打印机给的提示，或者状态原因翻成中文
  function jobDetail(job) {
    return job.message || job.reasons.map((reason) => JOB_REASON_HINTS[reason] || "").filter(Boolean).join("；");
  }

  // ------------------------------------------------------------------ 操作栏

  function jobLine(item) {
    return `任务 #${item.jobId}${item.job ? ` · ${item.job.state_label}` : ""}`;
  }

  // 这个文件现在怎么样了：{ status: 一句话, kind: 颜色 }
  function describe(item) {
    if (item.jobId) {
      const badge = item.job ? item.job.badge : "";
      return { status: `已提交 · ${jobLine(item)}`, kind: ["ok", "run", "bad"].includes(badge) ? badge : "" };
    }
    if (item.printError) return { status: item.printError.message, kind: "bad" };
    if (item.error) return { status: item.error.auth ? "等输入密码后继续" : item.error.message, kind: item.error.auth ? "" : "bad" };
    if (item.pending) {
      const hint = !waiting && !busy && printerReady ? "，可以直接打印" : "";
      return { status: waiting ? `转换完就自动打印 · ${item.progress}` : `${item.progress}${hint}`, kind: "" };
    }
    if (item.layoutError) return { status: item.layoutError.message, kind: "bad" };
    if (item.view && item.view.mode !== "none") {
      const view = item.view;
      const pages = view.printed_pages === view.total_pages
        ? `共 ${view.total_pages} 页`
        : `共 ${view.total_pages} 页，打印 ${view.printed_pages} 页`;
      const nUp = Number(settings().number_up);
      const sheets = view.mode === "sheets" && nUp > 1 ? `，拼成 ${view.sheets} 张` : "";
      return { status: `${pages}${sheets} · ${formatSize(item.file.size)}`, kind: "" };
    }
    if (item.preview) return { status: item.preview.pages ? "正在生成预览…" : "没有预览，可以直接打印", kind: "" };
    return { status: "", kind: "" };
  }

  function describeGroup() {
    const count = (predicate) => files.filter(predicate).length;
    const ready = count(canPrint);
    const working = count((item) => item.pending
      || (!item.view && !item.layoutError && item.preview && item.preview.pages && !item.jobId));
    const problems = count((item) => item.error || item.printError || item.layoutError);
    const done = count((item) => item.jobId);
    const parts = [];
    if (waiting) parts.push("转换完就自动打印");
    if (ready) parts.push(`${ready} 个可以打印`);
    if (working) parts.push(`${working} 个在生成预览${!busy && printerReady ? "，可以直接打印" : ""}`);
    if (problems) parts.push(`${problems} 个有问题，不会提交`);
    if (done) parts.push(`${done} 个已提交`);
    const kind = problems ? "bad" : done && done === files.length ? "ok" : "";
    return { status: parts.join("，"), kind };
  }

  // 一共出几张纸。有文件的张数还不知道（没预览、还在算）时就不显示，免得误导
  function sheetsSummary() {
    const printable = files.filter(canPrint);
    if (!printable.length) return "";
    const copies = Number(els.copies.value) || 1;
    const known = printable.every((item) => item.view && item.view.mode !== "none" && !item.pending && !item.layoutPending);
    if (!known) return "";
    const total = printable.reduce((sum, item) => sum + item.view.sheets, 0);
    return total ? `共 ${total} 张${copies > 1 ? ` × ${copies} 份` : ""}` : "";
  }

  function updateActionbar() {
    const item = activeItem();
    const printable = files.filter(canPrint);
    let title = "还没有选择文件";
    let muted = true;
    let icon = ICON.file;
    let description = { status: "把文件拖到预览区，或点击那里选择文件", kind: "" };
    if (item) {
      muted = false;
      if (files.length === 1) {
        icon = fileIcon(item.file.name, true);
        title = item.file.name;
        description = describe(item);
      } else {
        icon = ICON.files;
        title = `${files.length} 个文件`;
        description = describeGroup();
      }
    }
    els.actionIcon.innerHTML = icon;
    els.actionTitle.textContent = title;
    els.actionTitle.classList.toggle("muted", muted);
    els.actionStatus.textContent = description.status;
    els.actionStatus.className = `action-status ${description.kind}`;
    els.actionSummary.textContent = sheetsSummary();
    els.printBtn.disabled = busy || !printable.length || !printerReady;
    els.printBtn.textContent = waiting ? "等待转换…" : busy ? "正在提交…" : printable.length > 1 ? `打印 ${printable.length} 个文件` : "打印";
    els.cancelBtn.hidden = !waiting;
  }

  // -------------------------------------------------------------------- 放大看

  function openViewer() {
    const item = activeItem();
    if (!item || !item.view || item.jobId || item.printError) return;
    viewerItem = item;
    showViewerPage();
    els.viewer.showModal();
  }

  function showViewerPage() {
    const item = viewerItem;
    const index = item.index;
    els.viewerPrev.disabled = index <= 0;
    els.viewerNext.disabled = index >= item.view.sheets - 1;
    els.viewerCaption.textContent = sheetCaption(item);
    // 先用画布上的那张顶着，清楚的大图到了再换上
    if (els.sheetImg.classList.contains("ready")) els.viewerImg.src = els.sheetImg.src;
    else els.viewerImg.removeAttribute("src");
    const request = (item.viewerRequest = `${item.view.token || ""}/${index + 1}`);
    loadImage(item, index + 1, true)
      .then((url) => {
        if (item.viewerRequest !== request) return; // 已经翻到别的那一张
        els.viewerImg.src = url;
      })
      .catch((err) => {
        // 密码不对时要先关掉这个窗口，否则它挡在密码框前面
        if (err.auth) els.viewer.close();
      });
  }

  // -------------------------------------------------------------------- 状态

  function renderPrinter(printer) {
    els.printerName.textContent = printer.label;
    // 队列是配置，拔了 USB 线 CUPS 照样显示“空闲”；以 USB 总线的实情为准
    const usbOk = printer.usb_present !== false;
    els.printerState.textContent = usbOk ? printer.state_label : "未连接";
    els.printerState.className = `pill ${usbOk ? printer.badge : "bad"}`;
    printerReady = printer.accepting && printer.state !== 5 && usbOk;

    const hints = printer.reasons.map((reason) => PRINTER_REASON_HINTS[reason] || reason);
    if (!printer.accepting) hints.unshift("打印队列暂不接受新任务");
    if (printer.message) hints.push(printer.message);
    els.note.hidden = hints.length === 0;
    els.noteText.textContent = hints.join("；");
    updateActionbar();
  }

  function renderJobs(jobs) {
    lastJobs = jobs;
    const active = jobs.filter((job) => ACTIVE_STATES.has(job.state)).length;
    els.jobsHint.textContent = active ? `${active} 个进行中` : "";

    // 这次提交的任务：文件标签和操作栏跟着显示它的进度
    let followed = false;
    for (const item of files) {
      if (!item.jobId) continue;
      const job = jobs.find((entry) => entry.id === item.jobId);
      if (job) {
        if (!item.job || job.state !== item.job.state) {
          item.job = job;
          item.cancelError = null;
          followed = true;
        }
        item.jobSeen = true;
      } else if (item.jobSeen && item.job && ACTIVE_STATES.has(item.job.state)) {
        // 队列不保留打完的任务时，它会从列表里消失：消失前还在打印的，按已完成算
        item.job = { ...item.job, state: 9, badge: "ok", state_label: "已完成" };
        followed = true;
      }
    }
    if (followed) files.forEach(refreshItem);

    // 任务列表平时收着，收着的时候不用画表格
    if (els.jobsPanel.open) renderJobRows(jobs);
  }

  function renderJobRows(jobs) {
    const rows = jobs.map((job) => {
      const tr = document.createElement("tr");
      tr.classList.toggle("mine", myJobs.has(job.id));

      const state = document.createElement("td");
      const badge = document.createElement("span");
      badge.className = `pill ${job.badge}`;
      badge.textContent = job.state_label;
      state.append(badge);

      const title = document.createElement("td");
      title.className = "title";
      title.textContent = job.title;
      if ([4, 6, 8].includes(job.state)) {
        const detail = jobDetail(job);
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
        button.className = "btn btn-link btn-sm";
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
        els.printerState.textContent = "未连接";
        els.printerState.className = "pill";
        printerReady = false;
        updateActionbar();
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

  updateOptionStates();
  refreshRangesField();
  draw();
  updateActionbar();

  els.printBtn.addEventListener("click", printAll);
  els.cancelBtn.addEventListener("click", cancelPrint);

  // 任务列表平时收着；点开过的人下次进来还开着
  els.jobsPanel.open = localStorage.getItem(JOBS_KEY) === "1";
  els.jobsPanel.addEventListener("toggle", () => {
    localStorage.setItem(JOBS_KEY, els.jobsPanel.open ? "1" : "0");
    if (els.jobsPanel.open) renderJobRows(lastJobs);
  });
  els.replaceBtn.addEventListener("click", () => els.fileInput.click());
  els.dropzone.addEventListener("click", () => els.fileInput.click());
  els.zoomBtn.addEventListener("click", openViewer);
  els.fileInput.addEventListener("change", () => {
    addFiles(els.fileInput.files);
    els.fileInput.value = "";
  });

  // 份数：加减按钮和直接输入都行，出了输入框就收回 1 到 99 之间
  for (const button of document.querySelectorAll(".stepper button")) {
    button.addEventListener("click", () => {
      els.copies.value = Math.max(1, Math.min(99, (Number(els.copies.value) || 1) + Number(button.dataset.step)));
      updateActionbar();
    });
  }
  els.copies.addEventListener("input", updateActionbar);
  els.copies.addEventListener("blur", () => {
    els.copies.value = Math.max(1, Math.min(99, Number(els.copies.value) || 1));
    updateActionbar();
  });

  els.ranges.addEventListener("input", onSettingsChange);
  for (const control of document.querySelectorAll(".settings select, .switch input, .segmented input")) {
    control.addEventListener("change", onSettingsChange);
  }
  $("range-custom").addEventListener("change", () => els.ranges.focus()); // 选了“自定义”就直接输入页码

  // 翻页
  els.firstBtn.addEventListener("click", () => goTo(0));
  els.prevBtn.addEventListener("click", () => step(-1));
  els.nextBtn.addEventListener("click", () => step(1));
  els.lastBtn.addEventListener("click", () => {
    const item = activeItem();
    if (item) goTo(item.view.sheets - 1);
  });
  els.pageInput.addEventListener("change", () => goTo(parseInt(els.pageInput.value, 10) - 1));
  els.pageInput.addEventListener("focus", () => els.pageInput.select());
  document.addEventListener("keydown", (event) => {
    if (els.viewer.open || event.altKey || event.ctrlKey || event.metaKey) return;
    if (event.target instanceof Element && event.target.closest("input, textarea, select, [contenteditable]")) return;
    const item = activeItem();
    if (!item || !item.view || item.view.mode === "none") return;
    const pages = event.key === "PageUp" || event.key === "PageDown";
    // PageUp、PageDown 本来是用来滚页面的，只在焦点就在预览区时才拿来翻页
    if (pages && event.target !== els.stage) return;
    if (event.key === "ArrowLeft" || event.key === "PageUp") step(-1);
    else if (event.key === "ArrowRight" || event.key === "PageDown") step(1);
    else if (event.key === "Home") goTo(0);
    else if (event.key === "End") goTo(item.view.sheets - 1);
    else return;
    event.preventDefault();
  });

  // 手机上左右滑动翻页；滑过之后紧跟的那一下点击不算点开放大
  els.stage.addEventListener("touchstart", (event) => {
    touchX = event.changedTouches[0].clientX;
    touchY = event.changedTouches[0].clientY;
    swiped = false;
  }, { passive: true });
  els.stage.addEventListener("touchend", (event) => {
    const dx = event.changedTouches[0].clientX - touchX;
    const dy = event.changedTouches[0].clientY - touchY;
    if (Math.abs(dx) > 48 && Math.abs(dx) > Math.abs(dy) * 1.5) {
      swiped = true;
      step(dx < 0 ? 1 : -1);
    }
  }, { passive: true });
  els.stage.addEventListener("click", (event) => {
    if (swiped) {
      swiped = false;
      return;
    }
    if (!els.sheet.hidden && !els.sheet.classList.contains("skipped")) openViewer();
  });

  // 画布大小变了（拉窗口、转屏幕），纸跟着重新摆
  new ResizeObserver(() => {
    if (!els.sheet.hidden) fitSheet(sheetRatio);
  }).observe(els.stage);
  new ResizeObserver(updateTabsOverflow).observe(els.fileTabs);
  els.fileTabs.addEventListener("scroll", updateTabsOverflow, { passive: true });

  // 放大窗口：左右方向键翻页，Esc 由浏览器处理
  els.viewerPrev.addEventListener("click", () => {
    if (viewerItem) {
      goTo(viewerItem.index - 1);
      showViewerPage();
    }
  });
  els.viewerNext.addEventListener("click", () => {
    if (viewerItem) {
      goTo(viewerItem.index + 1);
      showViewerPage();
    }
  });
  els.viewerClose.addEventListener("click", () => els.viewer.close());
  els.viewer.addEventListener("click", (event) => {
    if (event.target === els.viewer) els.viewer.close(); // 点图片以外的空白处关闭
  });
  els.viewer.addEventListener("keydown", (event) => {
    if (event.key === "ArrowLeft") els.viewerPrev.click();
    if (event.key === "ArrowRight") els.viewerNext.click();
  });
  els.viewer.addEventListener("close", () => {
    viewerItem = null;
  });

  // 把文件拖到页面任何位置都行，同时防止浏览器直接打开这个文件
  for (const name of ["dragenter", "dragover", "dragleave", "drop"]) {
    document.addEventListener(name, (event) => event.preventDefault());
  }
  document.addEventListener("dragenter", (event) => {
    if (!event.dataTransfer || !event.dataTransfer.types.includes("Files")) return;
    dragDepth += 1;
    document.body.classList.add("dragging");
    els.stageDrop.hidden = files.length === 0;
  });
  const endDrag = () => {
    dragDepth = 0;
    document.body.classList.remove("dragging");
    els.stageDrop.hidden = true;
  };
  document.addEventListener("dragleave", () => {
    if (--dragDepth <= 0) endDrag();
  });
  document.addEventListener("dragend", endDrag);
  document.addEventListener("drop", (event) => {
    endDrag();
    addFiles(event.dataTransfer.files);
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
