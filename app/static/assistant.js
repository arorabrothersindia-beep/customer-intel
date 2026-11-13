// Ask Culet (D91): posts the chat's forms in the background and polls for new messages while
// research runs or an answer is being written. Without this file every form still works: it
// posts, the page reloads, and a <noscript> refresh keeps it current.
(function () {
  "use strict";
  const root = document.querySelector("[data-assistant][data-thread]");
  if (!root) return;
  const threadId = root.dataset.thread;
  const list = root.querySelector("[data-chat]");
  const composer = root.querySelector("[data-composer]");
  const textarea = composer?.querySelector("textarea");
  const suggestions = root.querySelector("[data-suggestions]");
  const POLL_MS = 2000;
  const SLOW_POLL_MS = 6000;   // after a few minutes of waiting, ask less often
  let state = root.dataset.state || "";
  let timer = 0;
  let polls = 0;
  let busy = false;

  const lastId = () => list.lastElementChild?.dataset.msg || "";
  const pendingIds = () => Array.from(list.querySelectorAll("[data-status=pending], [data-status=working]"))
    .map((li) => li.dataset.msg).join(",");
  // On a wide screen the conversation scrolls in its own panel (D107); on a phone, the page does.
  const scroller = document.querySelector(".chat-scroll");
  const atBottom = () => (scroller && scroller.scrollHeight > scroller.clientHeight
    ? scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 160
    : window.innerHeight + window.scrollY >= document.body.scrollHeight - 160);
  const toBottom = () => document.getElementById("end")?.scrollIntoView({ block: "end" });

  function nodeFrom(html) {
    const t = document.createElement("template");
    t.innerHTML = html.trim();
    return t.content.firstElementChild;
  }

  function setStage(stage) {
    if (!stage) return;
    const cards = list.querySelectorAll(".progress-card.is-live [data-stage]");
    const label = cards[cards.length - 1];
    if (label) label.textContent = stage + "…";
  }

  function apply(data) {
    const follow = atBottom();
    for (const m of data.refresh || []) {
      const old = document.getElementById("m-" + m.id);
      const fresh = nodeFrom(m.html);
      if (old && fresh) old.replaceWith(fresh);
    }
    for (const m of data.messages || []) {
      if (document.getElementById("m-" + m.id)) continue;
      const fresh = nodeFrom(m.html);
      if (fresh) list.append(fresh);
    }
    window.culetCopyLines?.(list);
    if (data.state) state = data.state;
    const canAsk = state && state !== "matching" && state !== "needs_details";
    if (textarea && canAsk && textarea.disabled) {
      textarea.disabled = false;
      composer.querySelector("button").disabled = false;
      textarea.placeholder = "Ask about them, or how to pitch them…";
      if (suggestions) suggestions.hidden = false;
    }
    setStage(data.stage);
    const notice = root.querySelector("[data-worker-notice]");
    if (notice && "worker_down" in data) notice.hidden = !data.worker_down;
    if ((data.messages || []).length && follow) toBottom();
    if (data.waiting) schedule(); else stop();
  }

  function stop() { clearTimeout(timer); timer = 0; polls = 0; }
  function schedule() {
    clearTimeout(timer);
    polls += 1;
    timer = setTimeout(poll, polls > 90 ? SLOW_POLL_MS : POLL_MS);
  }

  async function poll() {
    const q = new URLSearchParams({ after: lastId(), pending: pendingIds(), state });
    try {
      const res = await fetch(`/assistant/${threadId}/updates?${q}`, {
        headers: { "X-Requested-With": "fetch", Accept: "application/json" },
        credentials: "same-origin",
      });
      if (res.status === 401 || res.redirected) { window.location.reload(); return; }
      if (!res.ok) throw new Error(String(res.status));
      apply(await res.json());
    } catch (_) {
      timer = setTimeout(poll, SLOW_POLL_MS);  // network blip: try again a bit later
    }
  }

  function showError(form, text) {
    let note = form.querySelector(".chat-error");
    if (!note) {
      note = document.createElement("p");
      note.className = "chat-error small";
      note.setAttribute("role", "alert");
      form.append(note);
    }
    note.textContent = text;
  }

  // Every chat form posts in the background; the reply carries the new messages.
  root.addEventListener("submit", async (event) => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement) || !form.hasAttribute("data-chat-post")) return;
    event.preventDefault();
    if (busy) return;
    const body = new FormData(form, event.submitter);  // keeps the pressed button's value
    body.set("after", lastId());
    if (form === composer && !String(body.get("question") || "").trim()) return;
    busy = true;
    const buttons = form.querySelectorAll("button");
    buttons.forEach((b) => { b.disabled = true; });
    form.querySelector(".chat-error")?.remove();
    try {
      // Read the attribute, not the property: these forms carry a field named "action",
      // and the property then returns that field instead of the URL.
      const res = await fetch(form.getAttribute("action") || location.href, {
        method: "POST", body, credentials: "same-origin",
        headers: { "X-Requested-With": "fetch", Accept: "application/json" },
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) { showError(form, data.error || data.detail || "That didn't work. Try again."); return; }
      if (form === composer) { textarea.value = ""; grow(); }
      apply(data);
      toBottom();
    } catch (_) {
      showError(form, "Couldn't reach Culet. Check your connection and try again.");
    } finally {
      busy = false;
      buttons.forEach((b) => { if (document.contains(b)) b.disabled = false; });
      if (form === composer) textarea.focus();
    }
  });

  // The question box: Enter sends, Shift+Enter starts a new line; it grows as you type.
  function grow() {
    if (!textarea) return;
    textarea.style.height = "auto";
    textarea.style.height = Math.min(textarea.scrollHeight, 180) + "px";
  }
  textarea?.addEventListener("input", grow);
  textarea?.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      composer.requestSubmit();
    }
  });
  suggestions?.addEventListener("click", (event) => {
    const chip = event.target.closest("[data-suggest]");
    if (!chip || !textarea || textarea.disabled) return;
    textarea.value = chip.dataset.suggest;
    grow();
    composer.requestSubmit();
  });

  window.culetCopyLines?.(list);
  if (window.location.hash === "#end") toBottom();
  if (root.dataset.waiting === "true") { setStage(root.dataset.stage); schedule(); }
})();
