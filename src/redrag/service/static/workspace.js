"use strict";

function parseSDKPermissions(raw, known) {
  const rows = raw.replace(/^\uFEFF/, "").trim().split(/\r?\n/);
  const fields = line => line.split(",").map(cell => cell.trim().replace(/^"([^"]*)"$/, "$1"));
  if (fields(rows.shift()).join(",") !== "doc_id,version,permission" || rows.length > known.size) {
    throw new Error("양식의 첫 줄과 행 수를 확인하세요.");
  }
  const seen = new Set();
  const data = new Map();
  rows.forEach((line, index) => {
    const cells = fields(line);
    const [doc, version, choice] = cells;
    const key = JSON.stringify([doc, version]);
    if (cells.length !== 3 || !known.has(key) || seen.has(key) ||
        !["", "allow", "read", "deny"].includes(choice)) {
      throw new Error((index + 2) + "행의 문서, 버전, 중복 여부와 권한 값을 확인하세요.");
    }
    seen.add(key);
    if (choice) data.set(key, choice);
  });
  if (!data.size) throw new Error("작성한 기준이 없습니다. 권한 열을 채워 주세요.");
  return data;
}

function fillEmptyRules(groups, category, choice) {
  if (!["allow", "read", "deny"].includes(choice)) return 0;
  let filled = 0;
  for (const group of groups.values()) {
    if (category && group.dataset.docGroup !== category) continue;
    if (group.querySelector("input:checked")) continue;
    group.querySelector('input[value="' + choice + '"]').checked = true;
    filled++;
  }
  return filled;
}

function bindSDKPolicy(form) {
  const upload = form.querySelector("[data-sdk-csv]");
  const message = form.querySelector("[data-sdk-csv-status]");
  const groups = new Map();
  const progress = form.querySelector("[data-sdk-count]");
  const owner = form.closest("form");
  const submitting = () => {
    const busy = owner.querySelector("[data-sdk-csv]:disabled");
    owner.querySelectorAll('button[type="submit"]').forEach(button => { button.disabled = Boolean(busy); });
  };
  form.querySelectorAll("fieldset").forEach(group => {
    groups.set(JSON.stringify([group.dataset.docId, group.dataset.docVersion]), group);
  });
  const count = () => {
    const remaining = groups.size - form.querySelectorAll('input:checked').length;
    progress.textContent = remaining ? "선택할 문서 " + remaining + "개" : "모든 문서의 기준을 선택했습니다.";
  };
  count();
  form.addEventListener("change", count);
  const bulk = form.querySelector("[data-sdk-fill]");
  if (bulk) {
    bulk.hidden = false;
    const button = bulk.querySelector("button");
    const choice = bulk.querySelector("[data-sdk-choice]");
    const category = bulk.querySelector("[data-sdk-group]");
    const note = form.querySelector("[data-sdk-filled]");
    bulk.addEventListener("change", () => { button.disabled = !choice.value || upload.disabled; });
    button.addEventListener("click", () => {
      if (upload.disabled) return;
      const updated = fillEmptyRules(groups, category.value, choice.value);
      note.textContent = updated ? updated + "개를 채웠습니다. 기존 선택은 유지했습니다." : "채울 빈 항목이 없습니다.";
      count();
    });
  }
  upload.addEventListener("change", async () => {
    const file = upload.files[0];
    if (!file) return;
    upload.disabled = true;
    if (bulk) bulk.querySelector("button").disabled = true;
    submitting();
    try {
      if (file.size > 65536) throw new Error("64 KB 이하의 권한표를 선택하세요.");
      const decisions = parseSDKPermissions(await file.text(), groups);
      for (const [key, group] of groups) {
        // Unspecified rows require an explicit decision even on a second import.
        for (const radio of group.querySelectorAll("input")) radio.checked = radio.value === decisions.get(key);
      }
      message.textContent = decisions.size + "개를 채웠습니다. 내용을 검토한 뒤 확정하세요.";
      if (bulk) form.querySelector("[data-sdk-filled]").textContent = "";
      count();
    } catch (error) {
      message.textContent = "반영하지 않았습니다. " + error.message;
    } finally {
      upload.disabled = false;
      if (bulk) bulk.querySelector("button").disabled = !bulk.querySelector("[data-sdk-choice]").value;
      submitting();
      upload.value = "";
    }
  });
}

function bindQuestionForm(form) {
  const actions = form.querySelector("[data-question-actions]");
  const maximum = Number(form.dataset.questionForm);
  const inputs = Array.from(form.querySelectorAll('input[type="checkbox"]'));
  const counter = form.querySelector("[data-question-count]");
  const update = () => {
    const n = inputs.filter(item => item.checked).length;
    counter.textContent = n + "개 선택 · 최대 " + maximum + "개" +
      (n >= maximum ? " · 다른 질문을 고르려면 먼저 선택을 해제하세요." : "");
    inputs.forEach(item => { item.disabled = !item.checked && n >= maximum; });
  };
  actions.hidden = false;
  form.addEventListener("change", update);
  actions.querySelector("[data-question-first]").addEventListener("click", () => {
    inputs.forEach(item => { item.checked = false; });
    Array.from(form.querySelectorAll("fieldset")).slice(0, maximum).forEach(block => {
      block.querySelector("input").checked = true;
    });
    update();
  });
  actions.querySelector("[data-question-clear]").addEventListener("click", () => {
    inputs.forEach(item => { item.checked = false; });
    update();
  });
  update();
}

function initWorkspace() {
  document.querySelectorAll("[data-question-form]").forEach(bindQuestionForm);
  document.querySelectorAll("[data-link-watch]").forEach(node => {
    let edited = false;
    const label = node.querySelector('[role="status"]');
    const waiting = label.textContent;
    document.addEventListener("input", () => { edited = true; });
    async function refresh() {
      if (document.visibilityState === "visible") {
        try {
          const response = await fetch(node.dataset.linkWatch, {mode:"same-origin", redirect:"error", cache:"no-store"});
          if (!response.ok) throw new Error();
          const {stamp, now} = await response.json();
          const expired = Array.from(document.querySelectorAll("[data-request-deadline]"))
            .some(item => now > Number(item.dataset.requestDeadline));
          if (expired || (stamp && stamp !== node.dataset.stamp)) {
            if (!edited) { window.location.reload(); return; }
            label.textContent = expired ? "결과 수신 기한이 지났습니다. 입력을 마치고 새로고침하세요."
                                        : "새 기록이 도착했습니다. 입력을 마치고 새로고침하세요.";
            return;
          }
          if (label.textContent !== waiting) label.textContent = waiting;
        } catch {
          label.textContent = "연결 또는 로그인 상태를 확인하세요.";
        }
      }
      window.setTimeout(refresh, 3000);
    }
    window.setTimeout(refresh, 1800);
  });
  document.querySelectorAll(".nav-toggle").forEach(button => {
    button.hidden = false;
    button.addEventListener("click", () => {
      button.setAttribute("aria-expanded", String(button.getAttribute("aria-expanded") !== "true"));
    });
    button.parentElement.addEventListener("keydown", event => {
      if (event.key === "Escape" && button.getAttribute("aria-expanded") === "true") {
        button.setAttribute("aria-expanded", "false");
        button.focus();
      }
    });
  });
  document.querySelectorAll("[data-sdk-policy]").forEach(bindSDKPolicy);
  document.querySelectorAll("[data-sdk-copy]").forEach(button => {
    button.addEventListener("click", async () => {
      const code = button.parentNode.querySelector("code");
      try {
        await navigator.clipboard.writeText(code.textContent);
        button.textContent = "복사됨";
      } catch {
        window.getSelection().selectAllChildren(code);
        button.textContent = "선택됨";
      }
      window.setTimeout(() => { button.textContent = "복사"; }, 2200);
    });
  });
  document.querySelectorAll(".sample-toggle").forEach(group => group.hidden = false);
  document.querySelectorAll("[data-example]").forEach(button => button.addEventListener("click", () => {
    const example = button.closest(".example");
    const after = button.dataset.example === "after";
    example.classList.toggle("fixed", after);
    example.querySelectorAll("button").forEach(item => item.setAttribute("aria-pressed", String(button === item)));
    example.querySelector("[data-transmission]").textContent = after ? "차단됨" : "전달됨";
    example.querySelector("[data-outcome]").textContent = after ?
      "이 요청은 기준 충족 · AI에 문서가 전달되기 전에 차단됐습니다." :
      "정책 위반 · 답변을 거절했지만 AI가 이미 문서를 받았습니다.";
  }));
  document.addEventListener("invalid", event => {
    for (let node = event.target.parentElement; node; node = node.parentElement) {
      if (node.tagName === "DETAILS") node.open = true;
    }
  }, true);
  document.querySelectorAll(".table-wrap table").forEach(table => {
    const headers = table.querySelectorAll("thead th");
    if (headers.length < 4) return;
    table.classList.add("responsive");
    table.querySelectorAll("tbody tr").forEach(row => {
      Array.from(row.cells).forEach((cell, i) => cell.dataset.label = headers[i]?.textContent || "");
    });
  });
}

if (typeof document !== "undefined") initWorkspace();
