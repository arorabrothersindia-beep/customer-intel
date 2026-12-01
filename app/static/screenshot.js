// Image search in Ask Culet (D111): paste a screenshot (Ctrl+V), drop one on the composer, or
// pick a file; it is shown as a preview and sent with the lookup form. Without this file the
// file picker in the form still works.
(function () {
  "use strict";
  const MAX_BYTES = 10 * 1024 * 1024;
  const forms = Array.from(document.querySelectorAll("form[data-shot-form]"));
  if (!forms.length) return;
  // The new-lookup form when the page has one; in a conversation, the screenshot form.
  const target = forms.find((f) => !f.hidden) || forms[0];

  const parts = (form) => ({
    input: form.querySelector("[data-shot-input]"),
    box: form.querySelector("[data-shot-preview]"),
    img: form.querySelector("[data-shot-img]"),
    name: form.querySelector("[data-shot-name]"),
  });

  function error(form, text) {
    let note = form.querySelector(".shot-error");
    if (!text) { note?.remove(); return; }
    if (!note) {
      note = document.createElement("p");
      note.className = "shot-error small";
      note.setAttribute("role", "alert");
      (form.querySelector("[data-shot-preview]") || form).after(note);
    }
    note.textContent = text;
  }

  function clear(form) {
    const { input, box, img } = parts(form);
    if (input) input.value = "";
    if (box) box.hidden = true;
    if (img) img.removeAttribute("src");
    if (form.dataset.shotBusy && form.dataset.busyWas) form.dataset.busy = form.dataset.busyWas;
    if (form.hasAttribute("data-shot-form") && form.classList.contains("shot-form")) form.hidden = true;
    error(form, "");
  }

  function use(form, file) {
    if (!file || !file.type.startsWith("image/")) { error(form, "That isn't an image. Paste or pick a screenshot."); return; }
    if (file.size > MAX_BYTES) { error(form, "That image is larger than 10 MB. Crop it or take a smaller one."); return; }
    const { input, box, img, name } = parts(form);
    if (!input) return;
    const files = new DataTransfer();
    files.items.add(file.name ? file : new File([file], "screenshot.png", { type: file.type }));
    input.files = files.files;
    if (img) {  // a data: address: the page's policy blocks blob: ones (D121)
      const reader = new FileReader();
      reader.onload = () => { img.src = String(reader.result); };
      reader.readAsDataURL(file);
    }
    if (name) name.textContent = file.name && file.name !== "image.png" ? file.name : "Pasted screenshot";
    if (box) box.hidden = false;
    if (form.dataset.shotBusy) {  // the button says what is happening while the image is read
      form.dataset.busyWas = form.dataset.busyWas || form.dataset.busy || "";
      form.dataset.busy = form.dataset.shotBusy;
    }
    form.hidden = false;
    error(form, "");
    form.querySelector("button:not([type=button])")?.focus();
  }

  for (const form of forms) {
    const { input } = parts(form);
    input?.addEventListener("change", () => { if (input.files?.[0]) use(form, input.files[0]); });
    form.querySelector("[data-shot-clear]")?.addEventListener("click", () => clear(form));
  }

  // "Screenshot" in a conversation's composer opens the file picker of the screenshot form.
  document.querySelector("[data-shot-pick]")?.addEventListener("click", () => {
    parts(target).input?.click();
  });

  // Ctrl+V anywhere on the page: an image on the clipboard becomes the screenshot; text pastes
  // as usual.
  document.addEventListener("paste", (event) => {
    const item = Array.from(event.clipboardData?.items || []).find((i) => i.kind === "file" && i.type.startsWith("image/"));
    if (!item) return;
    event.preventDefault();
    use(target, item.getAsFile());
  });

  // Drop an image file on the composer.
  const zone = document.querySelector(".composer-box");
  if (zone) {
    const has = (event) => Array.from(event.dataTransfer?.types || []).includes("Files");
    zone.addEventListener("dragover", (event) => { if (!has(event)) return; event.preventDefault(); zone.classList.add("is-dropping"); });
    zone.addEventListener("dragleave", () => zone.classList.remove("is-dropping"));
    zone.addEventListener("drop", (event) => {
      if (!has(event)) return;
      event.preventDefault();
      zone.classList.remove("is-dropping");
      use(target, event.dataTransfer.files[0]);
    });
  }
})();
