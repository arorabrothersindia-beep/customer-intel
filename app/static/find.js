// The dashboard's search (D121): drop an image anywhere on the page, pick one or paste it
// (Ctrl+V); it is searched at once. Without this file the file picker still works.
(function () {
  "use strict";
  const form = document.querySelector("form[data-find]");
  if (!form) return;
  const MAX_BYTES = 10 * 1024 * 1024;
  const input = form.querySelector("[data-find-image]");
  const text = form.querySelector("[data-find-text]");
  const zone = form.querySelector("[data-find-zone]");
  const box = form.querySelector("[data-find-preview]");
  const img = form.querySelector("[data-find-img]");
  const name = form.querySelector("[data-find-name]");
  const note = form.querySelector("[data-find-note]");
  const say = (message) => { note.textContent = message; note.hidden = !message; };
  text.required = true;  // until there is an image

  // A nice wait over the page while the search runs (D123); Esc closes it if the search was stopped.
  const wait = document.querySelector("[data-find-wait]");
  form.addEventListener("submit", () => {
    if (!wait?.showModal || wait.open) return;
    const image = input.files.length > 0;
    const asked = text.value.trim();
    wait.querySelector("[data-find-wait-title]").textContent = image
      ? "Please wait, we are reading your image…" : "Please wait, we are searching for " + (asked.length > 60 ? "this company" : asked) + "…";
    wait.querySelector("[data-find-wait-note]").textContent = image
      ? "Finding the company's name, then everything about it." : "Finding the right company for you.";
    wait.showModal();
  });

  function clear() {
    input.value = "";
    box.hidden = true;
    img.removeAttribute("src");
    zone.hidden = false;
    text.required = true;
    form.dataset.busy = "Finding them…";
    say("");
  }

  function use(file, dropped) {
    if (!file || form.dataset.submitting) return;
    if (!file.type.startsWith("image/")) { clear(); say("That isn't an image. Use a PNG, JPG, WEBP, GIF or BMP."); return; }
    if (file.size > MAX_BYTES) { clear(); say("That image is larger than 10 MB. Crop it or use a smaller one."); return; }
    if (dropped) {
      const data = new DataTransfer();
      data.items.add(file.name ? file : new File([file], "image.png", { type: file.type }));
      input.files = data.files;
    }
    name.textContent = file.name && file.name !== "image.png" ? file.name : "Pasted image";
    const reader = new FileReader();  // a data: address, which the page's policy allows
    reader.onload = () => { img.src = String(reader.result); };
    reader.readAsDataURL(file);
    box.hidden = false;
    zone.hidden = true;
    text.required = false;
    form.dataset.busy = "Reading your image…";
    say("");
    form.requestSubmit();
  }

  input.addEventListener("change", () => { if (input.files[0]) use(input.files[0], false); });
  form.querySelector("[data-find-clear]").addEventListener("click", () => { clear(); text.focus(); });
  // Back from the report: the page may come out of the browser's cache mid-search.
  window.addEventListener("pageshow", (event) => { if (event.persisted) window.location.reload(); });

  document.addEventListener("paste", (event) => {
    const item = Array.from(event.clipboardData?.items || []).find((i) => i.kind === "file" && i.type.startsWith("image/"));
    if (!item) return;
    event.preventDefault();
    use(item.getAsFile(), true);
  });

  // Accept or remove the social pages Culet is unsure of (D123): asked once a visit, and any
  // time from the button.
  const decide = document.getElementById("decide-profiles");
  if (decide?.showModal) {
    const key = "decide:" + decide.dataset.decide + ":" + decide.dataset.decideN;
    let later = false;
    try { later = sessionStorage.getItem(key) === "later"; } catch (_) { /* storage is off */ }
    document.querySelector("[data-decide-open]")?.addEventListener("click", () => decide.showModal());
    decide.querySelector("[data-decide-later]").addEventListener("click", () => decide.close());
    decide.addEventListener("close", () => { try { sessionStorage.setItem(key, "later"); } catch (_) { /* storage is off */ } });
    if (!later) decide.showModal();
  }
  // Straight to the company that was searched for.
  const result = document.getElementById("company");
  if (result && window.location.hash === "#company" && !decide?.open) result.focus();

  // The whole page takes the drop, so a near miss never opens the image instead.
  let depth = 0;
  const has = (event) => Array.from(event.dataTransfer?.types || []).includes("Files");
  const lit = (on) => form.classList.toggle("is-dropping", on);
  document.addEventListener("dragenter", (event) => { if (!has(event)) return; depth += 1; lit(true); });
  document.addEventListener("dragleave", (event) => { if (!has(event)) return; depth = Math.max(0, depth - 1); if (!depth) lit(false); });
  document.addEventListener("dragover", (event) => { if (has(event)) event.preventDefault(); });
  document.addEventListener("drop", (event) => {
    if (!has(event)) return;
    event.preventDefault();
    depth = 0;
    lit(false);
    use(event.dataTransfer.files[0], true);
  });
})();
