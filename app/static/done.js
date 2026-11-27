/* «Готово»: «Без субтитров + .srt» downloads the clean MP4 and the .srt with one click. */
(function () {
  "use strict";
  var btn = document.querySelector("[data-also]");
  if (!btn) return;
  btn.addEventListener("click", function () {
    var also = btn.getAttribute("data-also");
    setTimeout(function () {
      var a = document.createElement("a");
      a.href = also; a.download = ""; document.body.appendChild(a); a.click(); a.remove();
    }, 400);
  });
})();
