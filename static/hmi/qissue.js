// Submit quality issue: the 3D model (the viewer in pick mode) says which feature was tapped and where; this only
// puts that into the form (the feature list and the hidden point), the server checks and keeps it.
(function () {
  "use strict";
  window.addEventListener("message", function (e) {
    if (e.origin !== location.origin || !e.data || e.data.type !== "fv-pick") return;
    var form = document.querySelector("form[data-qissue]");
    if (!form) return;
    var sel = form.querySelector("select[name=feature]"), pt = form.querySelector("input[name=point]"), note = form.querySelector("[data-qi-picked]");
    if (sel && Array.prototype.some.call(sel.options, function (o) { return o.value === e.data.feature; })) sel.value = e.data.feature;
    if (pt) pt.value = (e.data.point || []).join(",");
    if (note) note.textContent = "Picked: " + e.data.feature + ". Tap again to change it.";
  });
})();
