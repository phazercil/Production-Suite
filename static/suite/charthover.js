/* Charts built on the server (suite/svg.py): hover over the speed line to see the reading under the mouse.
   The server sends every reading's place, height and text in data-hover; this only finds the nearest one and shows
   it. Works with a finger too. When a screen redraws the chart under a still mouse, the reading comes back on the new one. */
(function () {
  "use strict";
  var cache = new WeakMap();
  function pts(plot) {
    var c = cache.get(plot);
    if (!c) { try { c = JSON.parse(plot.getAttribute("data-hover")) || []; } catch (e) { c = []; } cache.set(plot, c); }
    return c;
  }
  function parts(plot) {
    var g = plot.querySelector(".c-hov");
    if (!g) {
      g = document.createElement("div"); g.className = "c-hov";
      g.innerHTML = '<i class="c-hline"></i><i class="c-hdot"></i><span class="c-htip"></span>';
      plot.appendChild(g);
    }
    return g;
  }
  function hide(plot) { var g = plot && plot.querySelector(".c-hov"); if (g) g.hidden = true; }
  var last = null, at = null;
  function move(e) {
    at = { x: e.clientX, y: e.clientY };
    var plot = e.target.closest && e.target.closest(".chartbox .plot[data-hover]");
    if (plot !== last) { hide(last); last = plot; }
    if (!plot) return;
    var r = plot.getBoundingClientRect(); if (!r.width) return;
    var x = (e.clientX - r.left) / r.width * 100, P = pts(plot), best = null, bd = Infinity;
    for (var i = 0; i < P.length; i++) { var d = Math.abs(P[i][0] - x); if (d < bd) { bd = d; best = P[i]; } }
    var gap = parseFloat(plot.getAttribute("data-gap")) || 1;
    if (!best || bd > gap) { hide(plot); return; }
    var g = parts(plot); g.hidden = false;
    g.style.setProperty("--x", best[0] + "%"); g.style.setProperty("--y", best[1] + "%");
    var tip = g.querySelector(".c-htip"); tip.textContent = best[2];
    tip.classList.toggle("r", best[0] > 75);   // near the right edge: on the left of the line
    tip.classList.toggle("b", best[1] < 30);   // near the top: under the dot
  }
  document.addEventListener("pointermove", move, { passive: true });
  document.addEventListener("pointerdown", move, { passive: true });
  // the mouse left the window (pointerleave never reaches document; a lifted finger keeps its reading)
  document.addEventListener("pointerout", function (e) { if (!e.relatedTarget && e.pointerType !== "touch") { hide(last); last = null; at = null; } });
  // the kiosk redraws the chart every so often (htmx): show the reading again where the mouse still is
  document.addEventListener("htmx:afterSettle", function () {
    if (!at || !last || document.contains(last)) return;
    var el = document.elementFromPoint(at.x, at.y); last = null;
    if (el) move({ target: el, clientX: at.x, clientY: at.y });
  });
})();
