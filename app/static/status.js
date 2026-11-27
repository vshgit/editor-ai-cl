/* "Монтаж": poll the job every 2.5 s, update the clapper card. */
(function () {
  "use strict";
  var root = document.getElementById("status-page");
  if (!root) return;
  var A = window.App, id = root.dataset.jobId;
  var $ = function (s) { return root.querySelector(s); };
  var bar = $("[data-pct-bar]");
  bar.style.width = (Number(bar.dataset.pct) || 0) + "%";
  var elapsed = null, tick = null;

  function render(j) {
    $("[data-live]").textContent = j.live;
    $("[data-formal]").textContent = j.formal;
    $("[data-pct-text]").textContent = j.pct + "%";
    bar.style.width = j.pct + "%";
    $("[data-stage-no]").textContent = j.stage_index + " / " + j.stage_total;
    var badge = $("[data-badge]");
    badge.textContent = j.status === "done" ? "СТОП, СНЯТО" : j.status === "failed" ? "СТОП" :
      j.status === "queued" ? "ОЖИДАНИЕ" : "ИДЁТ МОНТАЖ";
    badge.classList.toggle("stopped", j.status === "done" || j.status === "failed");
    $("[data-clap]").classList.toggle("failed", j.status === "failed");
    $("[data-failed-extra]").hidden = j.status !== "failed";
    root.querySelectorAll("[data-while-running]").forEach(function (el) {
      el.hidden = j.status === "failed" || j.status === "done";
    });
    $("[data-done-link]").hidden = j.status !== "done";
    if (j.status === "failed") {
      root.querySelectorAll("[data-reserve-label]").forEach(function (el) { el.textContent = "Вернули на баланс"; });
    }
    if (j.balance) A.setBalance(j.balance.available);
    if (j.elapsed != null) elapsed = j.elapsed;
  }

  async function poll() {
    try {
      var j = await A.api("GET", "/api/jobs/" + id);
      render(j);
      if (j.status === "done" || j.status === "failed") { clearInterval(tick); return; }
    } catch (e) {
      if (e.message === "auth") return;
    }
    setTimeout(poll, 2500);
  }
  tick = setInterval(function () {
    if (elapsed == null) return;
    elapsed += 1;
    root.querySelectorAll("[data-elapsed]").forEach(function (el) {
      el.textContent = A.fmtTc(elapsed, !el.closest(".m-only"));
    });
  }, 1000);
  setTimeout(poll, 1000);
})();
