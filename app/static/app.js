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

  // Forms that ask before doing something hard to undo.
  document.addEventListener("submit", (event) => {
    const form = event.target;
    const question = form.getAttribute("data-confirm");
    if (question && !window.confirm(question)) {
      event.preventDefault();
      return;
    }
    const button = event.submitter || form.querySelector("button[type=submit], button:not([type])");
    if (button && form.hasAttribute("data-busy")) {
      button.classList.add("is-busy");
      button.textContent = form.getAttribute("data-busy");
    }
  });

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
      await navigator.clipboard.writeText(source.innerText.trim());
      const before = button.textContent;
      button.textContent = "Copied";
      setTimeout(() => { button.textContent = before; }, 1600);
    });
  });

  // Choosing a saved mapping applies it at once.
  document.querySelectorAll("select[data-autosubmit]").forEach((select) => {
    select.addEventListener("change", () => select.form.submit());
  });
})();
