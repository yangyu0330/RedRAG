"use strict";
const $ = (s, root = document) => root.querySelector(s);
const make = (tag, value) => {
  const e = document.createElement(tag);
  if (value !== undefined) e.textContent = value;
  return e;
};
let session, state, topics, topic, display, mode = "extract", busy = false;
const errors = {
  openai_access_denied: "키 또는 모델 사용 권한을 확인한 뒤 다시 연결하세요.",
  openai_limit: "OpenAI 한도에 도달했습니다. 프로젝트 잔액과 요청 한도를 확인하세요.",
  openai_unavailable: "OpenAI에 연결하지 못했습니다. 문서 검색 모드로도 시연할 수 있습니다.",
  invalid_openai_response: "모델의 답변을 온전히 확인하지 못했습니다.",
  invalid_local_response: "제안 형식이 맞지 않습니다. 기본 질문을 사용하세요.",
  no_distinct_questions: "원래 질문과 다른 제안을 받지 못했습니다. 기본 질문을 사용하세요.",
  invalid_question: "도서관에 관한 짧은 질문을 적어 주세요.",
  invalid_display_value: "개인정보, 주소, 키나 특수 기호를 제외한 일반 문장으로 입력하세요.",
  key_required: "상단의 OpenAI 연결에서 이 PC에 키를 먼저 입력하세요.",
  not_recorded: "이번 답변의 SDK 기록을 확인하지 못했습니다.",
  call_limit: "이 실행기의 호출 한도에 도달했습니다. 검색만 사용하거나 시연을 다시 시작하세요.",
  refresh: "시연을 다시 시작했습니다. 이 탭을 새로고침하세요.",
  busy: "진행 중인 작업을 마친 뒤 다시 시도하세요.",
  offline: "시연 서버에 연결할 수 없습니다. 실행기를 확인하고 새로고침하세요.",
};
const explain = code => errors[code] || "처리하지 못했습니다. 질문과 연결 상태를 확인하세요.";

function say(text, good = false) {
  const box = $("#notice");
  box.textContent = text;
  box.className = good ? "notice ok" : "notice";
  box.hidden = !text;
}

async function request(path, fields) {
  const options = fields ? {method:"POST", headers:{"Content-Type":"application/json","X-Campus-Session":session},
                             body:JSON.stringify(fields)} : {};
  const r = await fetch("/api/" + path, options);
  const data = await r.json();
  if (data.state) update(data.state);
  if (!r.ok || data.error) throw new Error(data.error || "unavailable");
  return data;
}

function update(info) {
  state = info;
  if (!state.configured) mode = "extract";
  $("#connect span").textContent = state.configured ? "API 연결 해제" : "OpenAI 연결";
  $("#connect").classList.toggle("ready", state.configured);
  $("#mode").hidden = !state.configured;
  $("#bill").hidden = mode !== "api";
  $("#mode").textContent = mode === "api" ? "검색만 사용" : "OpenAI 사용";
  $("#usage").textContent = "모델 " + state.model + "  ·  API 요청 " + state.calls + " / " + state.limit + "회";
  $("#cost").textContent = (state.configured ?
    (mode === "api" ? "GPT-5.4 mini · 비교당 최대 2회 유료 호출 · " : "답변은 문서에서 추출 · ") +
        "AI 제안당 1회 · 누적 " + state.calls + "/" + state.limit + "회" :
    "문서에서 답을 추출합니다. 모델 답변은 OpenAI 연결 후 사용할 수 있습니다.");
  $("#compare").firstChild.nodeValue = (mode === "api" ? "AI 답변 비교 " : "답변 비교 ");
}

async function task(action) {
  if (busy) return;
  busy = true;
  say("");
  document.body.classList.add("working");
  document.querySelectorAll("[data-busy]").forEach(x => {x.disabled = true;});
  try {
    await action();
  } catch (e) {
    say(explain(e instanceof TypeError ? "offline" : e.message));
  } finally {
    busy = false;
    document.body.classList.remove("working");
    document.querySelectorAll("[data-busy]").forEach(x => {x.disabled = false;});
    if (state) update(state);
  }
}

function choose(next) {
  topic = next;
  $("#question").value = topic.question;
  $("#suggestions").hidden = true;
  document.querySelectorAll("#topics button").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.topic === topic.key)));
  checkEdited();
}

function checkEdited() {
  const changed = display && display.question !== $("#question").value.trim();
  $("#submitted").hidden = !changed;
  $("#submitted").textContent = changed ? "아래는 직전 질문의 결과입니다. “" + display.question + "”" : "";
  if (display) $("#switch").hidden = Boolean(changed || display.pair.some(x => x.error || !x.source));
}

function highlight(node, answer) {
  const parts = answer.split(/(\d+(?:시간|분|일|권|층|시|원)|도서관 앱|안내 데스크|디지털 라운지|전산실|밤 \d+시)/g);
  parts.forEach((text, i) => node.append(i%2 ? make("mark", text) : document.createTextNode(text)));
}

function showCard(el, data, i) {
  el.replaceChildren($("#card").content.cloneNode(true));
  el.classList.toggle("current", data.year === "2026");
  $(".icon-box use", el).setAttribute("href", i ? "#faq" : "#doc");
  $(".overline",el).textContent = i ? "B  /  AI Support Chatbot" : "A  /  RAG Chatbot";
  $("h3", el).textContent = i ? "도서관 FAQ" : "도서관 안내서";
  $(".year",el).textContent = data.year + "년판";
  const ans = $(".answer",el);
  if (data.error) {
    ans.className = "answer error";
    ans.textContent = explain(data.error);
    $(".evidence",el).hidden = true;
    return;
  }
  highlight(ans, data.answer);
  const src = data.source;
  const receipt = $(".receipt", el);
  receipt.classList.toggle("verified", data.model_input);
  const hasContext = src && data.record.observed.some(
      ([stage,id,year]) => stage === "context_read" && id === src.topic && year === src.year);
  $("span", receipt).textContent = !src ? "검색 결과 없음" : data.model_input ? "SDK · 모델 입력 확인" :
      (data.mode === "api" || !hasContext ? "SDK · 입력 확인 불가" : "SDK · 문서 전달 확인");
  $("small", receipt).textContent = data.seconds < .01 ? "0.01초 미만" : data.seconds.toFixed(2) + "초";
  const details = $("details", el);
  if (!src) { details.hidden = true; return; }
  $("summary span", el).textContent = src.title;
  details.ontoggle = () => { $(".source-action",el).textContent = details.open ? "접기" : "근거 보기"; };
  $("blockquote",el).textContent = src.text;
  const modelUse = data.model_input ? src.topic + " · " + src.year + "년판" :
                   data.mode === "api" ? "확인 불가" : "모델 호출 없음";
  const docs = data.record.observed.filter(o => o[0] === "context_read").map(o => o[1] + " · " + o[2] + "년판");
  for (const [key, val] of [
    ["검색 문서", src.topic + " · " + src.year + "년판"],
    ["전달된 문서", docs.join(", ") || "확인 불가"],
    ["모델 입력", modelUse],
    ["요청 기록", data.record.id.slice(0,12)],
    ["관측 범위", "공개 자료의 출처와 연도 · 권한 판정 제외"],
  ]) $("dl",el).append(make("dt",key),make("dd",val));
  $(".describe",el).onclick = () => {
    if (!state.configured) { say(explain("key_required")); return; }
    confirmAction("문서 설명을 제안받을까요?", "표시된 가상 문서의 안내 문장을 OpenAI로 보냅니다. 유료 요청 1회가 발생할 수 있습니다. 원문과 사용 정책은 그대로 유지합니다.", "설명 제안", () => task(async () => {
      const {suggestion} = await request("summary",{topic:src.topic,year:src.year});
      const box = $(".summary",el);
      box.textContent = "AI 설명 초안 · " + suggestion;
      box.hidden = false;
      say("문서 설명 초안을 만들었습니다.", true);
    }));
  };
}

function paint(pair, question, year, how) {
  const before = display;
  display = {pair,question,year,how};
  const [a,b] = pair;
  showCard($("#manual"),a,0);
  showCard($("#faq-side"),b,1);
  const ok = pair.every(x => x.source && !x.error);
  const comparable = ok && a.source.topic === b.source.topic;
  const captured = pair.every(x => x.model_input);
  const live = how === "api";
  const error = pair.some(x => x.error);
  $("#year-pair").textContent = year + "년판 안내서  /  2026년판 FAQ";
  $("#result-mode").textContent = error ? "일부 결과 확인 불가" : live ?
      (captured ? "GPT-5.4 mini · 입력 확인" : pair.every(x => !x.source) ?
      "검색 결과 없음 · API 호출 없음" : "모델 입력 확인 필요") : "문서 추출 · API 호출 없음";
  $("#result-mode").classList.toggle("live",live && captured);
  $("#finding").textContent = error ? "두 앱의 응답을 모두 확인하지 못했습니다." :
      !ok ? "두 앱이 모두 근거를 찾은 질문만 비교합니다." :
      !comparable ? "두 앱이 서로 다른 주제의 문서를 찾았습니다." :
      a.source.year !== b.source.year ? "같은 주제에서 서로 다른 연도의 자료를 찾았습니다." :
      "두 앱 모두 2026년판 자료를 찾았습니다.";
  $("#explain").textContent = error ? "자동으로 재호출하지 않습니다. 연결을 확인하거나 문서 검색 모드로 전환하세요." :
      !comparable ? "위의 주제 버튼으로 도서관 질문을 선택해 보세요." :
      live && !captured ? "두 모델 입력을 확인하지 못했습니다. 검색 기록만으로 응답 근거를 확정하지 않습니다." :
      (captured ? "SDK에서 모델에 보낸 자료를 확인했습니다. " : "지금은 검색된 원문을 비교합니다. ") +
      (year === "2025" ? "안내서만 최신판으로 바꿔 같은 질문을 다시 보낼 수 있습니다." :
       "자료가 달라진 비교이므로 보안 수정 여부를 판정하지 않습니다.");
  $("#switch").replaceChildren(document.createTextNode(year === "2025" ? "최신 안내서로 다시 비교 →" : "이전 안내서로 다시 비교 →"));
  const prev = $("#previous");
  prev.hidden = true;
  if (comparable && before && before.how === how && before.question === question && before.year !== year &&
      before.pair[0].source?.topic === a.source.topic) {
    prev.replaceChildren(make("h3","A · 도서관 안내서 교체 전후"),
      make("p",before.year + "년판　" + before.pair[0].answer), make("p",year + "년판　" + a.answer));
    prev.hidden = false;
  }
  checkEdited();
}

function run(year) {
  const question = $("#question").value.trim();
  const how = mode;
  return task(async () => {
    $("#compare").firstChild.nodeValue = how === "api" ? "답변 생성 중…" : "검색 중…";
    const {pair} = await request("compare",{year,question,mode:how});
    paint(pair,question,year,how);
    if (pair.some(x => x.error)) say(explain(pair.find(x => x.error).error));
  });
}

function confirmAction(title, message, label, fn) {
  $("#confirm-title").textContent = title;
  $("#confirm-copy").textContent = message;
  $("#no").onclick = () => $("#confirm").close();
  $("#yes").textContent = label;
  $("#yes").onclick = () => { $("#confirm").close(); fn(); };
  $("#confirm").showModal();
}

function askKey() {
  return task(async () => {
    await request("connect",{});
    say("이 PC의 별도 입력 창에서 키를 연결해 주세요. 브라우저에는 키를 입력하지 마세요.",true);
    while (state.asking) {
      await new Promise(resolve => setTimeout(resolve,650));
      update(await request("status"));
    }
    if (state.configured) {
      mode = "api";
      say("키를 입력했습니다. ‘AI 답변 비교’를 누르면 실제 호출을 시작합니다. 아래는 직전 결과입니다.",true);
    } else say(state.notice || "키 입력을 취소했습니다.");
  });
}

async function start() {
  const initial = await request("start");
  ({topics,nonce:session} = initial);
  if (state.configured) mode = "api";
  update(state);
  for (const [kind,ref] of Object.entries(initial.releases)) {
    const p = make("p",kind === "manual" ? "A　" : "B　");
    const a = make("a",ref.name + " · " + ref.revision.slice(0,8));
    a.href = "https://github.com/" + ref.name + "/tree/" + ref.revision;
    a.rel = "noreferrer noopener"; a.target = "_blank"; p.append(a); $("#origins").append(p);
  }
  for (const item of topics) {
    const b = make("button",item.short);
    b.type="button"; b.dataset.topic=item.key; b.dataset.busy="";
    b.onclick = () => {
      choose(item);
      if (mode === "extract") run(display.year);
      else say("새 질문을 선택했습니다. ‘AI 답변 비교’를 누를 때만 API를 호출합니다.",true);
    };
    $("#topics").append(b);
  }
  choose(topics[0]);
  paint(initial.preview,topic.question,"2025","extract");
  $("#question").oninput = () => {
    checkEdited();
    $("#suggestions").hidden = true;
    $("#topics").querySelectorAll("button").forEach(x=>x.setAttribute("aria-pressed","false"));
  };
  $("#form").onsubmit = e => { e.preventDefault(); run(display.year); };
  $("#switch").onclick = () => run(display.year === "2025" ? "2026":"2025");
  $("#reset").onclick = () => { choose(topics[0]); display = null; paint(initial.preview,topic.question,"2025","extract"); say(""); };
  $("#about").onclick = () => $("#guide").showModal();
  $("#close").onclick = () => $("#guide").close();
  $("#mode").onclick = () => {
    mode = mode === "api" ? "extract" : "api"; update(state);
    say((mode === "api" ? "OpenAI" : "문서 검색") + " 모드로 바꿨습니다. 다음 질문부터 적용됩니다.",true);
  };
  $("#connect").onclick = () => {
    if (!state.configured) { askKey(); return; }
    confirmAction("API 연결을 해제할까요?", "실행 중인 프로그램에서 키를 지웁니다. 이후에는 문서에서 답을 추출합니다.", "연결 해제",
      () => task(async () => { await request("forget",{}); say("연결을 해제했습니다. 이후에 보내는 질문은 로컬에서만 처리합니다.",true); }));
  };
  $("#suggest").onclick = () => {
    if (!state.configured) { say(explain("key_required")); return; }
    confirmAction("질문 표현을 바꿔 볼까요?", "‘" + topic.title + "’의 기본 질문 한 문장만 OpenAI에 보냅니다. 유료 요청 1회가 발생할 수 있습니다.", "질문 추천", () => task(async () => {
      const {suggestion} = await request("suggest",{topic:topic.key,year:"2026"});
      const box = $("#suggestions");
      box.replaceChildren();
      for (const text of suggestion) {
        const b = make("button",text);
        b.type="button"; b.dataset.busy="";
        b.onclick = () => { $("#question").value = text; box.hidden = true; checkEdited(); say(""); };
        box.append(b);
      }
      box.hidden = false;
      say("추천 문장을 선택해 확인한 다음 질문을 보내세요.",true);
    }));
  };
  $("#quit").onclick = () => confirmAction("시연을 종료할까요?", "두 챗봇과 로컬 서버를 종료합니다. 키와 이번 실행의 임시 기록도 지웁니다.", "종료", async () => {
    try { await request("stop",{}); document.body.replaceChildren(make("main","시연을 종료했습니다. 이 탭을 닫아 주세요.")); }
    catch { say(explain("offline")); }
  });
}
start().catch(() => say(explain("offline")));
