// Progressive enhancement only: every page works without this file.
(function () {
  "use strict";
  document.documentElement.classList.add("js");

  // Menus: one open at a time; close on outside click or Escape.
  const menus = () => document.querySelectorAll("details.menu[open]");
  document.addEventListener("click", (event) => {
    menus().forEach((menu) => {
      if (!menu.contains(event.target)) menu.removeAttribute("open");
    });
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    menus().forEach((menu) => {
      menu.removeAttribute("open");
      menu.querySelector("summary")?.focus();
    });
  });
  document.addEventListener("toggle", (event) => {
    const opened = event.target;
    if (!(opened instanceof HTMLDetailsElement) || !opened.open || !opened.classList.contains("menu")) return;
    menus().forEach((menu) => { if (menu !== opened) menu.removeAttribute("open"); });
  }, true);

  // Popover row menus: open beside their button, flipping up when there is no room below.
  document.addEventListener("toggle", (event) => {
    const panel = event.target;
    if (!(panel instanceof HTMLElement) || !panel.matches(".menu-panel[popover]") || event.newState !== "open") return;
    const button = document.querySelector('[popovertarget="' + panel.id + '"]');
    if (!button) return;
    const b = button.getBoundingClientRect();
    const gap = 8;
    const width = panel.offsetWidth;
    const height = panel.offsetHeight;
    const left = Math.min(Math.max(gap, b.right - width), window.innerWidth - width - gap);
    const below = b.bottom + gap;
    const top = below + height > window.innerHeight - gap && b.top - gap - height > gap ? b.top - gap - height : below;
    panel.style.left = left + "px";
    panel.style.top = Math.max(gap, top) + "px";
  }, true);
  // A fixed menu would drift from its button while the page scrolls, so close it instead.
  window.addEventListener("scroll", () => {
    document.querySelectorAll(".menu-panel[popover]:popover-open").forEach((m) => m.hidePopover());
  }, { passive: true });

  let sbTip = null;
  function hideTip() {
    sbTip?.remove();
    sbTip = null;
  }
  function showTip(item) {
    hideTip();
    if (!item || !shell?.classList.contains("is-collapsed") || window.innerWidth < 900) return;
    const label = item.querySelector(".sb-label")?.textContent.trim();
    if (!label) return;
    const count = item.querySelector(".navcount")?.textContent.trim();
    sbTip = document.createElement("div");
    sbTip.className = "sb-tip";
    sbTip.setAttribute("aria-hidden", "true");  // the label is already the item's name
    sbTip.textContent = count ? `${label} (${count} waiting)` : label;
    document.body.append(sbTip);
    const r = item.getBoundingClientRect();
    sbTip.style.left = r.right + 8 + "px";
    sbTip.style.top = r.top + r.height / 2 - sbTip.offsetHeight / 2 + "px";
  }

  // Sidebar: collapse to icons on wide screens (remembered in a cookie the server reads, so
  // the next page renders collapsed without a flash); a drawer on narrow ones.
  const shell = document.querySelector("[data-shell]");
  if (shell) {
    const sidebar = document.getElementById("sidebar");
    const scrim = shell.querySelector("[data-drawer-close]");
    const opener = shell.querySelector("[data-drawer-open]");
    shell.querySelector("[data-sidebar-toggle]")?.addEventListener("click", (event) => {
      const collapsed = shell.classList.toggle("is-collapsed");
      document.cookie = "ui_sidebar=" + (collapsed ? "collapsed" : "open") + "; path=/; max-age=31536000; SameSite=Lax";
      event.currentTarget.setAttribute("aria-expanded", String(!collapsed));
      const label = event.currentTarget.querySelector("[data-collapse-label]");
      if (label) label.textContent = collapsed ? "Expand sidebar" : "Collapse sidebar";
      hideTip();
      // Collapsed, every item shows as an icon, so groups stay open.
      if (collapsed) shell.querySelectorAll(".sb-group").forEach((g) => { g.open = true; });
    });
    const setDrawer = (open) => {
      shell.classList.toggle("drawer-open", open);
      scrim.hidden = !open;
      opener?.setAttribute("aria-expanded", String(open));
      if (open) sidebar.querySelector("a, button")?.focus();
      else opener?.focus();
    };
    opener?.addEventListener("click", () => setDrawer(true));
    scrim?.addEventListener("click", () => setDrawer(false));
    document.addEventListener("keydown", (event) => {
      if (!shell.classList.contains("drawer-open")) return;
      if (event.key === "Escape") { setDrawer(false); return; }
      if (event.key !== "Tab") return;
      // Keep focus inside the open drawer.
      const items = Array.from(sidebar.querySelectorAll("a[href], button, summary"))
        .filter((el) => el.offsetParent !== null);
      if (!items.length) return;
      const first = items[0];
      const last = items[items.length - 1];
      if (event.shiftKey && document.activeElement === first) { last.focus(); event.preventDefault(); }
      else if (!event.shiftKey && document.activeElement === last) { first.focus(); event.preventDefault(); }
    });
    window.matchMedia("(min-width: 900px)").addEventListener("change", (m) => { if (m.matches) setDrawer(false); });

    // Collapsed, each icon shows its name (and the Review count) beside it on hover and focus.
    sidebar.addEventListener("mouseover", (event) => showTip(event.target.closest(".sb-item, .brand")));
    sidebar.addEventListener("focusin", (event) => showTip(event.target.closest(".sb-item, .brand")));
    sidebar.addEventListener("mouseout", hideTip);
    sidebar.addEventListener("focusout", hideTip);
    sidebar.addEventListener("scroll", hideTip, { passive: true });
  }

  // Confirmation in a styled dialog (window.confirm where <dialog> is missing). The question
  // comes from data-confirm on the form or data-confirm-form on the button, as before.
  // The OK button says what happens (D106): data-confirm-ok, else the button's own words.
  const ask = (question, danger, okLabel) => new Promise((resolve) => {
    if (typeof HTMLDialogElement !== "function") { resolve(window.confirm(question)); return; }
    const dialog = document.createElement("dialog");
    dialog.className = "confirm-dialog";
    const text = document.createElement("p");
    text.id = "confirm-question-" + Date.now();
    text.textContent = question;
    dialog.setAttribute("aria-labelledby", text.id);
    const actions = document.createElement("div");
    actions.className = "confirm-actions";
    const cancel = document.createElement("button");
    cancel.type = "button";
    cancel.className = "btn secondary";
    cancel.textContent = "Cancel";
    const ok = document.createElement("button");
    ok.type = "button";
    ok.className = danger ? "btn danger" : "btn";
    ok.textContent = okLabel || "Continue";
    actions.append(cancel, ok);
    dialog.append(text, actions);
    document.body.append(dialog);
    const done = (answer) => { dialog.close(); dialog.remove(); resolve(answer); };
    cancel.addEventListener("click", () => done(false));
    ok.addEventListener("click", () => done(true));
    dialog.addEventListener("cancel", (e) => { e.preventDefault(); done(false); });
    dialog.showModal();
    (danger ? cancel : ok).focus();  // a destructive action never confirms on a stray Enter
  });
  const confirmed = new WeakSet();

  // Forms: ask before hard-to-undo actions, never submit twice, show that work started.
  document.addEventListener("submit", (event) => {
    const form = event.target;
    if (form.dataset.submitting) {
      event.preventDefault();
      return;
    }
    const question = form.getAttribute("data-confirm") || event.submitter?.getAttribute("data-confirm-form");
    if (question && !confirmed.has(form)) {
      event.preventDefault();
      const submitter = event.submitter;
      const danger = (submitter || form.querySelector("button")).classList.contains("danger") ||
        (submitter || form.querySelector("button")).classList.contains("danger-text");
      const button = submitter || form.querySelector("button");
      const okLabel = form.getAttribute("data-confirm-ok") || button?.getAttribute("data-confirm-ok") ||
        (button?.textContent || "").trim().replace(/\s+/g, " ").slice(0, 40);
      ask(question, danger, okLabel).then((yes) => {
        if (!yes) return;
        confirmed.add(form);
        form.requestSubmit(submitter || undefined);
      });
      return;
    }
    confirmed.delete(form);
    if (form.method.toLowerCase() === "post") {
      form.dataset.submitting = "1";
      form.setAttribute("aria-busy", "true");
    }
    const button = event.submitter || form.querySelector("button[type=submit], button:not([type])");
    if (button && form.hasAttribute("data-busy")) {
      button.classList.add("is-busy");
      button.setAttribute("aria-disabled", "true");
      button.textContent = form.getAttribute("data-busy");
    }
  });
  // Back/forward cache restores a page mid-submit; make its forms usable again.
  window.addEventListener("pageshow", () => {
    document.querySelectorAll("form[data-submitting]").forEach((form) => {
      delete form.dataset.submitting;
      form.removeAttribute("aria-busy");
    });
  });

  // An error on load takes focus, so keyboard and screen reader users meet it first.
  const firstError = document.querySelector(".notice.error");
  if (firstError) {
    firstError.setAttribute("tabindex", "-1");
    firstError.focus({ preventScroll: false });
  }

  // Rupees with Indian digit grouping, as the server writes them (app/fmt.py).
  const rupees = (v) => new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR" }).format(Number(v) || 0);

  // Live research progress on a list page, without reloading what the user is doing.
  const live = document.querySelector("[data-progress-url]");
  if (live) {
    const bar = live.querySelector("[data-progress-bar]");
    const text = live.querySelector("[data-progress-text]");
    const banner = live.querySelector("[data-progress-new]");
    const bannerText = live.querySelector("[data-progress-new-text]");
    const startFinished = Number(live.getAttribute("data-finished") || 0);
    live.querySelector("[data-progress-reload]")?.addEventListener("click", () => window.location.reload());
    // What research is doing right now: the new line slides in only when the stage really
    // changes (D74), never on a timer of its own.
    const nowLine = live.querySelector("[data-progress-now]");
    const calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const showNow = (p) => {
      if (!nowLine) return;
      if (p.status !== "running") { nowLine.hidden = true; bar?.classList.remove("is-running"); return; }
      const stage = p.now ? p.now.stage : "Starting the next customer";
      const name = p.now ? p.now.name : "";
      const current = nowLine.querySelector(".run-now-line:not(.leaving)");
      if (current && current.dataset.key === stage + "|" + name) return;
      const next = document.createElement("span");
      next.className = "run-now-line";
      next.dataset.key = stage + "|" + name;
      const b = document.createElement("b");
      b.textContent = stage;
      next.append(b);
      if (name) {
        const n = document.createElement("span");
        n.className = "run-now-name";
        n.textContent = name;
        next.append(n);
      }
      if (calm || !current) { nowLine.replaceChildren(next); return; }
      current.classList.add("leaving");
      next.classList.add("entering");
      nowLine.append(next);
      void next.offsetWidth;  // apply the start state before animating out of it (no frame needed)
      next.classList.remove("entering");
      setTimeout(() => current.remove(), 320);
    };
    const first = nowLine?.querySelector(".run-now-line");
    if (first) first.dataset.key = first.querySelector("b")?.textContent + "|" + (first.querySelector(".run-now-name")?.textContent || "");
    let timer = null;
    const poll = async () => {
      if (document.hidden) return;
      try {
        const response = await fetch(live.getAttribute("data-progress-url"), { headers: { Accept: "application/json" } });
        if (!response.ok) return;
        const p = await response.json();
        if (bar && p.total) {
          const ready = bar.querySelector('[data-seg="ready"]');
          const review = bar.querySelector('[data-seg="review"]');
          if (ready && review) {
            ready.style.width = ((100 * p.ready) / p.total).toFixed(1) + "%";
            review.style.width = ((100 * p.review) / p.total).toFixed(1) + "%";
          } else {
            bar.firstElementChild.style.width = Math.round((100 * p.finished) / p.total) + "%";
          }
          bar.setAttribute("aria-valuenow", p.finished);
          bar.setAttribute("aria-valuemax", p.total);
        }
        const set = (selector, value) => { const el = live.querySelector(selector); if (el) el.textContent = value; };
        set("[data-progress-count]", p.finished);
        set("[data-progress-spent]", rupees(p.spent));
        set('[data-count="ready"]', p.ready);
        set('[data-count="review"]', p.review);
        set('[data-count="todo"]', p.total - p.finished);
        if (text) text.textContent = p.finished + " of " + p.total + " customers researched · " + rupees(p.spent) + " spent";
        showNow(p);
        const fresh = p.finished - startFinished;
        if (banner && (fresh > 0 || p.status !== "running")) {
          const stopped = { done: "Research finished.", paused: "Research paused.", cancelled: "Research cancelled." };
          bannerText.textContent = p.status !== "running"
            ? (stopped[p.status] || "Research stopped.")
            : fresh + " more customer" + (fresh === 1 ? " is" : "s are") + " done.";
          banner.hidden = false;
        }
        if (p.status !== "running") clearInterval(timer);
      } catch (_) { /* offline for a moment; try again next tick */ }
    };
    timer = setInterval(poll, 8000);
  }

  // Upload drop zone: choosing or dropping a file uploads it straight away.
  document.querySelectorAll("[data-dropzone]").forEach((zone) => {
    const input = zone.querySelector("input[type=file]");
    const form = zone.closest("form");
    const label = zone.querySelector("[data-dropzone-label]");
    const send = () => {
      if (!input.files.length) return;
      zone.classList.add("is-busy");
      if (label) label.textContent = "Uploading " + input.files[0].name + "…";
      form.submit();
    };
    ["dragenter", "dragover"].forEach((type) => zone.addEventListener(type, (e) => {
      e.preventDefault();
      zone.classList.add("is-over");
    }));
    ["dragleave", "drop"].forEach((type) => zone.addEventListener(type, () => zone.classList.remove("is-over")));
    zone.addEventListener("drop", (e) => {
      e.preventDefault();
      if (e.dataTransfer && e.dataTransfer.files.length) {
        input.files = e.dataTransfer.files;
        send();
      }
    });
    input.addEventListener("change", send);
  });

  // Filter a table's rows as you type.
  document.querySelectorAll("[data-filter]").forEach((box) => {
    const table = document.getElementById(box.getAttribute("data-filter"));
    const status = document.querySelector("[data-filter-status='" + box.getAttribute("data-filter") + "']");
    if (!table) return;
    const rows = Array.from(table.tBodies[0].rows);
    const apply = () => {
      const terms = box.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
      let shown = 0;
      rows.forEach((row) => {
        const text = row.textContent.toLowerCase();
        const match = terms.every((t) => text.includes(t));
        row.hidden = !match;
        if (match) shown += 1;
      });
      if (status) status.textContent = terms.length ? shown + " of " + rows.length + " shown" : "";
    };
    box.addEventListener("input", apply);
  });

  // Copy buttons.
  document.querySelectorAll("[data-copy]").forEach((button) => {
    button.addEventListener("click", async () => {
      const source = document.getElementById(button.getAttribute("data-copy"));
      if (!source || !navigator.clipboard) return;
      // A hidden source has no layout, so read its raw text (a <pre> keeps its line breaks).
      const text = source.hidden ? source.textContent : source.innerText;
      await navigator.clipboard.writeText(text.trim());
      const label = button.querySelector("[data-copy-label]");
      const target = label || button;
      const before = target.textContent;
      target.textContent = "Copied";
      setTimeout(() => { target.textContent = before; }, 1600);
    });
  });

  // Briefing tabs (D71). Without JS the sections stay stacked and the tabs are anchors. With
  // it, one panel shows at a time, and any link into the page (#calls, a source [3], #privacy)
  // opens the panel and the accordion row holding its target before scrolling to it.
  const tablist = document.querySelector("[data-tabs]");
  const tabs = tablist ? Array.from(tablist.querySelectorAll('a[href^="#"]')) : [];
  const panels = tabs.map((tab) => document.getElementById(tab.hash.slice(1)));
  const tabsOn = tabs.length > 1 && panels.every(Boolean);
  let shown = null;
  const showPanel = (panel) => {
    shown = panel;
    panels.forEach((p, i) => {
      p.hidden = p !== panel;
      tabs[i].setAttribute("aria-selected", String(p === panel));
      tabs[i].tabIndex = p === panel ? 0 : -1;
    });
    // On a phone the tab strip scrolls sideways: keep the chosen tab in it.
    const tab = tabs[panels.indexOf(panel)];
    const left = tab.offsetLeft;
    if (left < tablist.scrollLeft || left + tab.offsetWidth > tablist.scrollLeft + tablist.clientWidth) {
      tablist.scrollLeft = left - 16;
    }
  };
  if (tabsOn) {
    tablist.setAttribute("role", "tablist");
    tablist.closest(".briefing-main")?.classList.add("tabs-on");
    tabs.forEach((tab, i) => {
      tab.setAttribute("role", "tab");
      tab.setAttribute("aria-controls", panels[i].id);
      panels[i].setAttribute("role", "tabpanel");
      panels[i].setAttribute("aria-labelledby", tab.id);
      tab.addEventListener("click", (event) => {
        event.preventDefault();
        history.pushState(null, "", tab.hash);
        route();
      });
    });
    tablist.addEventListener("keydown", (event) => {
      const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
      if (!step) return;
      const next = tabs[(tabs.indexOf(document.activeElement) + step + tabs.length) % tabs.length];
      next.focus();
      next.click();
    });
  }
  // Scroll only when the target is not already in view, so switching tabs near the top of the
  // page keeps the summary where it is.
  const inView = (el) => {
    const top = el.getBoundingClientRect().top;
    const covered = (tablist && tabsOn ? tablist.getBoundingClientRect().bottom : 0) + 4;
    return top >= covered && top < window.innerHeight * 0.6;
  };
  const route = () => {
    const id = decodeURIComponent(window.location.hash.slice(1));
    const target = id ? document.getElementById(id) : null;
    if (tabsOn) {
      const panel = target ? panels.find((p) => p.contains(target)) : null;
      if (panel || !shown) showPanel(panel || panels[0]);
      else if (!target) showPanel(panels[0]);
    }
    if (!target) return;
    for (let row = target.closest("details"); row; row = row.parentElement.closest("details")) row.open = true;
    if (!inView(target)) requestAnimationFrame(() => target.scrollIntoView({ block: "start" }));
  };
  window.addEventListener("hashchange", route);
  window.addEventListener("popstate", route);
  route();

  // Source preview: hovering or focusing a [n] shows the fact and quote it points to.
  let citePop = null;
  const hideCite = () => {
    if (!citePop) return;
    document.querySelector('[aria-describedby="cite-pop"]')?.removeAttribute("aria-describedby");
    citePop.remove();
    citePop = null;
  };
  const showCite = (link) => {
    const fact = document.getElementById(link.hash.slice(1));
    if (!fact) return;
    hideCite();
    citePop = document.createElement("div");
    citePop.id = "cite-pop";
    citePop.className = "cite-pop";
    citePop.setAttribute("role", "tooltip");
    const add = (cls, text) => {
      if (!text) return;
      const p = document.createElement("p");
      p.className = cls;
      p.textContent = text.replace(/\s+/g, " ").trim();
      citePop.append(p);
    };
    add("claim", fact.querySelector(".line .text")?.textContent);
    const quote = fact.querySelector(".quote");
    if (quote) {
      const from = quote.querySelector("a, span.tiny");
      add("q", Array.from(quote.childNodes).filter((n) => n.nodeType === 3).map((n) => n.textContent).join(" "));
      add("from", from && "From " + from.textContent);
    }
    document.body.append(citePop);
    link.setAttribute("aria-describedby", "cite-pop");
    const r = link.getBoundingClientRect();
    const w = citePop.offsetWidth;
    const h = citePop.offsetHeight;
    const left = Math.min(Math.max(16, r.left + r.width / 2 - w / 2), window.innerWidth - w - 16);
    const below = r.bottom + 8 + h < window.innerHeight;
    citePop.style.left = left + "px";
    citePop.style.top = (below ? r.bottom + 8 : r.top - h - 8) + "px";
  };
  const citeLink = (event) => event.target.closest?.('a.src[href^="#c"]');
  document.addEventListener("mouseover", (event) => { const a = citeLink(event); if (a) showCite(a); });
  document.addEventListener("focusin", (event) => { const a = citeLink(event); if (a) showCite(a); });
  document.addEventListener("mouseout", (event) => { if (citeLink(event)) hideCite(); });
  document.addEventListener("focusout", (event) => { if (citeLink(event)) hideCite(); });
  document.addEventListener("keydown", (event) => { if (event.key === "Escape") hideCite(); });
  window.addEventListener("scroll", hideCite, { passive: true });
  document.addEventListener("click", hideCite);

  // Bulk selection: count what's ticked, show the action bar, select all on the page.
  const bulkBar = document.querySelector("[data-bulk-bar]");
  if (bulkBar) {
    const boxes = () => Array.from(document.querySelectorAll('input[name="customer_ids"][form="bulk-form"]'));
    const counter = bulkBar.querySelector("[data-bulk-count]");
    const all = document.querySelector("[data-pick-all]");
    const update = () => {
      const n = boxes().filter((b) => b.checked).length;
      bulkBar.classList.toggle("is-active", n > 0);
      counter.textContent = n + " selected";
      if (all) {
        all.checked = n > 0 && n === boxes().length;
        all.indeterminate = n > 0 && n < boxes().length;
      }
    };
    document.addEventListener("change", (event) => {
      if (event.target === all) boxes().forEach((b) => { b.checked = all.checked; });
      if (event.target === all || event.target.matches('input[name="customer_ids"]')) update();
    });
    update();
  }

  // Review triage: J/K move between cards, A accepts, R rejects. Each decision returns to
  // the next card (the form's `next` carries its #anchor), so the queue reads like an inbox.
  const triage = document.querySelector("[data-triage]");
  if (triage) {
    const cards = () => Array.from(triage.querySelectorAll("[data-card]"));
    const select = (card) => {
      if (!card) return;
      cards().forEach((c) => c.classList.toggle("is-current", c === card));
      card.focus({ preventScroll: true });
      card.scrollIntoView({ block: "nearest", behavior: "smooth" });
    };
    const current = () => triage.querySelector(".is-current") || cards()[0];
    const fromHash = location.hash && document.getElementById(location.hash.slice(1));
    if (fromHash && fromHash.matches("[data-card]")) select(fromHash);
    document.addEventListener("keydown", (event) => {
      if (keysOff() || event.metaKey || event.ctrlKey || event.altKey) return;
      if (event.target.closest("input, textarea, select, [contenteditable]")) return;
      const key = event.key.toLowerCase();
      // Keep and Reject decide: only from a review card or the page, never from a focused link
      // or button, where the key was meant for something else (D104).
      const onCard = event.target === document.body || event.target.matches("[data-card]");
      if ((key === "a" || key === "r") && !onCard) return;
      const list = cards();
      const at = list.indexOf(current());
      if (key === "j") select(list[Math.min(at + 1, list.length - 1)]);
      else if (key === "k") select(list[Math.max(at - 1, 0)]);
      else if (key === "a" || key === "r") {
        const button = current()?.querySelector('[data-key="' + key + '"]');
        if (!button) return;
        button.form.requestSubmit(button);
      } else return;
      event.preventDefault();
    });
    triage.addEventListener("focusin", (event) => {
      const card = event.target.closest("[data-card]");
      if (card) cards().forEach((c) => c.classList.toggle("is-current", c === card));
    });
  }

  // Sortable tables: a th[data-sort="num"|"text"] gets a button; rows reorder in place.
  document.querySelectorAll("table.data th[data-sort]").forEach((th) => {
    const table = th.closest("table");
    const body = table.tBodies[0];
    if (!body) return;
    const index = Array.from(th.parentElement.children).indexOf(th);
    const button = document.createElement("button");
    button.type = "button";
    button.innerHTML = th.innerHTML + '<svg class="icon" aria-hidden="true"><use href="#i-sort"/></svg>';
    th.textContent = "";
    th.append(button);
    th.setAttribute("aria-sort", "none");
    const value = (row) => {
      const cell = row.cells[index];
      const raw = (cell?.getAttribute("data-value") ?? cell?.textContent ?? "").trim();
      if (th.dataset.sort !== "num") return raw.toLowerCase();
      const n = parseFloat(raw.replace(/[^0-9.\-]/g, ""));
      return Number.isNaN(n) ? -Infinity : n;
    };
    button.addEventListener("click", () => {
      const ascending = th.getAttribute("aria-sort") !== "ascending";
      th.parentElement.querySelectorAll("th[aria-sort]").forEach((h) => h.setAttribute("aria-sort", "none"));
      th.setAttribute("aria-sort", ascending ? "ascending" : "descending");
      const rows = Array.from(body.rows);
      rows.sort((a, b) => {
        const x = value(a);
        const y = value(b);
        return (x < y ? -1 : x > y ? 1 : 0) * (ascending ? 1 : -1);
      });
      body.append(...rows);
    });
  });

  // Single-key shortcuts can be turned off for this browser (D104, WCAG 2.1.4): a stray key or
  // speech input must not save a call or decide a review. The switch is in the account menu.
  const KEYS_OFF = "culet:shortcuts-off";
  const keysOff = () => { try { return window.localStorage.getItem(KEYS_OFF) === "1"; } catch { return false; } };
  const keysLabel = (button) => {
    const text = button.querySelector("[data-keys-toggle-label]") || button;
    text.textContent = keysOff() ? "Turn on keyboard shortcuts" : "Turn off keyboard shortcuts";
    button.setAttribute("aria-pressed", String(!keysOff()));
  };
  document.querySelectorAll("[data-keys-toggle]").forEach((button) => {
    button.hidden = false;
    keysLabel(button);
    button.addEventListener("click", () => {
      try {
        if (keysOff()) window.localStorage.removeItem(KEYS_OFF);
        else window.localStorage.setItem(KEYS_OFF, "1");
      } catch { /* storage blocked: the shortcuts stay as they are */ }
      document.querySelectorAll("[data-keys-toggle]").forEach(keysLabel);
    });
  });

  // Call steps switch in place (D103): all four are on the page, so the contact shown, the
  // outcome picked and the note typed stay for the whole call. The links still work without JS.
  const stepPill = document.querySelector("[data-call-steps]");
  if (stepPill) {
    const panels = Array.from(document.querySelectorAll("[data-step-panel]"));
    const dots = Array.from(stepPill.querySelectorAll("[data-step]"));
    const prev = stepPill.querySelector("[data-key-prev]");
    const next = stepPill.querySelector("[data-key-next]");
    const urlFor = (n) => {
      const url = new URL(window.location.href);
      url.searchParams.set("step", String(n));
      url.searchParams.delete("done");
      url.searchParams.delete("undo");
      url.hash = "";
      return url;
    };
    const showStep = (n) => {
      panels.forEach((p) => { p.hidden = Number(p.dataset.stepPanel) !== n; });
      dots.forEach((d) => {
        const at = Number(d.dataset.step);
        d.classList.toggle("done", at < n);
        if (at === n) d.setAttribute("aria-current", "step");
        else d.removeAttribute("aria-current");
      });
      [[prev, n - 1], [next, n + 1]].forEach(([arrow, to]) => {
        const off = to < 1 || to > panels.length;
        arrow.dataset.go = String(to);
        if (off) { arrow.setAttribute("aria-disabled", "true"); arrow.setAttribute("tabindex", "-1"); }
        else {
          arrow.removeAttribute("aria-disabled"); arrow.removeAttribute("tabindex");
          arrow.href = urlFor(to).pathname + urlFor(to).search;
        }
      });
      document.querySelectorAll('input[name="step"]').forEach((input) => { input.value = String(n); });
      window.history.replaceState(null, "", urlFor(n));
    };
    stepPill.addEventListener("click", (event) => {
      const link = event.target.closest("a[data-step], a[data-go]");
      if (!link) return;
      event.preventDefault();
      if (link.getAttribute("aria-disabled") === "true") return;
      showStep(Number(link.dataset.step || link.dataset.go));
    });
  }

  // Call mode keys (D72): 1 to 6 pick how the call went, S saves, N and P change step. Keys are
  // ignored while typing, as in Review.
  const callForm = document.querySelector("[data-call-form]");
  if (callForm) {
    document.addEventListener("keydown", (event) => {
      if (keysOff() || event.metaKey || event.ctrlKey || event.altKey) return;
      if (event.target.closest('input:not([type="radio"]), textarea, select, [contenteditable]')) return;
      const key = event.key.toLowerCase();
      const outcomes = callForm.querySelectorAll('input[name="outcome"]');
      // S saves only from the page itself or an outcome, and only once one is picked (D104).
      const onPage = event.target === document.body || event.target.matches('input[name="outcome"]');
      if (/^[1-9]$/.test(key) && outcomes[Number(key) - 1]) {
        outcomes[Number(key) - 1].checked = true;
        outcomes[Number(key) - 1].focus();
      } else if (key === "s") {
        if (!onPage || !callForm.querySelector('input[name="outcome"]:checked')) return;
        callForm.requestSubmit();
      }
      else if (key === "n") document.querySelector("[data-key-next]")?.click();
      else if (key === "p") document.querySelector("[data-key-prev]")?.click();
      else return;
      event.preventDefault();
    });
  }

  // Command palette (Ctrl+K or Cmd+K, D72): type to jump to a page, a customer or a list. Pages
  // come from the sidebar, so each role sees only its own; customers and lists from /lookup.
  const pages = Array.from(document.querySelectorAll("#sidebar a.sb-item[href]")).map((a) => ({
    label: a.querySelector(".sb-label")?.textContent.trim() || "", detail: "Page", href: a.getAttribute("href"),
  }));
  // Keyboard shortcut sheet (D78): "?" anywhere outside a text field, or from the palette.
  const shortcuts = [
    ["Everywhere", [["Ctrl K", "Go to a customer, list, page or action"], ["?", "Show these shortcuts"],
      ["Esc", "Close a dialog, sheet or menu"]]],
    ["Call screen", [["1 to 6", "Pick how the call went"], ["S", "Save the call, once you picked how it went"], ["N / P", "Next or previous step"]]],
    ["Review", [["J / K", "Next or previous item"], ["A", "Keep it"], ["R", "Reject it"]]],
    ["Briefing", [["Left / Right", "Move between tabs (when a tab has focus)"]]],
  ];
  let keySheet = null;
  const openKeys = () => {
    if (!keySheet) {
      keySheet = document.createElement("dialog");
      keySheet.className = "keys-sheet";
      keySheet.setAttribute("aria-labelledby", "keys-title");
      const head = document.createElement("div");
      head.className = "keys-head";
      const title = document.createElement("h2");
      title.id = "keys-title";
      title.className = "subtitle";
      title.textContent = "Keyboard shortcuts";
      const close = document.createElement("button");
      close.type = "button";
      close.className = "btn small quiet";
      close.textContent = "Close";
      close.addEventListener("click", () => keySheet.close());
      head.append(title, close);
      keySheet.append(head);
      shortcuts.forEach(([group, rows]) => {
        const h = document.createElement("h3");
        h.textContent = group;
        const dl = document.createElement("dl");
        rows.forEach(([keys, what]) => {
          const dt = document.createElement("dt");
          keys.split(" / ").forEach((k, i) => {
            if (i) dt.append(" / ");
            const kbd = document.createElement("kbd");
            kbd.textContent = k;
            dt.append(kbd);
          });
          const dd = document.createElement("dd");
          dd.textContent = what;
          dl.append(dt, dd);
        });
        keySheet.append(h, dl);
      });
      keySheet.addEventListener("click", (event) => { if (event.target === keySheet) keySheet.close(); });
      document.body.append(keySheet);
    }
    if (!keySheet.open) keySheet.showModal();
  };
  document.addEventListener("keydown", (event) => {
    if (event.key !== "?" || event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.target.closest?.("input, textarea, select, [contenteditable]")) return;
    if (document.querySelector("dialog[open]")) return;
    event.preventDefault();
    if (typeof HTMLDialogElement === "function") openKeys();
  });
  const has = (prefix) => pages.some((p) => p.href.startsWith(prefix));
  const actions = [
    { label: "Upload a list", detail: "Action", href: "/batches#upload", show: !!document.querySelector(".topbar-upload") },
    { label: "Strong fits not called yet", detail: "Action", href: "/queue?fit=60", show: has("/queue") },
    { label: "Customers ready to call", detail: "Action", href: "/customers?show=reports", show: has("/customers") },
    { label: "Lab-grown customers", detail: "Action", href: "/customers?trade=lab_grown", show: has("/customers") },
    { label: "Websites to confirm", detail: "Action", href: "/review/websites", show: has("/review") },
    { label: "Profiles to check", detail: "Action", href: "/review/profiles", show: has("/review") },
    { label: "Keyboard shortcuts", detail: "Action", key: "?", run: openKeys, show: true },
  ].filter((a) => a.show);
  if (pages.length && typeof HTMLDialogElement === "function") {
    let palette = null;
    let items = [];
    let active = 0;
    let pending = null;
    const render = () => {
      const list = palette.querySelector("ul");
      list.replaceChildren(...items.map((item, i) => {
        const li = document.createElement("li");
        li.id = "palette-" + i;
        li.setAttribute("role", "option");
        li.setAttribute("aria-selected", String(i === active));
        const label = document.createElement("span");
        label.textContent = item.label;
        const detail = document.createElement("span");
        detail.className = "detail";
        detail.textContent = item.detail;
        if (item.key) {
          const kbd = document.createElement("kbd");
          kbd.textContent = item.key;
          detail.append(" ", kbd);
        }
        li.append(label, detail);
        li.addEventListener("click", () => go(item));
        li.addEventListener("mousemove", () => { if (active !== i) { active = i; render(); } });
        return li;
      }));
      const input = palette.querySelector("input");
      if (items.length) input.setAttribute("aria-activedescendant", "palette-" + active);
      else input.removeAttribute("aria-activedescendant");
      palette.querySelector("[data-empty]").hidden = items.length > 0;
      list.children[active]?.scrollIntoView({ block: "nearest" });
    };
    const go = (item) => {
      if (item.run) { palette.close(); item.run(); } else window.location.href = item.href;
    };
    const search = (text) => {
      const q = text.trim().toLowerCase();
      const own = pages.concat(actions).filter((p) => !q || p.label.toLowerCase().includes(q));
      items = own;
      active = 0;
      render();
      pending?.abort();
      if (q.length < 2) return;
      pending = new AbortController();
      fetch("/lookup?q=" + encodeURIComponent(text.trim()), { signal: pending.signal, headers: { Accept: "application/json" } })
        .then((r) => (r.ok ? r.json() : { results: [] }))
        .then((data) => { items = own.concat(data.results || []); render(); })
        .catch(() => {});
    };
    const open = () => {
      if (!palette) {
        palette = document.createElement("dialog");
        palette.className = "palette";
        palette.setAttribute("aria-label", "Go to");
        palette.innerHTML = '<input type="text" role="combobox" aria-expanded="true" aria-controls="palette-list" ' +
          'aria-autocomplete="list" autocomplete="off" spellcheck="false" placeholder="Go to a customer, list, page or action" aria-label="Go to">' +
          '<ul id="palette-list" role="listbox" aria-label="Matches"></ul>' +
          '<p class="palette-empty small muted" data-empty hidden>Nothing matches yet. Keep typing a company or list name.</p>' +
          '<p class="palette-foot tiny muted">Up and down to move, Enter to open, Esc to close, ? for all shortcuts</p>';
        document.body.append(palette);
        const input = palette.querySelector("input");
        input.addEventListener("input", () => search(input.value));
        input.addEventListener("keydown", (event) => {
          if (event.key === "ArrowDown" || event.key === "ArrowUp") {
            event.preventDefault();
            if (!items.length) return;
            active = (active + (event.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
            render();
          } else if (event.key === "Enter" && items[active]) {
            event.preventDefault();
            go(items[active]);
          } else if (event.key === "?" && !input.value) {
            event.preventDefault();
            palette.close();
            if (typeof HTMLDialogElement === "function") openKeys();
          }
        });
        palette.addEventListener("click", (event) => { if (event.target === palette) palette.close(); });
      }
      const input = palette.querySelector("input");
      input.value = "";
      search("");
      palette.showModal();
      input.focus();
    };
    document.addEventListener("keydown", (event) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        if (palette?.open) palette.close();
        else open();
      }
    });
  }

  // Products as a table (D72): add, remove and reorder rows. The table writes the same
  // "code | name | description | tier" lines into the textarea the server already reads, so
  // without JS the textarea simply stays, and every check on the server still applies.
  document.querySelectorAll("[data-products-editor]").forEach((box) => {
    const area = box.querySelector("textarea");
    if (!area) return;
    const icon = (id) => `<svg class="icon" aria-hidden="true"><use href="#i-${id}"/></svg>`;
    const fields = [["ref", "Code", "LGD-SOL"], ["name", "Name", "Lab-grown solitaires"],
      ["description", "Description", "IGI-certified 0.5 to 3 ct round and oval stones"], ["tier", "Price tier", "mid"]];
    const wrap = document.createElement("div");
    wrap.className = "prod-editor";
    wrap.innerHTML = '<div class="table-wrap"><table class="data prod-table"><thead><tr><th class="num">#</th>' +
      fields.map(([, label]) => `<th>${label}</th>`).join("") +
      '<th><span class="visually-hidden">Order and remove</span></th></tr></thead><tbody></tbody></table></div>' +
      `<button type="button" class="btn secondary small" data-add>${icon("plus")}Add product</button>`;
    const body = wrap.querySelector("tbody");
    const clean = (v) => v.replace(/\|/g, "/").replace(/\s+/g, " ").trim();
    const sync = () => {
      area.value = Array.from(body.rows)
        .map((row) => Array.from(row.querySelectorAll("input")).map((i) => clean(i.value)))
        .filter((cells) => cells.some(Boolean))
        .map((cells) => (cells[3] ? cells : cells.slice(0, 3)).join(" | "))
        .join("\n");
      Array.from(body.rows).forEach((row, i) => {
        row.cells[0].textContent = String(i + 1);
        row.querySelectorAll("input").forEach((input, j) => input.setAttribute("aria-label", `${fields[j][1]}, product ${i + 1}`));
      });
    };
    const addRow = (values = [], focus = false) => {
      const row = body.insertRow();
      row.innerHTML = '<td class="num muted"></td>' +
        fields.map(([key, label, hint]) => `<td data-label="${label}"><input type="text" data-key="${key}" placeholder="${hint}"></td>`).join("") +
        `<td class="right row-tools"><button type="button" class="btn small quiet" data-up aria-label="Move up">${icon("chevron-down")}</button>` +
        `<button type="button" class="btn small quiet" data-down aria-label="Move down">${icon("chevron-down")}</button>` +
        `<button type="button" class="btn small quiet" data-remove aria-label="Remove">${icon("x")}</button></td>`;
      row.querySelectorAll("input").forEach((input, j) => { input.value = values[j] || ""; });
      sync();
      if (focus) row.querySelector("input").focus();
    };
    const lines = area.value.split("\n").map((l) => l.trim()).filter(Boolean);
    lines.forEach((line) => addRow(line.split("|").map((p) => p.trim())));
    if (!lines.length) addRow();
    wrap.addEventListener("input", sync);
    wrap.addEventListener("click", (event) => {
      const button = event.target.closest("button");
      if (!button) return;
      if (button.hasAttribute("data-add")) { addRow([], true); return; }
      const row = button.closest("tr");
      if (button.hasAttribute("data-remove")) {
        const next = row.nextElementSibling || row.previousElementSibling;
        row.remove();
        if (!body.rows.length) addRow();
        (next || body.rows[0]).querySelector("input").focus();
      } else if (button.hasAttribute("data-up") && row.previousElementSibling) {
        row.previousElementSibling.before(row);
        button.focus();
      } else if (button.hasAttribute("data-down") && row.nextElementSibling) {
        row.nextElementSibling.after(row);
        button.focus();
      }
      sync();
    });
    area.hidden = true;
    area.required = false;  // the server still refuses an empty list, with its own message
    box.querySelector("[data-products-hint]")?.replaceChildren("One row per product. Code, name and description are needed; the price tier is optional.");
    (area.closest("label") || area).after(wrap);
    area.form?.addEventListener("submit", sync);
  });

  // Choosing a saved mapping applies it at once.
  // Filters apply at once for a mouse or a tap. From the keyboard (arrow keys move through the
  // options) they apply on Enter or on leaving the field, and focus comes back to it after the
  // reload (D106). Check boxes apply at once: Space is a deliberate choice.
  const REFOCUS = "culet:refocus";
  const applyFilter = (control) => {
    try { if (control.id) window.sessionStorage.setItem(REFOCUS, control.id); } catch { /* no storage */ }
    control.form.submit();
  };
  document.querySelectorAll("input[data-autosubmit]").forEach((box) => {
    box.addEventListener("change", () => applyFilter(box));
  });
  document.querySelectorAll("select[data-autosubmit]").forEach((select) => {
    let byKeys = false;
    let pending = false;
    select.addEventListener("pointerdown", () => { byKeys = false; });
    select.addEventListener("keydown", (event) => {
      byKeys = true;
      if (event.key === "Enter" && pending) { event.preventDefault(); applyFilter(select); }
    });
    select.addEventListener("change", () => { if (byKeys) pending = true; else applyFilter(select); });
    select.addEventListener("blur", () => { if (pending) applyFilter(select); });
  });
  try {
    const refocus = window.sessionStorage.getItem(REFOCUS);
    window.sessionStorage.removeItem(REFOCUS);
    const control = refocus && document.getElementById(refocus);
    if (control && control.matches("[data-autosubmit]")) control.focus({ preventScroll: true });
  } catch { /* no storage: focus starts at the top, as before */ }
  // On a phone the queue's filters fold away unless one is set (D106).
  document.querySelectorAll("[data-filter-fold]").forEach((fold) => {
    if (window.matchMedia("(max-width: 640px)").matches && !fold.hasAttribute("data-chosen")) fold.open = false;
  });
  // Export a table as CSV: button[data-export-csv="#table-id"][data-filename].
  document.querySelectorAll("[data-export-csv]").forEach((button) => {
    button.addEventListener("click", () => {
      const table = document.querySelector(button.dataset.exportCsv);
      if (!table) return;
      const cell = (c) => '"' + (c.dataset.csv ?? c.textContent).trim().replace(/\s+/g, " ").replace(/"/g, '""') + '"';
      const csv = Array.from(table.rows, (r) => Array.from(r.cells, cell).join(",")).join("\r\n");
      const link = document.createElement("a");
      link.href = URL.createObjectURL(new Blob(["\ufeff" + csv], { type: "text/csv;charset=utf-8" }));
      link.download = button.dataset.filename || "export.csv";
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    });
  });
  // Follow-up presets (D77): a chip fills the date box; a plain line says the date back.
  document.querySelectorAll(".follow-up").forEach((box) => {
    const input = box.querySelector('input[type="date"]');
    const said = box.querySelector("[data-follow-up-said]");
    const chips = box.querySelectorAll("[data-date]");
    const show = () => {
      chips.forEach((c) => c.setAttribute("aria-pressed", String(c.dataset.date === input.value)));
      if (!said) return;
      if (!input.value) { said.textContent = ""; return; }
      const d = new Date(input.value + "T12:00:00");
      said.textContent = "Follow up " + d.toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short" });
    };
    chips.forEach((chip) => chip.addEventListener("click", () => {
      input.value = input.value === chip.dataset.date ? "" : chip.dataset.date;
      show();
      const later = document.querySelector('input[name="outcome"][value="call_back"]');
      if (input.value && later && !document.querySelector('input[name="outcome"]:checked')) later.checked = true;
    }));
    input.addEventListener("change", show);
    show();
  });
  // Copy one pitch line (D77): a small button on every [data-copy-line] copies exactly that
  // line (no source numbers, labels or quote marks) and shows a tick for a moment.
  const svgIcon = (name) => {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("class", "icon");
    svg.setAttribute("aria-hidden", "true");
    const use = document.createElementNS(ns, "use");
    use.setAttribute("href", "#i-" + name);
    svg.append(use);
    return svg;
  };
  // Also run on content added later (Ask Culet's messages, D91): window.culetCopyLines(root).
  const copyLines = (root) => root.querySelectorAll("[data-copy-line]:not([data-copy-ready])").forEach((line) => {
    line.setAttribute("data-copy-ready", "");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "copy-line";
    button.setAttribute("aria-label", "Copy this line");
    button.title = "Copy this line";
    button.append(svgIcon("copy"));
    button.addEventListener("click", async (event) => {
      event.preventDefault();  // inside a tick-box label, copying must not tick it
      event.stopPropagation();
      try {
        await navigator.clipboard.writeText(line.dataset.copyLine.trim());
      } catch (_) { return; }
      button.replaceChildren(svgIcon("check"));
      button.classList.add("done");
      button.setAttribute("aria-label", "Copied");
      setTimeout(() => {
        button.replaceChildren(svgIcon("copy"));
        button.classList.remove("done");
        button.setAttribute("aria-label", "Copy this line");
      }, 1800);
    });
    line.append(button);
  });
  copyLines(document);
  window.culetCopyLines = copyLines;
  // Getting started (D77): Hide keeps it away in this browser for a year.
  document.querySelectorAll("[data-gs-hide]").forEach((button) => {
    button.addEventListener("click", () => {
      document.cookie = "ui_getting_started=hidden; path=/; max-age=31536000; samesite=lax";
      button.closest("[data-getting-started]")?.remove();
    });
  });
  // Toasts (D77): gone after 10 s, held while the pointer or focus is on them; a reload does
  // not bring them back, since their parameters leave the address bar.
  document.querySelectorAll("[data-toast]").forEach((toast) => {
    const url = new URL(window.location.href);
    ["done", "n", "undo"].forEach((k) => url.searchParams.delete(k));
    window.history.replaceState(null, "", url.pathname + url.search + url.hash);
    let left = 10000;
    let started = Date.now();
    let timer = null;
    const close = () => { toast.classList.add("leaving"); setTimeout(() => toast.remove(), 200); };
    const run = () => { started = Date.now(); timer = setTimeout(close, left); toast.classList.remove("held"); };
    const hold = () => { clearTimeout(timer); left -= Date.now() - started; toast.classList.add("held"); };
    toast.addEventListener("mouseenter", hold);
    toast.addEventListener("mouseleave", run);
    toast.addEventListener("focusin", hold);
    toast.addEventListener("focusout", run);
    toast.querySelector("[data-toast-close]")?.addEventListener("click", close);
    run();
  });
  // Customer preview sheet (D77): a row (or its eye button) opens the customer in a side
  // sheet, so the table, its filters and its scroll position stay where they were. Links,
  // buttons and tick boxes in the row keep their own job.
  const rows = document.querySelectorAll("tr[data-preview]");
  if (rows.length) {
    const sheet = document.createElement("dialog");
    sheet.className = "sheet";
    sheet.setAttribute("aria-labelledby", "pv-title");
    document.body.append(sheet);
    let opener = null;
    const open = async (row) => {
      opener = row;
      row.classList.add("is-previewed");
      sheet.replaceChildren();
      sheet.classList.add("loading");
      if (!sheet.open) sheet.showModal();
      try {
        const response = await fetch(row.dataset.preview, { headers: { Accept: "text/html" } });
        if (!response.ok) throw new Error(String(response.status));
        sheet.innerHTML = await response.text();  // rendered and escaped by the server
      } catch (_) {
        sheet.close();
        window.location.href = row.dataset.preview.replace(/\/preview$/, "/report");
        return;
      }
      sheet.classList.remove("loading");
      // Loaded after the page: wire its menus, and come back to this list with its filters.
      const here = window.location.pathname + window.location.search;
      sheet.querySelectorAll('input[name="next"]').forEach((input) => { input.value = here; });
      sheet.querySelectorAll("select[data-autosubmit]").forEach((select) => {
        select.addEventListener("change", () => select.form.submit());
      });
      sheet.querySelector("[data-sheet-close]")?.focus();
    };
    sheet.addEventListener("click", (event) => {
      if (event.target === sheet || event.target.closest("[data-sheet-close]")) sheet.close();
    });
    sheet.addEventListener("close", () => {
      opener?.classList.remove("is-previewed");
      opener?.querySelector("[data-preview-open]")?.focus();
    });
    rows.forEach((row) => {
      row.addEventListener("click", (event) => {
        if (event.target.closest("a, input, label, summary, details, form, button:not([data-preview-open])")) return;
        open(row);
      });
    });
  }
  // Insight cards (D78): dismissing hides this card until its number changes (the key holds
  // it); kept in this browser only.
  const dismissed = (() => { try { return JSON.parse(localStorage.getItem("ci-insights") || "[]"); } catch (_) { return []; } })();
  document.querySelectorAll("[data-insight]").forEach((card) => {
    if (dismissed.includes(card.dataset.insight)) { card.remove(); return; }
    card.querySelector("[data-insight-dismiss]")?.addEventListener("click", () => {
      dismissed.push(card.dataset.insight);
      try { localStorage.setItem("ci-insights", JSON.stringify(dismissed.slice(-50))); } catch (_) { /* private mode */ }
      const box = card.parentElement;
      card.remove();
      if (box && !box.children.length) box.remove();
    });
  });
  document.querySelectorAll(".insights").forEach((box) => { if (!box.children.length) box.remove(); });
  // Notification centre (D79): the bell's panel loads tasks and alerts when it opens (the
  // short list rendered with the page stays if loading fails). Tabs filter in place; "Mark
  // all read" remembers now in this browser.
  document.querySelectorAll("[data-notify-url]").forEach((panel) => {
    const menu = panel.closest("details");
    if (!menu) return;
    const wire = () => {
      const nc = panel.querySelector("[data-nc]");
      if (!nc) return;
      const tabs = nc.querySelectorAll("[data-nc-tab]");
      const empty = nc.querySelector("[data-nc-empty]");
      tabs.forEach((tab) => tab.addEventListener("click", () => {
        tabs.forEach((t) => t.setAttribute("aria-selected", String(t === tab)));
        let shown = 0;
        nc.querySelectorAll(".nc-item").forEach((item) => {
          item.hidden = tab.dataset.ncTab !== "all" && item.dataset.kind !== tab.dataset.ncTab;
          if (!item.hidden) shown += 1;
        });
        if (empty) empty.hidden = shown > 0;
      }));
      nc.querySelector("[data-nc-read]")?.addEventListener("click", (event) => {
        event.preventDefault();
        document.cookie = "ui_seen=" + new Date().toISOString() + "; path=/; max-age=31536000; samesite=lax";
        nc.querySelectorAll(".nc-item.unread").forEach((item) => item.classList.remove("unread"));
        nc.querySelector("[data-nc-new]")?.remove();
        event.currentTarget.remove();
      });
    };
    menu.addEventListener("toggle", async () => {
      if (!menu.open) return;
      try {
        const response = await fetch(panel.dataset.notifyUrl, { headers: { Accept: "text/html" } });
        if (!response.ok) return;
        panel.innerHTML = await response.text();  // rendered and escaped by the server
        wire();
      } catch (_) { /* keep the short list */ }
    });
  });
  // Display menu (D80): hide columns and pick compact rows for the customer tables; kept in
  // this browser.
  document.querySelectorAll(".display-menu").forEach((menu) => {
    const table = document.getElementById("customer-table");
    if (!table) return;
    const read = () => { try { return JSON.parse(localStorage.getItem("ci-table") || "{}"); } catch (_) { return {}; } };
    const write = (state) => { try { localStorage.setItem("ci-table", JSON.stringify(state)); } catch (_) { /* private mode */ } };
    const apply = () => {
      const state = read();
      const hidden = state.hidden || [];
      table.dataset.hide = hidden.join(" ");
      table.classList.toggle("compact", !!state.compact);
      menu.querySelectorAll("[data-col]").forEach((box) => { box.checked = !hidden.includes(box.dataset.col); });
      const dense = menu.querySelector("[data-density]");
      if (dense) dense.checked = !!state.compact;
    };
    menu.addEventListener("change", (event) => {
      const state = read();
      const box = event.target;
      if (box.dataset.col) {
        const hidden = new Set(state.hidden || []);
        if (box.checked) hidden.delete(box.dataset.col); else hidden.add(box.dataset.col);
        state.hidden = [...hidden];
      } else if (box.hasAttribute("data-density")) {
        state.compact = box.checked;
      }
      write(state);
      apply();
    });
    apply();
  });

  // Depth (D95): figure cards tilt a few degrees toward the mouse, with a light under the pointer.
  // Mouse only, and never for reduced motion; the CSS does the drawing.
  const TILT = ".kpi, .stat";
  const MAX_TILT = 3.5; // degrees at the card's edge
  const stillness = window.matchMedia("(prefers-reduced-motion: reduce)");
  const settle = (card) => {
    card.classList.remove("is-tilting");
    card.style.setProperty("--rx", "0deg");
    card.style.setProperty("--ry", "0deg");
  };
  document.addEventListener("pointermove", (event) => {
    if (event.pointerType !== "mouse" || stillness.matches) return;
    const card = event.target instanceof Element ? event.target.closest(TILT) : null;
    if (!card) return;
    const box = card.getBoundingClientRect();
    const x = (event.clientX - box.left) / box.width;
    const y = (event.clientY - box.top) / box.height;
    card.classList.add("is-tilting");
    card.style.setProperty("--ry", ((x - 0.5) * 2 * MAX_TILT).toFixed(2) + "deg");
    card.style.setProperty("--rx", ((0.5 - y) * 2 * MAX_TILT).toFixed(2) + "deg");
    card.style.setProperty("--mx", (x * 100).toFixed(1) + "%");
    card.style.setProperty("--my", (y * 100).toFixed(1) + "%");
  }, { passive: true });
  document.addEventListener("pointerout", (event) => {
    const card = event.target instanceof Element ? event.target.closest(TILT) : null;
    if (card && !card.contains(event.relatedTarget)) settle(card);
  });
})();
