// Help tips (D87): hover over, or tab to, anything with data-help and a short note says what
// it is and how to use it. The words come from the server (app/web/help.py); this file only
// shows them. Progressive enhancement: without it, nothing is lost but the tips.
(function () {
  "use strict";
  const STORE = "ui_help_tips";
  const HOVER_DELAY = 450;   // long enough that moving the pointer across a page shows nothing
  const GAP = 8;

  const isOff = () => {
    try { return localStorage.getItem(STORE) === "off"; } catch { return false; }
  };
  const setOff = (off) => {
    try {
      if (off) localStorage.setItem(STORE, "off"); else localStorage.removeItem(STORE);
    } catch { /* private window: the choice lasts for this page only */ }
    document.documentElement.toggleAttribute("data-help-off", off);
  };
  let sessionOff = isOff();
  document.documentElement.toggleAttribute("data-help-off", sessionOff);

  const tip = document.createElement("div");
  tip.id = "help-tip";
  tip.className = "help-tip";
  tip.setAttribute("role", "tooltip");
  tip.hidden = true;
  // Row menus and the customer preview open in the browser's top layer, above everything in the
  // page; as a popover itself the tip joins that layer, last opened on top, so it shows above them.
  const layered = typeof tip.showPopover === "function";
  if (layered) tip.popover = "manual";
  const tipTitle = document.createElement("strong");
  tipTitle.className = "help-tip-title";
  const tipBody = document.createElement("span");
  tipBody.className = "help-tip-body";
  tip.append(tipTitle, tipBody);

  let current = null;     // the element whose tip is showing
  let described = null;   // the control given aria-describedby while it shows
  let timer = 0;
  let quieted = [];       // native title tooltips inside the target, set aside while ours shows

  // The control a screen reader should hear the tip with: the target itself, or the field in it.
  const controlOf = (target) => target.matches("input, select, textarea, button, a[href], summary, [tabindex]")
    ? target
    : target.querySelector("input:not([type=hidden]), select, textarea, button, a[href], summary");

  // Collapsed, the sidebar already names each icon beside it (app.js), so it keeps that job.
  const suppressed = (target) => !!target.closest(".is-collapsed #sidebar");

  function place(target) {
    const r = target.getBoundingClientRect();
    const w = tip.offsetWidth;
    const h = tip.offsetHeight;
    const vw = document.documentElement.clientWidth;
    const vh = window.innerHeight;
    const want = target.dataset.helpPlace;
    let left;
    let top;
    let side;
    if (want === "right" && r.right + GAP + w <= vw - GAP) {
      left = r.right + GAP;
      top = Math.min(Math.max(GAP, r.top + r.height / 2 - h / 2), vh - h - GAP);
      side = "right";
    } else {
      left = Math.min(Math.max(GAP, r.left + r.width / 2 - w / 2), vw - w - GAP);
      const below = r.bottom + GAP;
      const above = r.top - GAP - h;
      const roomBelow = below + h <= vh - GAP;
      const roomAbove = above >= GAP;
      side = want === "top" ? (roomAbove || !roomBelow ? "top" : "bottom")
        : (roomBelow || !roomAbove ? "bottom" : "top");
      top = side === "top" ? Math.max(GAP, above) : Math.min(below, vh - h - GAP);
    }
    tip.style.left = Math.round(left) + "px";
    tip.style.top = Math.round(top) + "px";
    tip.dataset.side = side;
  }

  function show(target) {
    clearTimeout(timer);
    if (sessionOff || !target || suppressed(target) || !target.isConnected) return;
    if (current === target && !tip.hidden) return;
    hide();
    const body = target.dataset.help;
    if (!body) return;
    if (!tip.isConnected) document.body.append(tip);
    tipTitle.textContent = target.dataset.helpTitle || "";
    tipTitle.hidden = !tipTitle.textContent;
    tipBody.textContent = body;
    tip.hidden = false;
    tip.classList.remove("is-shown");
    if (layered) {
      if (tip.matches(":popover-open")) tip.hidePopover();
      tip.showPopover();  // again each time, so it lands above a dialog opened since
    }
    place(target);
    tip.classList.add("is-shown");
    current = target;
    quieted = [target, ...target.querySelectorAll("[title]")].filter((el) => el.hasAttribute("title"));
    quieted.forEach((el) => { el.dataset.helpNativeTitle = el.getAttribute("title"); el.removeAttribute("title"); });
    const control = controlOf(target);
    if (control) {
      const ids = (control.getAttribute("aria-describedby") || "").split(/\s+/).filter(Boolean);
      if (!ids.includes(tip.id)) {
        control.setAttribute("aria-describedby", ids.concat(tip.id).join(" "));
        described = control;
      }
    }
  }

  function hide() {
    clearTimeout(timer);
    if (described) {
      const ids = (described.getAttribute("aria-describedby") || "").split(/\s+/)
        .filter((id) => id && id !== tip.id);
      if (ids.length) described.setAttribute("aria-describedby", ids.join(" "));
      else described.removeAttribute("aria-describedby");
      described = null;
    }
    quieted.forEach((el) => {
      if (el.dataset.helpNativeTitle !== undefined) el.setAttribute("title", el.dataset.helpNativeTitle);
      delete el.dataset.helpNativeTitle;
    });
    quieted = [];
    if (layered && tip.matches(":popover-open")) tip.hidePopover();
    tip.hidden = true;
    tip.classList.remove("is-shown");
    current = null;
  }

  const targetOf = (node) => (node instanceof Element ? node.closest("[data-help]") : null);

  // Pointer: a short pause before showing; moving between tipped things swaps at once.
  document.addEventListener("mouseover", (event) => {
    if (pointer.type !== "mouse" && pointer.type && event.timeStamp - pointer.at < 800) return;  // a tap, not a hover
    const target = targetOf(event.target);
    if (target === current) { clearTimeout(timer); return; }
    clearTimeout(timer);
    if (!target) { timer = setTimeout(hide, 120); return; }
    timer = setTimeout(() => show(target), current ? 0 : HOVER_DELAY);
  });
  document.documentElement.addEventListener("mouseleave", () => { timer = setTimeout(hide, 120); });

  // Keyboard: the tip follows focus, so tabbing through a form explains each field. Focus that
  // a mouse click caused shows nothing (hovering already did); a tap into a field on a phone,
  // where there is no hover, shows that field's tip.
  let pointer = { at: 0, type: "" };
  document.addEventListener("pointerdown", (event) => { pointer = { at: event.timeStamp, type: event.pointerType }; }, true);
  document.addEventListener("focusin", (event) => {
    const target = targetOf(event.target);
    if (!target) { if (current) hide(); return; }
    if (event.timeStamp - pointer.at < 800) {
      const typing = event.target instanceof Element && event.target.matches("input:not([type=checkbox]):not([type=radio]), textarea, select");
      if (pointer.type === "mouse" || !typing) return;
    }
    show(target);
  });
  document.addEventListener("focusout", (event) => {
    if (current && !current.contains(event.relatedTarget)) hide();
  });

  // Get out of the way: on a click, while typing, on Escape, and when the page moves.
  document.addEventListener("pointerdown", () => { if (current) hide(); }, true);
  document.addEventListener("input", hide, true);
  document.addEventListener("keydown", (event) => { if (event.key === "Escape" && current) hide(); });
  window.addEventListener("scroll", () => { if (current) hide(); }, { passive: true, capture: true });
  window.addEventListener("resize", () => { if (current) hide(); });

  // A plain label (a heading, a figure, a badge) has no focus and no hover on a touch screen,
  // so its tip gets a small "About ..." button (D106): a visible "i" on touch screens, and on
  // a desktop one that shows only when Tab reaches it. Buttons, links and fields with a tip
  // need none: they open it themselves.
  const ACTIVE = "a[href], button, input, select, textarea, summary, label, [tabindex]";
  document.querySelectorAll("[data-help]").forEach((target) => {
    if (target.matches(ACTIVE) || target.querySelector(ACTIVE) || target.closest("a[href], button, summary, label")) return;
    const dot = document.createElement("button");
    dot.type = "button";
    dot.className = "help-dot";
    dot.textContent = "i";
    dot.setAttribute("aria-label", "About " + (target.dataset.helpTitle || "this").toLowerCase());
    dot.addEventListener("click", (event) => {
      event.preventDefault();
      event.stopPropagation();
      if (current === target && !tip.hidden) hide(); else show(target);
    });
    target.append(dot);
  });

  // The switch in the account menu turns tips off (and on) for this browser.
  const label = (button) => {
    const text = button.querySelector("[data-help-toggle-label]") || button;
    text.textContent = sessionOff ? "Turn on help tips" : "Turn off help tips";
    button.setAttribute("aria-pressed", String(!sessionOff));
  };
  document.querySelectorAll("[data-help-toggle]").forEach((button) => {
    button.hidden = false;
    label(button);
    button.addEventListener("click", () => {
      sessionOff = !sessionOff;
      setOff(sessionOff);
      hide();
      document.querySelectorAll("[data-help-toggle]").forEach(label);
    });
  });
})();
