/* "Баланс": pick a pack, mock top-up, then reload to show the history. */
(function () {
  "use strict";
  var root = document.getElementById("balance-page");
  if (!root) return;
  var A = window.App, picked = 1000;
  var packs = Array.prototype.slice.call(root.querySelectorAll("[data-pack]"));
  packs.forEach(function (b) {
    b.addEventListener("click", function () {
      picked = Number(b.dataset.pack);
      packs.forEach(function (x) { x.setAttribute("aria-pressed", x === b ? "true" : "false"); });
      root.querySelector("[data-picked]").textContent = A.fmtSec(picked);
    });
  });
  root.querySelector("[data-topup]").addEventListener("click", async function () {
    var btn = this, err = root.querySelector("[data-topup-error]");
    btn.disabled = true; err.hidden = true;
    try {
      await A.api("POST", "/api/balance/topup", { seconds: picked });
      location.reload();
    } catch (e) {
      btn.disabled = false;
      if (e.message !== "auth") { err.textContent = e.message; err.hidden = false; }
    }
  });
})();
