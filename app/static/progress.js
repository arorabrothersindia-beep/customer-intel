// A company's report page before its first report (D121): follows the research and reloads when
// it needs an answer or the report is ready. Without this file a <noscript> refresh does.
(function () {
  "use strict";
  const panel = document.querySelector("[data-progress]");
  if (!panel || panel.dataset.waiting !== "true") return;
  const FAST_MS = 2500;
  const SLOW_MS = 8000;  // after a few minutes, ask less often
  const steps = Array.from(panel.querySelectorAll(".progress-steps li"));
  const said = panel.querySelector("[data-progress-said]");
  const worker = panel.querySelector("[data-worker-notice]");
  let polls = 0;
  let last = -1;

  function show(p) {
    if (p.state === "running" && p.at !== last) {
      last = p.at;
      steps.forEach((li, i) => {
        li.className = i < p.at ? "done" : i === p.at ? "now" : "";
        if (i === p.at) li.setAttribute("aria-current", "step"); else li.removeAttribute("aria-current");
      });
      if (said) said.textContent = (steps[p.at]?.dataset.doing || p.stage || "") + "…";
    }
    if (worker) worker.hidden = !p.worker_down;
  }

  async function poll() {
    polls += 1;
    try {
      const res = await fetch(panel.dataset.progress, { credentials: "same-origin", headers: { Accept: "application/json" } });
      if (res.status === 401 || res.redirected) { window.location.reload(); return; }
      if (!res.ok) throw new Error(String(res.status));
      const p = await res.json();
      const paused = p.paused ? "true" : "false";
      const busy = p.busy ? "true" : "false";
      if (p.state !== panel.dataset.state || paused !== panel.dataset.paused || busy !== panel.dataset.busy) { window.location.reload(); return; }
      show(p);
    } catch (_) { /* a network blip: ask again later */ }
    setTimeout(poll, polls > 90 ? SLOW_MS : FAST_MS);
  }
  setTimeout(poll, FAST_MS);
})();
