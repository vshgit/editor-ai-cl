/* "Мои ролики": while something is in work, refresh the list every 3 s. */
(function () {
  "use strict";
  var root = document.getElementById("videos-page");
  if (!root || root.dataset.poll !== "1") return;
  setTimeout(async function refresh() {
    try {
      var res = await fetch(location.pathname, { credentials: "same-origin" });
      if (res.redirected && res.url.indexOf("/login") >= 0) { window.App.toLogin(); return; }
      var html = await res.text();
      var doc = new DOMParser().parseFromString(html, "text/html");
      var fresh = doc.getElementById("videos-page");
      if (fresh) {
        root.innerHTML = fresh.innerHTML;
        window.App.applyWidths(root);
        if (fresh.dataset.poll !== "1") return;
      }
    } catch (e) { /* retry */ }
    setTimeout(refresh, 3000);
  }, 3000);
})();
