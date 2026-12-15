/* Общая панель навигации для индекса, уроков и шпаргалки */
(function () {
  const PROGRESS_KEY = "splitbrain_learn_done_v1";

  function loadDone() {
    try {
      return JSON.parse(localStorage.getItem(PROGRESS_KEY) || "{}");
    } catch {
      return {};
    }
  }

  window.SplitBrainProgress = {
    load: loadDone,
    markDone(lessonId) {
      const state = loadDone();
      state[lessonId] = true;
      try {
        localStorage.setItem(PROGRESS_KEY, JSON.stringify(state));
      } catch {
        /* ignore storage restrictions */
      }
      renderNav();
    },
  };

  function renderNav() {
    const header = document.getElementById("site-nav");
    if (!header) return;
    const base = header.dataset.base || ".";
    const current = header.dataset.current || "";
    const done = loadDone();

    const items = [
      { id: "index", label: "Старт", href: `${base}/index.html` },
      { id: "0001", label: "1. Vault и HMAC", href: `${base}/lessons/0001-vault-and-crypto.html` },
      { id: "0002", label: "2. Приватность", href: `${base}/lessons/0002-privacy-and-tokens.html` },
      { id: "0003", label: "3. Отказы L0–L4", href: `${base}/lessons/0003-refusal-ladder.html` },
      { id: "0004", label: "4. DAG и пруфы", href: `${base}/lessons/0004-dag-and-receipts.html` },
      { id: "cheatsheet", label: "Шпаргалка", href: `${base}/reference/cheatsheet.html` },
    ];

    const links = items
      .map((item) => {
        const cls = [];
        if (item.id === current) cls.push("active");
        if (done[item.id]) cls.push("done");
        return `<a href="${item.href}" class="${cls.join(" ")}">${item.label}</a>`;
      })
      .join("");

    header.innerHTML = `
      <div class="topbar-inner">
        <a class="brand" href="${base}/index.html">splitbrain-sim // guide</a>
        <nav class="nav-links" aria-label="Навигация по курсу">${links}</nav>
      </div>
    `;
  }

  document.addEventListener("DOMContentLoaded", renderNav);
})();
