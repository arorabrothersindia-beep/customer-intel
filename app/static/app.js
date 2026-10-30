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

  // Forms: ask before hard-to-undo actions, never submit twice, show that work started.
  document.addEventListener("submit", (event) => {
    const form = event.target;
    if (form.dataset.submitting) {
      event.preventDefault();
      return;
    }
    const question = form.getAttribute("data-confirm") || event.submitter?.getAttribute("data-confirm-form");
    if (question && !window.confirm(question)) {
      event.preventDefault();
      return;
    }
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

  // Live research progress on a list page, without reloading what the user is doing.
  const live = document.querySelector("[data-progress-url]");
  if (live) {
    const bar = live.querySelector("[data-progress-bar]");
    const text = live.querySelector("[data-progress-text]");
    const banner = live.querySelector("[data-progress-new]");
    const bannerText = live.querySelector("[data-progress-new-text]");
    const startFinished = Number(live.getAttribute("data-finished") || 0);
    live.querySelector("[data-progress-reload]")?.addEventListener("click", () => window.location.reload());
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
        set("[data-progress-spent]", "Rs " + p.spent);
        set('[data-count="ready"]', p.ready);
        set('[data-count="review"]', p.review);
        set('[data-count="todo"]', p.total - p.finished);
        if (text) text.textContent = p.finished + " of " + p.total + " customers researched · Rs " + p.spent + " spent";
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

  // Links into a closed accordion row (e.g. a fact reference [3]) open that row first.
  const revealTarget = () => {
    const id = decodeURIComponent(window.location.hash.slice(1));
    const target = id && document.getElementById(id);
    if (!target) return;
    const row = target.closest("details");
    if (row && !row.open) {
      row.open = true;
      requestAnimationFrame(() => target.scrollIntoView({ block: "start" }));
    }
  };
  window.addEventListener("hashchange", revealTarget);
  revealTarget();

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
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      if (event.target.closest("input, textarea, select, [contenteditable]")) return;
      const key = event.key.toLowerCase();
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

  // Choosing a saved mapping applies it at once.
  document.querySelectorAll("select[data-autosubmit]").forEach((select) => {
    select.addEventListener("change", () => select.form.submit());
  });
})();
