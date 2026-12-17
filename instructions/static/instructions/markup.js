// Work instruction editor: mark up a photo (arrows, circles, boxes) before it goes on a step. The marked-up picture is
// added to the step as a new photo when the draft is saved (the same as Add photo / video); the original is kept and
// unticked on that step. Drawing only: nothing here decides anything about the instruction.
(function () {
  "use strict";
  var MAX = 1600;   // pixels across at most, like the photos the suite keeps

  function open(btn) {
    var row = btn.closest("[data-wi-row]");
    var files = row && row.querySelector("[data-wi-files]");
    if (!files) return;
    var dlg = document.createElement("dialog");
    dlg.className = "wi-markup";
    dlg.innerHTML = '<div class="wi-mk-bar" role="toolbar" aria-label="Mark up">' +
      '<button type="button" class="btn sm" data-tool="arrow" aria-pressed="true">↗ Arrow</button>' +
      '<button type="button" class="btn sm" data-tool="circle" aria-pressed="false">◯ Circle</button>' +
      '<button type="button" class="btn sm" data-tool="box" aria-pressed="false">▭ Box</button>' +
      '<span class="wi-mk-sep"></span>' +
      '<button type="button" class="btn sm wi-mk-col" data-col="#e0262b" aria-pressed="true" title="Red"><i style="background:#e0262b"></i>Red</button>' +
      '<button type="button" class="btn sm wi-mk-col" data-col="#f2c200" aria-pressed="false" title="Yellow"><i style="background:#f2c200"></i>Yellow</button>' +
      '<span class="wi-mk-sep"></span>' +
      '<button type="button" class="btn ghost sm" data-undo>Undo</button>' +
      '<span style="flex:1"></span>' +
      '<button type="button" class="btn ghost sm" data-cancel>Cancel</button>' +
      '<button type="button" class="btn go sm" data-save>Use marked-up photo</button></div>' +
      '<p class="note">Drag on the photo to draw. The marked-up copy is added to this step when you save the draft; the original stays in the instruction\'s photos.</p>' +
      '<div class="wi-mk-stage"><canvas></canvas></div>';
    document.body.appendChild(dlg);
    var cv = dlg.querySelector("canvas"), cx = cv.getContext("2d");
    var img = new Image(), marks = [], cur = null, tool = "arrow", col = "#e0262b";
    img.onload = function () {
      var k = Math.min(1, MAX / img.naturalWidth);
      cv.width = Math.round(img.naturalWidth * k);
      cv.height = Math.round(img.naturalHeight * k);
      draw();
    };
    img.src = btn.dataset.wiMarkup;

    function shape(m) {
      var w = Math.max(4, cv.width / 160);
      cx.strokeStyle = cx.fillStyle = m.col;
      cx.lineWidth = w;
      cx.lineCap = cx.lineJoin = "round";
      cx.beginPath();
      if (m.tool === "box") {
        cx.strokeRect(Math.min(m.x0, m.x1), Math.min(m.y0, m.y1), Math.abs(m.x1 - m.x0), Math.abs(m.y1 - m.y0));
      } else if (m.tool === "circle") {
        cx.ellipse((m.x0 + m.x1) / 2, (m.y0 + m.y1) / 2, Math.abs(m.x1 - m.x0) / 2, Math.abs(m.y1 - m.y0) / 2, 0, 0, Math.PI * 2);
        cx.stroke();
      } else {
        var a = Math.atan2(m.y1 - m.y0, m.x1 - m.x0), h = w * 4.5;
        cx.moveTo(m.x0, m.y0); cx.lineTo(m.x1, m.y1); cx.stroke();
        cx.beginPath();
        cx.moveTo(m.x1, m.y1);
        cx.lineTo(m.x1 - h * Math.cos(a - 0.45), m.y1 - h * Math.sin(a - 0.45));
        cx.lineTo(m.x1 - h * Math.cos(a + 0.45), m.y1 - h * Math.sin(a + 0.45));
        cx.closePath(); cx.fill();
      }
    }
    function draw() {
      cx.drawImage(img, 0, 0, cv.width, cv.height);
      marks.forEach(shape);
      if (cur) shape(cur);
    }
    function at(e) {
      var r = cv.getBoundingClientRect();
      return [(e.clientX - r.left) * cv.width / r.width, (e.clientY - r.top) * cv.height / r.height];
    }
    cv.addEventListener("pointerdown", function (e) {
      var p = at(e);
      cur = { tool: tool, col: col, x0: p[0], y0: p[1], x1: p[0], y1: p[1] };
      cv.setPointerCapture(e.pointerId);
    });
    cv.addEventListener("pointermove", function (e) {
      if (!cur) return;
      var p = at(e); cur.x1 = p[0]; cur.y1 = p[1]; draw();
    });
    cv.addEventListener("pointerup", function () {
      if (cur && Math.hypot(cur.x1 - cur.x0, cur.y1 - cur.y0) > 6) marks.push(cur);
      cur = null; draw();
    });
    function close() { dlg.close(); dlg.remove(); }
    dlg.addEventListener("click", function (e) {
      var b = e.target.closest("button");
      if (!b) return;
      if (b.dataset.tool) {
        tool = b.dataset.tool;
        dlg.querySelectorAll("[data-tool]").forEach(function (t) { t.setAttribute("aria-pressed", String(t === b)); });
      } else if (b.dataset.col) {
        col = b.dataset.col;
        dlg.querySelectorAll("[data-col]").forEach(function (t) { t.setAttribute("aria-pressed", String(t === b)); });
      } else if (b.hasAttribute("data-undo")) {
        marks.pop(); draw();
      } else if (b.hasAttribute("data-cancel")) {
        close();
      } else if (b.hasAttribute("data-save")) {
        cv.toBlob(function (blob) {
          var name = "marked-up " + (btn.dataset.name || "photo").replace(/\.[a-z0-9]+$/i, "") + ".png";
          var dt = new DataTransfer();
          Array.prototype.forEach.call(files.files, function (f) { dt.items.add(f); });
          dt.items.add(new File([blob], name, { type: "image/png" }));
          files.files = dt.files;
          files.dispatchEvent(new Event("change", { bubbles: true }));   // shows it under the step and marks the draft changed
          var orig = btn.closest(".wi-pm-wrap") && btn.closest(".wi-pm-wrap").querySelector("[data-wi-media]");
          if (orig && orig.checked) { orig.checked = false; orig.dispatchEvent(new Event("change", { bubbles: true })); }
          close();
        }, "image/png");
      }
    });
    dlg.addEventListener("cancel", function (e) { e.preventDefault(); close(); });
    dlg.showModal();
  }

  document.addEventListener("click", function (e) {
    var b = e.target.closest && e.target.closest("[data-wi-markup]");
    if (b) { e.preventDefault(); open(b); }
  });
})();
