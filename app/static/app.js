/* Shared helpers: API calls, formatting, session expiry, small widgets. No build step. */
(function () {
  "use strict";
  var NBSP = " ";

  function fmtSec(n) {
    n = Math.round(Number(n) || 0);
    return String(n).replace(/\B(?=(\d{3})+(?!\d))/g, NBSP) + NBSP + "с";
  }
  function fmtTc(sec, hours) {
    if (sec == null || isNaN(sec)) return hours ? "--:--:--" : "--:--";
    sec = Math.round(sec);
    var h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
    var p = function (x) { return (x < 10 ? "0" : "") + x; };
    return (hours || h ? p(h) + ":" : "") + p(m) + ":" + p(s);
  }
  function fmtMb(bytes) {
    return String(Math.round((bytes || 0) / 1e6)).replace(/\B(?=(\d{3})+(?!\d))/g, NBSP) + NBSP + "МБ";
  }
  function fmtGb(bytes) {
    return (bytes / Math.pow(1024, 3)).toFixed(1).replace(".", ",") + NBSP + "ГБ";
  }

  function toLogin() {
    var next = location.pathname + location.search;
    location.href = "/login?expired=1&next=" + encodeURIComponent(next);
  }

  async function api(method, url, body) {
    var opt = { method: method, headers: { "Accept": "application/json" }, credentials: "same-origin" };
    if (body !== undefined) {
      opt.headers["Content-Type"] = "application/json";
      opt.body = JSON.stringify(body);
    }
    var res = await fetch(url, opt);
    var data = {};
    try { data = await res.json(); } catch (e) { /* empty body */ }
    if (res.status === 401) { toLogin(); throw new Error("auth"); }
    if (!res.ok) {
      var err = new Error(data.message || "Что-то пошло не так. Попробуйте ещё раз.");
      err.status = res.status; err.code = data.error;
      throw err;
    }
    return data;
  }

  function setBalance(n) {
    document.querySelectorAll("[data-balance]").forEach(function (el) { el.textContent = fmtSec(n); });
  }

  /* widths from data attributes (no inline styles in templates) */
  function applyWidths(root) {
    (root || document).querySelectorAll("[data-w]").forEach(function (el) {
      el.style.width = Math.max(0, Math.min(100, Number(el.dataset.w) || 0)) + "%";
    });
  }

  /* dates are stored in UTC; show them in the viewer's time zone */
  function localTimes(root) {
    (root || document).querySelectorAll("time[data-local]").forEach(function (el) {
      var d = new Date(el.getAttribute("datetime"));
      if (isNaN(d)) return;
      el.textContent = d.toLocaleString("ru-RU", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" }).replace(",", "");
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    applyWidths();
    localTimes();
    /* profile menu */
    var btn = document.querySelector("[data-menu]"), pop = document.querySelector("[data-menu-pop]");
    if (btn && pop) {
      btn.addEventListener("click", function (e) {
        e.stopPropagation();
        pop.hidden = !pop.hidden;
        btn.setAttribute("aria-expanded", String(!pop.hidden));
      });
      document.addEventListener("click", function (e) {
        if (!pop.hidden && !pop.contains(e.target)) { pop.hidden = true; btn.setAttribute("aria-expanded", "false"); }
      });
    }
    /* demo access: copy login and password */
    var copy = document.querySelector("[data-copy-demo]");
    if (copy) {
      copy.addEventListener("click", async function () {
        var text = "Логин: " + document.querySelector("[data-demo-login]").textContent.trim() +
          "\nПароль: " + document.querySelector("[data-demo-password]").textContent.trim();
        var status = document.querySelector("[data-copy-status]");
        try {
          await navigator.clipboard.writeText(text);
          copy.textContent = "Скопировано ✓";
        } catch (e) {
          var range = document.createRange();
          range.selectNodeContents(document.querySelector("[data-demo-password]"));
          var sel = window.getSelection(); sel.removeAllRanges(); sel.addRange(range);
          copy.textContent = "Выделено — нажмите «Копировать»";
        }
        if (status) status.textContent = copy.textContent;
      });
    }
  });

  window.App = { api: api, fmtSec: fmtSec, fmtTc: fmtTc, fmtMb: fmtMb, fmtGb: fmtGb,
    setBalance: setBalance, applyWidths: applyWidths, toLogin: toLogin };
})();
