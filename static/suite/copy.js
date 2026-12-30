// "Copy" buttons ([data-copy="#id"]): copy the text the server put on the page (plain http pages have no clipboard API, so fall back).
(function () {
  "use strict";
  document.addEventListener("click", e => {
    const b = e.target.closest && e.target.closest("[data-copy]");
    if (!b || !/^#[\w-]+$/.test(b.dataset.copy)) return;
    const el = document.querySelector(b.dataset.copy); if (!el) return;
    const text = el.value !== undefined && el.tagName !== "PRE" ? el.value : el.textContent, was = b.textContent;
    const done = ok => { b.textContent = ok ? "Copied" : "Select the text and copy it"; setTimeout(() => { b.textContent = was; }, 2000); };
    if (navigator.clipboard && window.isSecureContext) { navigator.clipboard.writeText(text).then(() => done(true), () => done(legacyCopy(text))); }
    else done(legacyCopy(text));
  });
  function legacyCopy(text) {
    const ta = document.createElement("textarea"); ta.value = text; ta.setAttribute("readonly", "");
    ta.style.cssText = "position:fixed;top:0;left:0;width:1px;height:1px;opacity:0";
    document.body.appendChild(ta); ta.select(); ta.setSelectionRange(0, text.length);
    let ok = false; try { ok = document.execCommand("copy"); } catch (x) { ok = false; }
    ta.remove(); return ok;
  }
})();
