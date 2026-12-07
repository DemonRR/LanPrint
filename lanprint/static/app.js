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

  const els = {
    dropzone: $("dropzone"),
    fileInput: $("file-input"),
    copies: $("copies"),
    ranges: $("page-ranges"),
    nup: $("number-up"),
    pageSet: $("page-set"),
    printBtn: $("print-btn"),
    queue: $("queue-list"),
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

  let queue = []; // 已选、等待提交的文件
  let busy = false;
  let printerReady = false;
  let refreshing = false;
  let timer = null;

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

  async function api(path, options = {}) {
    const headers = Object.assign({}, options.headers);
    if (accessCode()) headers["X-LanPrint-Code"] = accessCode();
    const res = await fetch(path, Object.assign({}, options, { headers }));
    const data = await res.json().catch(() => ({}));
    if (res.status === 401) throw authError(data.error);
    if (!res.ok) throw new Error(data.error || `请求失败（HTTP ${res.status}）`);
    return data;
  }

  // ------------------------------------------------------------------ 提交打印

  function setStatus(el, text, kind) {
    el.textContent = text;
    el.className = `status${kind ? ` ${kind}` : ""}`;
  }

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

  function addFiles(fileList) {
    const files = Array.from(fileList);
    if (!files.length || busy) return;
    els.queue.replaceChildren();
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
      return { file, status };
    });
    updateButtons();
  }

  function upload(file, status) {
    return new Promise((resolve, reject) => {
      const form = new FormData();
      form.append("file", file, file.name);
      form.append("copies", els.copies.value);
      form.append("page_ranges", els.ranges.value);
      form.append("number_up", els.nup.value);
      form.append("page_set", els.pageSet.value);

      const xhr = new XMLHttpRequest();
      xhr.open("POST", "/api/print");
      if (accessCode()) xhr.setRequestHeader("X-LanPrint-Code", accessCode());
      xhr.upload.onprogress = (event) => {
        if (event.lengthComputable) setStatus(status, `上传 ${Math.round((event.loaded / event.total) * 100)}%`);
      };
      xhr.onload = () => {
        let data = {};
        try {
          data = JSON.parse(xhr.responseText);
        } catch (err) {
          // 不是 JSON 时按错误处理
        }
        if (xhr.status === 401) reject(authError(data.error));
        else if (xhr.status >= 300) reject(new Error(data.error || `请求失败（HTTP ${xhr.status}）`));
        else resolve(data);
      };
      xhr.onerror = () => reject(new Error("网络错误，上传中断"));
      xhr.send(form);
    });
  }

  async function printAll() {
    if (busy || !queue.length) return;
    busy = true;
    updateButtons();
    let needAuth = false;
    for (let i = 0; i < queue.length; i++) {
      const item = queue[i];
      try {
        const result = await upload(item.file, item.status);
        const trimmed = result.blank_pages_removed ? `（已去掉末尾 ${result.blank_pages_removed} 页空白页）` : "";
        setSubmitted(item.status, `已提交 · 任务 #${result.job_id}${trimmed}`, result.layout_warning);
      } catch (err) {
        setStatus(item.status, err.message, "bad");
        // 密码不对：输完密码后从这个文件起重新提交
        if (err.auth) {
          needAuth = true;
          queue = queue.slice(i);
          break;
        }
      }
    }
    busy = false;
    if (!needAuth) queue = [];
    updateButtons();
    refresh();
  }

  function updateButtons() {
    els.printBtn.disabled = busy || !queue.length || !printerReady;
    els.printBtn.textContent = busy ? "正在提交…" : `打印${queue.length > 1 ? ` ${queue.length} 个文件` : ""}`;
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

  els.authForm.addEventListener("submit", (event) => {
    event.preventDefault();
    localStorage.setItem(CODE_KEY, els.authCode.value.trim());
    els.overlay.hidden = true;
    refresh();
    printAll();
  });

  document.addEventListener("visibilitychange", () => {
    if (document.hidden) clearTimeout(timer);
    else refresh();
  });

  if (AUTH_REQUIRED && !accessCode()) showAuth();
  refresh();
})();
