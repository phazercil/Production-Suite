// Pending requests: tick several requests, then one status (and note) for all of them. This only shows the bar and
// the count; the server changes each request and says what happened (maintenance/views.py _bulk_status).
(function () {
  "use strict";
  var bar = document.getElementById("mt-bulk");
  if (!bar) return;
  function picks() { return Array.prototype.slice.call(document.querySelectorAll("[data-mt-pick]")); }
  function show() {
    var n = picks().filter(function (c) { return c.checked; }).length;
    bar.hidden = !n;
    bar.querySelector("[data-mt-n]").textContent = n + " selected";
    picks().forEach(function (c) { var row = c.closest("tr.wo-row, .mt-req"); if (row) row.classList.toggle("picked", c.checked); });
  }
  document.addEventListener("change", function (e) { if (e.target.matches && e.target.matches("[data-mt-pick]")) show(); });
  bar.querySelector("[data-mt-none]").addEventListener("click", function () { picks().forEach(function (c) { c.checked = false; }); show(); });
  bar.addEventListener("submit", function (e) {
    var sel = bar.querySelector('select[name="status"]');
    if (sel.value === "Cancelled" && !window.confirm("Cancel the selected requests as entered by mistake? They drop out of every list and report (Completed › Show: Cancelled puts one back).")) e.preventDefault();
  });
  show();
})();
