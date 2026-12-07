// Maintenance › Assets: display only. The server decides everything shown (maintenance/assets.py); htmx swaps the
// detail panel, the explorer or the Add / Edit form in. This marks the asset picked and opens / closes the side panel.
(function () {
  "use strict";
  var dlg = document.getElementById("mt-dialog");
  document.body.addEventListener("htmx:afterSwap", function (e) {
    var t = e.detail.target;
    if (t.id === "mt-dialog-body" && dlg && !dlg.open) dlg.showModal();
    if (t.id === "mt-detail") {
      var d = t.querySelector("[data-asset]"), id = d ? d.getAttribute("data-asset") : "";
      document.querySelectorAll("[data-node]").forEach(function (n) {
        if (n.getAttribute("data-node") === id) n.setAttribute("aria-current", "true"); else n.removeAttribute("aria-current");
      });
      var keep = document.querySelector("[data-mt-sel]");
      if (keep) keep.value = id;
      t.scrollTop = 0;
    }
  });
  document.addEventListener("click", function (e) {
    if (!dlg) return;
    if (e.target.closest("[data-mt-close]") || e.target === dlg) dlg.close();   // Close, Cancel, or a tap beside the panel
  });
  document.body.addEventListener("htmx:responseError", function (e) {
    if (e.detail.target && e.detail.target.id === "mt-dialog-body") window.alert(e.detail.xhr.responseText || "That didn't load. Try again.");
  });
})();
