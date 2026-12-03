/* LittleYears page behaviour. Progressive enhancement only: every page
 * works without it. */
(function () {
  "use strict";

  function pad(n) {
    return n < 10 ? "0" + n : String(n);
  }

  function formatElapsed(ms) {
    var total = Math.max(0, Math.floor(ms / 1000));
    var h = Math.floor(total / 3600);
    var m = Math.floor((total % 3600) / 60);
    var s = total % 60;
    return (h ? h + ":" + pad(m) : String(m)) + ":" + pad(s);
  }

  function updateElapsed() {
    var now = Date.now();
    document.querySelectorAll("[data-ly-elapsed-since]").forEach(function (el) {
      var start = Date.parse(el.getAttribute("data-ly-elapsed-since"));
      if (!isNaN(start)) {
        el.textContent = formatElapsed(now - start);
      }
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    if (document.querySelector("[data-ly-elapsed-since]")) {
      updateElapsed();
      window.setInterval(updateElapsed, 1000);
    }
  });

  window.LittleYears = window.LittleYears || {};
  window.LittleYears.formatElapsed = formatElapsed;
})();
