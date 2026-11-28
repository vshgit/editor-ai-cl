/* "Новый ролик": client checks, tus upload with resume, server check, options, start. */
(function () {
  "use strict";
  var root = document.getElementById("new-page");
  if (!root) return;
  var A = window.App;
  var $ = function (sel) { return root.querySelector(sel); };
  var $$ = function (sel) { return Array.prototype.slice.call(root.querySelectorAll(sel)); };

  var MAX_BYTES = Number(root.dataset.maxBytes);
  var MAX_SEC = Number(root.dataset.maxSeconds);
  var available = Number(root.dataset.available);
  var CHUNK = 50 * 1024 * 1024;
  var OPT_KEY = "montage.options";

  var st = { file: null, duration: null, upload: null, uploadId: null, jobId: null, cost: null,
             pct: 0, sent: 0, startedAt: 0, mode: "empty", paused: false };

  /* ---------- options ---------- */
  function loadOptions() {
    try {
      var saved = JSON.parse(localStorage.getItem(OPT_KEY) || "null");
      if (saved && !root.dataset.jobId) {
        $$("[data-opt]").forEach(function (b) {
          if (b.dataset.opt in saved) b.setAttribute("aria-pressed", saved[b.dataset.opt] ? "true" : "false");
        });
      }
    } catch (e) { /* ignore */ }
  }
  function options() {
    var o = {};
    $$("[data-opt]").forEach(function (b) { o[b.dataset.opt] = b.getAttribute("aria-pressed") === "true"; });
    return o;
  }
  $$("[data-opt]").forEach(function (b) {
    b.addEventListener("click", function () {
      b.setAttribute("aria-pressed", b.getAttribute("aria-pressed") === "true" ? "false" : "true");
      try { localStorage.setItem(OPT_KEY, JSON.stringify(options())); } catch (e) { /* ignore */ }
      renderSide();
    });
  });

  /* ---------- view ---------- */
  function show(mode) {
    st.mode = mode;
    $$("[data-state]").forEach(function (el) {
      el.hidden = el.dataset.state !== mode;
    });
    $("[data-resume-hint]").hidden = mode !== "empty" || !$("[data-resume-hint]").dataset.has;
    // the server's «Загрузка … остановлена на N %» is only about the empty screen
    var rs = $("[data-resume-server]");
    if (rs) rs.hidden = mode !== "empty" || rs.dataset.done === "1";
    renderSide();
  }
  function renderSide() {
    var start = $("[data-start]"), wait = $("[data-wait]");
    var cost = st.cost != null ? st.cost : (st.duration ? Math.max(1, Math.ceil(st.duration)) : null);
    $("[data-cost]").textContent = cost != null ? A.fmtSec(cost) : "—";
    $("[data-after]").textContent = cost != null ? A.fmtSec(available - cost) : "—";
    $("[data-tc]").textContent = st.duration ? A.fmtTc(st.duration, true) : "--:--:--";
    var short = cost != null && cost > available;
    $("[data-topup-link]").hidden = !short || st.mode === "error";
    var noOpts = !Object.values(options()).some(Boolean);
    var ready = st.mode === "uploaded" && st.jobId && !short && !noOpts;
    start.hidden = !ready;
    wait.hidden = ready;
    var pct = Math.floor(st.pct) + "%";
    wait.textContent = st.mode === "error" ? (st.errorWait || "Сначала загрузите исходник") :
      st.mode === "uploaded" && noOpts ? "Выберите хотя бы одну опцию" :
      short ? "Не хватает секунд" :
      st.mode === "transfer" && st.checking ? "Проверяем файл…" :
      st.mode === "transfer" ? (st.paused ? "Загрузка на паузе · " + pct : "Дождитесь загрузки · " + pct) :
      "Сначала загрузите исходник";
  }
  /* error zone (DESIGN: title, hint, note; "Пополнить" when the balance is short) */
  function showError(title, hint, note, opt) {
    opt = opt || {};
    $("[data-error-title]").textContent = title;
    $("[data-error-text]").textContent = hint || "";
    $("[data-error-note]").textContent = note || "";
    $("[data-error-topup]").hidden = !opt.topup;
    st.errorWait = opt.wait || "Сначала загрузите исходник";
    show("error");
  }
  var NOT_STARTED = "Загрузка не начиналась.";
  var NOT_SENT = "Файл загружен, но в монтаж не отправлен. Секунды не списаны.";
  function fileMeta(extra) {
    var parts = [];
    if (st.duration) parts.push(A.fmtTc(st.duration));
    if (st.file) parts.push(A.fmtMb(st.file.size));
    if (extra) parts.push(extra);
    return parts.join(" · ");
  }
  function renderTransfer() {
    var t = $("[data-transfer]");
    t.classList.toggle("paused", st.paused);
    $("[data-file-name]").textContent = st.file ? st.file.name : "";
    $("[data-file-meta]").textContent = fileMeta();
    $("[data-pct]").textContent = Math.floor(st.pct) + "%";
    $("[data-bar]").style.width = st.pct + "%";
    $("[data-bytes]").textContent = st.file ? A.fmtMb(st.sent) + " из " + A.fmtMb(st.file.size) : "";
    $("[data-transfer-label]").textContent = st.checking ? "проверяем файл…" : st.paused ? "на паузе" : "загружаем…";
    var eta = "";
    if (st.checking) eta = "";
    else if (st.paused) eta = "нет связи";
    else if (st.sent > 0 && st.startedAt) {
      var rate = st.sent / ((Date.now() - st.startedAt) / 1000);
      var left = rate > 0 ? (st.file.size - st.sent) / rate : 0;
      eta = left > 90 ? "≈ " + Math.round(left / 60) + " мин" : left > 5 ? "≈ " + Math.round(left) + " с" : "";
    }
    $("[data-eta]").textContent = eta;
    $("[data-uploading]").hidden = st.paused || st.checking;
    $("[data-broken]").hidden = !st.paused;
    if (st.paused && st.stalled) {  // interrupted, and nobody else is writing: say it plainly
      $("[data-eta]").textContent = "";
      $("[data-broken-title]").textContent = "Загрузка не продолжилась";
      $("[data-broken-text]").textContent = "Возможно, прервалась связь. Подождите немного и нажмите «Продолжить»: " +
        "продолжим с места остановки — " + A.fmtMb(st.sent) + " уже на сервере. Пробуем снова автоматически.";
      $("[data-resume]").textContent = "Продолжить";
    } else if (st.paused) {
      $("[data-broken-title]").textContent = "Соединение прервалось";
      $("[data-broken-text]").textContent = "Продолжим с места остановки — " + A.fmtMb(st.sent) +
        " уже на сервере. Пробуем снова автоматически.";
      $("[data-resume]").textContent = "Продолжить сейчас";
    }
    renderSide();
  }

  /* ---------- preview: a frame of the file right in the browser, before the upload ends ---------- */
  function makePreview(file) {
    return new Promise(function (resolve) {
      var v = document.createElement("video");
      var url = URL.createObjectURL(file);
      var finished = false;
      var done = function (d) {
        if (finished) return;
        finished = true; clearTimeout(timer);
        v.removeAttribute("src"); try { v.load(); } catch (e) { /* ignore */ }
        URL.revokeObjectURL(url); resolve(d);
      };
      var timer = setTimeout(function () { done(null); }, 10000);
      function grab() {
        try {
          var w = v.videoWidth, h = v.videoHeight;
          if (!w || !h) return done(null);
          var k = Math.min(1, 480 / Math.max(w, h));
          var c = document.createElement("canvas");
          c.width = Math.round(w * k); c.height = Math.round(h * k);
          c.getContext("2d").drawImage(v, 0, 0, c.width, c.height);
          done(c.toDataURL("image/jpeg", 0.8));
        } catch (e) { done(null); }
      }
      v.muted = true; v.playsInline = true; v.preload = "auto";
      v.onloadeddata = function () {
        var t = Math.min(1, (isFinite(v.duration) ? v.duration : 2) / 10);
        if (t < 0.05) grab(); else v.currentTime = t;
      };
      v.onseeked = grab;
      v.onerror = function () { done(null); };  // e.g. HEVC without a decoder: the server thumb later
      v.src = url;
    });
  }
  function setPreview(src) {
    $$(".file-thumb, .preview").forEach(function (el) {  // incl. the phone's row thumb
      var img = el.querySelector("img.pv");
      if (!src) {
        if (img) el.removeChild(img);
        el.classList.remove("has-pv");
        return;
      }
      if (!img) {
        img = document.createElement("img"); img.className = "pv"; img.alt = "";
        img.addEventListener("error", function () {
          if (img.parentNode) img.parentNode.removeChild(img);
          el.classList.remove("has-pv");
        });
        el.appendChild(img);
      }
      img.src = src;
      el.classList.add("has-pv");
    });
  }
  function serverPreview(jobId) {  // after the server check: its thumbnail, if the browser had none
    if (!st.preview && jobId) setPreview("/api/jobs/" + jobId + "/thumb");
  }

  /* ---------- client checks ---------- */
  function probeDuration(file) {
    return new Promise(function (resolve) {
      var v = document.createElement("video");
      var url = URL.createObjectURL(file);
      var done = function (d) { URL.revokeObjectURL(url); resolve(d); };
      var timer = setTimeout(function () { done(null); }, 8000);
      v.preload = "metadata";
      v.muted = true;
      v.onloadedmetadata = function () { clearTimeout(timer); done(isFinite(v.duration) ? v.duration : null); };
      v.onerror = function () { clearTimeout(timer); done(null); };  // e.g. HEVC without a decoder
      v.src = url;
    });
  }
  async function pick(file) {
    if (!file) return;
    if (st.upload) { try { st.upload.abort(); } catch (e) { /* ignore */ } }
    st = { file: file, duration: null, upload: null, uploadId: null, jobId: null, cost: null,
           pct: 0, sent: 0, startedAt: 0, mode: "empty", paused: false, checking: false };
    var ext = (file.name.split(".").pop() || "").toLowerCase();
    if (ext !== "mp4" && ext !== "mov") {
      return showError("Формат " + (ext ? ext.toUpperCase() : "файла") + " не поддерживается",
        "Загрузите MP4 или MOV (H.264 или HEVC) — подойдёт обычная запись камеры телефона.", NOT_STARTED);
    }
    if (file.size > MAX_BYTES) {
      return showError("Файл " + A.fmtGb(file.size) + " — максимум " + Math.round(MAX_BYTES / Math.pow(1024, 3)) + " ГБ",
        "Снимите в 1080p или сожмите файл.", NOT_STARTED);
    }
    // the file is taken: show the usual «загружаем…» right away, while the duration is read and
    // the server says whether the same file is already going on in another tab (owner, TASK-05)
    show("transfer"); renderTransfer();
    st.duration = await probeDuration(file);
    if (st.file !== file) return;
    if (st.duration && st.duration > MAX_SEC + 0.5) {
      return showError("Ролик " + A.fmtTc(st.duration) + " — максимум " + Math.round(MAX_SEC / 60) + " минут",
        "Обрежьте ролик или разделите его на части.", NOT_STARTED);
    }
    if (st.duration && Math.ceil(st.duration) > available) {
      showError("Не хватает секунд монтажа",
        "Ролик " + A.fmtTc(st.duration) + " — нужно " + A.fmtSec(Math.ceil(st.duration)) + ", на балансе " + A.fmtSec(available) + ".",
        "Пополните баланс или выберите ролик короче.", { topup: true, wait: "Не хватает секунд" });
      return;
    }
    setPreview(null);
    makePreview(file).then(function (d) {
      if (d && st.file === file) { st.preview = d; setPreview(d); }
    });
    var fp = fingerprint(file);
    try {
      var found = await A.api("GET", "/api/uploads-lookup?fp=" + encodeURIComponent(fp));
      if (found.state === "draft") {  // «Этот ролик уже загружен — открыли его»
        location.href = "/videos/" + found.job_id + "?already=1";
        return;
      }
      if (found.state === "uploading") {
        // the same file is being uploaded in another tab right now: do not take it over (owner, TASK-05)
        var g = await growth(fp, found);
        if (st.file !== file) return;
        if (g.found.state === "draft") { location.href = "/videos/" + g.found.job_id + "?already=1"; return; }
        if (g.growing) { showOtherTab(g.found.offset, true); return; }
        startUpload(g.found.state === "uploading" ? g.found.url : null);
        return;
      }
      startUpload(null);
    } catch (e) {
      if (e.message === "auth") return;
      startUpload(null);
    }
  }

  function fingerprint(file) {  // the same parts tus uses: name, size, modification time
    return [file.name, file.size, file.lastModified].join("|");
  }

  function sleep(ms) { return new Promise(function (res) { setTimeout(res, ms); }); }
  /* is this upload going on somewhere right now? The server's file grows (checked twice, 4 s apart) */
  async function growth(fp, first) {
    var a = first;
    try { if (!a) a = await A.api("GET", "/api/uploads-lookup?fp=" + encodeURIComponent(fp)); }
    catch (e) { return { found: { state: "none" }, growing: false }; }
    if (a.state !== "uploading" || !a.active) return { found: a, growing: false };  // untouched for 30 s
    await sleep(4000);
    var b = a;
    try { b = await A.api("GET", "/api/uploads-lookup?fp=" + encodeURIComponent(fp)); } catch (e) { /* keep a */ }
    return { found: b, growing: b.state === "uploading" && b.offset > a.offset };
  }
  function lookupFile(file) {
    return A.api("GET", "/api/uploads-lookup?fp=" + encodeURIComponent(fingerprint(file)));
  }

  /* tusd answers ERR_UPLOAD_INTERRUPTED / LOCKED whenever any other request touched the
     upload — a real second tab, but also a stale request of a slow connection. «Другая
     вкладка» is said only when the server sees the upload growing without us (TASK-05). */
  var VERIFY_MS = 4000;
  var STALL_DELAYS = [5000, 10000, 20000, 30000];
  var otherTabTimer = null, retryTimer = null;
  async function verifyInterrupted() {
    var file = st.file, a = null, b = null;
    try { a = await lookupFile(file); } catch (e) { if (e.message === "auth") return; }
    if (st.file !== file) return;
    if (a && a.state !== "uploading") { explainGone(); return; }
    await sleep(VERIFY_MS);
    if (st.file !== file) return;
    try { b = await lookupFile(file); } catch (e) { if (e.message === "auth") return; }
    if (st.file !== file) return;
    if (b && b.state !== "uploading") { explainGone(); return; }
    if (a && b && b.offset > a.offset) {
      clientLog("verify", 0, "other tab: " + a.offset + " -> " + b.offset);
      showOtherTab(b.offset);
      return;
    }
    clientLog("verify", 0, "stalled at " + (b || a || {}).offset);
    showStalled(b || a);
  }

  function showStalled(found) {
    clearInterval(otherTabTimer);
    if (found && found.offset != null && st.file) {
      st.sent = found.offset; st.pct = st.file.size ? (found.offset / st.file.size) * 100 : 0;
    }
    st.stalled = true; st.paused = true; st.checking = false;
    st.srvOffset = found && found.offset != null ? found.offset : st.sent;
    show("transfer"); renderTransfer();
    scheduleRetry();
  }
  /* automatic retries with a pause: our next request frees tusd's lock of a stale one */
  function scheduleRetry() {
    clearTimeout(retryTimer);
    var file = st.file, up = st.upload;
    if (!file || !up) return;
    st.retryN = (st.retryN || 0) + 1;
    var d = STALL_DELAYS[Math.min(st.retryN - 1, STALL_DELAYS.length - 1)];
    retryTimer = setTimeout(async function () {
      if (st.file !== file || st.upload !== up || !st.paused) return;
      var f = null;
      try { f = await lookupFile(file); } catch (e) { if (e.message === "auth") return; }
      if (st.file !== file || st.upload !== up || !st.paused) return;
      if (f && f.state !== "uploading") { explainGone(); return; }
      if (f && st.srvOffset != null && f.offset > st.srvOffset) { showOtherTab(f.offset); return; }
      if (f) st.srvOffset = f.offset;
      up.abort().then(function () { up.start(); });
    }, d);
  }

  function showOtherTab(offset, picked) {
    clearTimeout(retryTimer);
    st.stalled = false;
    if (picked) {  // a new tab chose the file another tab is uploading: nothing was started here
      showError("Этот файл сейчас загружается в другой вкладке",
        "Следите за загрузкой в той вкладке или откройте «Мои ролики». Если она остановится, продолжим здесь.",
        "", { wait: "Загрузка идёт в другой вкладке" });
    } else {
      showError("Эту загрузку продолжает другая вкладка",
        "Файл не потерян: следите за загрузкой в той вкладке или откройте «Мои ролики».",
        "В этой вкладке загрузка остановлена.", { wait: "Загрузка идёт в другой вкладке" });
    }
    // Б8: keep the message true — follow what the other tab does with the upload;
    // if it stops growing for 30 s, the upload is continued here
    clearInterval(otherTabTimer);
    var file = st.file, last = offset, still = 0;
    otherTabTimer = setInterval(async function () {
      if (st.mode !== "error" || st.file !== file) { clearInterval(otherTabTimer); return; }
      var found;
      try { found = await lookupFile(file); }
      catch (e) { return; }
      if (found.state === "uploading") {
        if (last == null || found.offset > last) { last = found.offset; still = 0; return; }
        if (++still >= 6) {
          clearInterval(otherTabTimer);
          if (st.upload) { st.retryN = 0; showStalled(found); } else startUpload(found.url);
        }
        return;
      }
      clearInterval(otherTabTimer);
      if (found.state === "draft") { location.href = "/videos/" + found.job_id + "?already=1"; return; }
      showError("Загрузку отменили в другой вкладке",
        "Загруженная часть удалена. Выберите файл заново — загрузка начнётся сначала.",
        "", { wait: "Сначала загрузите исходник" });
    }, 5000);
  }

  async function explainGone() {
    var found = { state: "none" };
    try { found = await A.api("GET", "/api/uploads-lookup?fp=" + encodeURIComponent(fingerprint(st.file))); }
    catch (e) { if (e.message === "auth") return; }
    if (found.state === "uploading") { showStalled(found); return; }  // not proven to be another tab
    if (found.state === "draft") {  // finished in another tab
      location.href = "/videos/" + found.job_id + "?already=1";
      return;
    }
    showError("Загрузку отменили в другой вкладке",
      "Загруженная часть удалена. Выберите файл заново — загрузка начнётся сначала.",
      "", { wait: "Сначала загрузите исходник" });
  }

  function clientLog(event, status, message) {
    try {
      fetch("/api/client-log", { method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ upload_id: st.uploadId || (st.upload && st.upload.url ? st.upload.url.split("/").pop() : ""),
                               event: event, status: status, message: String(message || "").slice(0, 300) }) });
    } catch (e) { /* ignore */ }
  }

  /* ---------- tus upload ---------- */
  /* tus-js-client (4.3.1 and 5.0 pre) starts a NEW upload when the resume request (HEAD)
     gets any non-2xx answer except 423 — e.g. 502 while the server restarts — and
     onShouldRetry is not consulted there. Turning a 5xx HEAD into a request error makes
     the library retry with retryDelays and then resume from the stored offset. */
  var baseStack = new tus.DefaultHttpStack({});
  var retryStack = {
    getName: function () { return "montage-retry-5xx"; },
    createRequest: function (method, url) {
      var req = baseStack.createRequest(method, url);
      var send = req.send.bind(req);
      req.send = function (body) {
        return send(body).then(function (res) {
          if (method === "HEAD" && res.getStatus() >= 500) {
            throw new Error("tus: server unavailable (" + res.getStatus() + "), retrying");
          }
          return res;
        });
      };
      return req;
    }
  };

  function startUpload(resumeUrl) {
    var file = st.file;
    var meta = { filename: file.name, filetype: file.type || "", fp: fingerprint(file) };
    if (st.duration) meta.duration = String(Math.round(st.duration * 1000) / 1000);
    var up = new tus.Upload(file, {
      endpoint: "/files/",
      chunkSize: CHUNK,
      httpStack: retryStack,
      retryDelays: [0, 1000, 3000, 5000, 10000, 15000, 30000, 30000, 60000, 60000, 60000],
      metadata: meta,
      removeFingerprintOnSuccess: true,
      onShouldRetry: function (err) {
        var s = err.originalResponse ? err.originalResponse.getStatus() : 0;
        clientLog("retry", s, err.message);
        if (s === 401) { A.toLogin(); return false; }
        if (s === 403) return false;  // not the session: the upload is gone or someone else's
        if (s >= 400 && s < 500 && s !== 409 && s !== 423 && s !== 429) return false;
        st.paused = true; renderTransfer();
        return true;
      },
      onProgress: function (sent, total) {
        if (!st.startedAt) st.startedAt = Date.now();
        st.sent = sent; st.pct = total ? (sent / total) * 100 : 0;
        st.paused = false;
        if (st.stalled || st.retryN) { st.stalled = false; st.retryN = 0; clearTimeout(retryTimer); }
        renderTransfer();
      },
      onError: function (err) {
        var res = err.originalResponse;
        var s = res ? res.getStatus() : 0;
        clientLog("error", s, err.message);
        if (s >= 400 && s < 500) {
          var raw = "";
          try { raw = res.getBody() || ""; } catch (e) { raw = ""; }
          // Б3: the same upload continued in another tab (tusd interrupts this request)
          // TASK-05: or by a stale request of this browser — check before saying «другая вкладка»
          if (/ERR_UPLOAD_INTERRUPTED|ERR_MISMATCHED_OFFSET|ERR_UPLOAD_LOCKED/.test(raw) || s === 409 || s === 423) {
            st.paused = true; st.stalled = true; renderTransfer();
            verifyInterrupted();
            return;
          }
          // Б8: 403 — the upload is not "uploading" any more: continued, finished or cancelled elsewhere
          if (s === 403) {
            explainGone();
            return;
          }
          var b = {};
          try { b = JSON.parse(raw); } catch (e) { b = {}; }
          if (!b.title && s !== 413) {  // never a bare "error": say what happened and what to do
            var code = (raw.match(/ERR_[A-Z_]+/) || [""])[0];
            b = { title: "Загрузка прервалась", hint: "Выберите файл ещё раз — продолжим с места остановки." +
                  (code ? " Код: " + code + "." : "") };
          }
          if (!b.title && s === 413) b = { title: "Файл больше " + Math.round(MAX_BYTES / Math.pow(1024, 3)) + "\u00a0ГБ", hint: "Снимите в 1080p или сожмите файл." };
          var bal = b.code === "balance";
          showError(b.title || "Сервер не принял файл", b.hint || "",
            bal ? "Пополните баланс или выберите ролик короче." : NOT_STARTED,
            bal ? { topup: true, wait: "Не хватает секунд" } : {});
          return;
        }
        st.paused = true; renderTransfer();  // network: keep the file, offer "Продолжить сейчас"
        scheduleRetry();                       // and keep «Пробуем снова автоматически» true
      },
      onSuccess: function () {
        st.uploadId = up.url.split("/").filter(Boolean).pop();
        st.pct = 100; st.sent = file.size; st.checking = true; st.paused = false;
        renderTransfer();
        pollCheck();
      }
    });
    if (resumeUrl) up.options.uploadUrl = resumeUrl;  // found on the server by the fingerprint
    st.upload = up;
    show("transfer");
    renderTransfer();
    up.findPreviousUploads().then(function (prev) {
      if (!resumeUrl && prev.length) up.resumeFromPreviousUpload(prev[0]);
      up.start();
    });
  }

  async function pollCheck() {
    for (var i = 0; i < 400; i++) {
      try {
        var r = await A.api("GET", "/api/uploads/" + st.uploadId);
        if (r.state === "ready") {
          st.jobId = r.job_id; st.duration = r.duration; st.cost = r.cost; available = r.available;
          A.setBalance(available);
          var rs = $("[data-resume-server]");
          if (rs) rs.dataset.done = "1";   // that upload is finished now: never show it again
          markUploaded(st.file ? st.file.name : "", fileMeta(r.width ? r.width + "×" + r.height : ""));
          serverPreview(r.job_id);
          history.replaceState(null, "", "/videos/" + r.job_id);
          return;
        }
        if (r.state === "rejected") {
          showError(r.title || "Не удалось прочитать видео", r.hint || "", NOT_SENT, { wait: "Выберите другой файл" });
          return;
        }
      } catch (e) {
        if (e.message === "auth") return;
      }
      await new Promise(function (res) { setTimeout(res, 1500); });
    }
    showError("Не удалось проверить файл", "Попробуйте загрузить его ещё раз.", NOT_SENT, { wait: "Выберите другой файл" });
  }

  function markUploaded(name, meta) {
    $("[data-up-name]").textContent = name;
    $("[data-up-meta]").textContent = meta;
    show("uploaded");
  }

  /* ---------- previous unfinished upload (after reload) ---------- */
  function findLeftovers() {
    var out = [];
    try {
      for (var i = 0; i < localStorage.length; i++) {
        var k = localStorage.key(i);
        if (k && k.indexOf("tus::") === 0) {
          var v = JSON.parse(localStorage.getItem(k));
          if (v && v.uploadUrl && v.metadata && v.metadata.filename) { v._key = k; out.push(v); }
        }
      }
    } catch (e) { /* ignore */ }
    return out;
  }
  /* «Загрузка остановлена — выберите этот же файл» only for uploads that really stand still;
     uploads going on in other tabs are not mentioned (owner, TASK-05). Asks the app, never tusd:
     a HEAD to tusd interrupts the same upload in another tab. */
  async function showLeftover() {
    var list = findLeftovers();
    for (var i = 0; i < list.length; i++) {
      var v = list[i];
      if (!v.metadata.fp) { try { localStorage.removeItem(v._key); } catch (e) { /* ignore */ } continue; }
      var g = await growth(v.metadata.fp, null);
      var r = g.found;
      if (r.state !== "uploading" || r.url !== v.uploadUrl.replace(/^https?:\/\/[^/]+/, "")) {
        try { localStorage.removeItem(v._key); } catch (e) { /* ignore */ }  // finished, replaced or expired
        continue;
      }
      if (g.growing) continue;  // going on in another tab
      var hint = $("[data-resume-hint]");
      $("[data-resume-name]").textContent = v.metadata.filename;
      $("[data-resume-done]").textContent = A.fmtMb(Number(r.offset || 0)) + " из " + A.fmtMb(v.size);
      hint.dataset.has = "1";
      hint.hidden = st.mode !== "empty";
      return;
    }
  }

  /* ---------- wiring ---------- */
  var input = $("[data-file]");
  $$("[data-pick]").forEach(function (b) { b.addEventListener("click", function () { input.value = ""; input.click(); }); });
  input.addEventListener("change", function () { pick(input.files[0]); });
  var zone = $("[data-dropzone]");
  ["dragenter", "dragover"].forEach(function (ev) {
    zone.addEventListener(ev, function (e) { e.preventDefault(); zone.classList.add("dragover"); });
  });
  ["dragleave", "drop"].forEach(function (ev) {
    zone.addEventListener(ev, function (e) { e.preventDefault(); zone.classList.remove("dragover"); });
  });
  zone.addEventListener("drop", function (e) { if (e.dataTransfer.files.length) pick(e.dataTransfer.files[0]); });
  var dlg = document.querySelector("[data-confirm]");
  function confirmReset(text) {
    return new Promise(function (resolve) {
      if (!dlg || typeof dlg.showModal !== "function") { resolve(window.confirm(text)); return; }
      dlg.querySelector("[data-confirm-text]").textContent = text;
      dlg.returnValue = "";
      dlg.addEventListener("close", function h() { dlg.removeEventListener("close", h); resolve(dlg.returnValue === "ok"); });
      dlg.showModal();
    });
  }
  async function resetAll() {
    var upId = st.upload && st.upload.url ? st.upload.url.split("/").pop() : st.uploadId;
    var finished = !!st.jobId || st.mode === "uploaded" || st.checking;
    if (st.upload) {
      try {
        if (finished) await st.upload.abort(false);   // nothing to delete on tusd: the draft goes below
        else await st.upload.abort(true);              // stop and delete the partial upload
      } catch (e) { /* ignore */ }
    }
    try {
      if (st.jobId) await A.api("POST", "/api/jobs/" + st.jobId + "/discard");
      else if (upId) await A.api("POST", "/api/uploads/" + upId + "/discard");
    } catch (e) { /* a draft that is already gone is fine */ }
    st = { mode: "empty", pct: 0, sent: 0 };
    setPreview(null);
    input.value = "";
    history.replaceState(null, "", "/new");
    show("empty");
  }
  $("[data-cancel]").addEventListener("click", async function () {
    if (await confirmReset("Загрузка остановится, загруженное удалится.")) resetAll();
  });
  $("[data-resume]").addEventListener("click", function () {
    if (!st.upload) return;
    clearTimeout(retryTimer);
    st.upload.abort().then(function () { st.paused = false; renderTransfer(); st.upload.start(); });
  });
  window.addEventListener("online", function () {
    if (st.upload && st.paused) { st.upload.abort().then(function () { st.upload.start(); }); }
  });
  window.addEventListener("offline", function () { if (st.mode === "transfer" && !st.checking) { st.paused = true; renderTransfer(); } });
  $("[data-replace]").addEventListener("click", async function () {
    if (await confirmReset("Загруженный файл будет удалён.")) resetAll();
  });
  $("[data-start]").addEventListener("click", async function () {
    var btn = this, err = $("[data-start-error]");
    btn.disabled = true; err.hidden = true;
    try {
      await A.api("POST", "/api/jobs/" + st.jobId + "/start", { options: options() });
      location.href = "/videos/" + st.jobId;
    } catch (e) {
      btn.disabled = false;
      if (e.message === "auth") return;
      err.textContent = e.message; err.hidden = false;
      if (e.status === 402) $("[data-topup-link]").hidden = false;
      if (e.status === 409 && e.code === "state") location.href = "/videos/" + st.jobId;
    }
  });

  /* ---------- initial state ---------- */
  loadOptions();
  var rejected = document.querySelector("template[data-rejected]");
  if (root.dataset.jobId && root.dataset.jobStatus === "uploaded") {
    st.jobId = root.dataset.jobId; st.cost = Number(root.dataset.jobCost) || null;
    A.api("GET", "/api/jobs/" + st.jobId).then(function (j) {
      st.duration = j.duration; st.cost = j.cost; available = j.balance.available;
      markUploaded($("[data-up-name]").textContent, A.fmtTc(j.duration));
    }).catch(function () {});
    serverPreview(st.jobId);
    show("uploaded");
  } else if (rejected) {
    var rr = rejected.content.textContent.trim().split("\n");
    showError(rr[0] || "Не удалось прочитать видео", rr.slice(1).join(" "), NOT_SENT, { wait: "Выберите другой файл" });
  } else {
    show("empty");
    if (!root.querySelector("[data-resume-server]")) showLeftover();
  }
  if (/[?&]already=1/.test(location.search)) {
    var fl = $("[data-flash]");
    fl.textContent = "Этот ролик уже загружен — открыли его.";
    fl.hidden = false;
    history.replaceState(null, "", location.pathname);
  }
})();
