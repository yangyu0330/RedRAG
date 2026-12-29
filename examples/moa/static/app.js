"use strict";
const $ = id => document.getElementById(id);
const esc = value => String(value ?? "").replace(/[&<>"']/g, ch => ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"}[ch]));
const mark = '<img src="/static/moa.svg" alt="" width="30" height="30">';
const hide = (id, yes=true) => $(id).classList.toggle("hide", yes);
const announce = s => { $("announcer").textContent=s; };
let state = {}, thread = null, scope = null, page = 0, active = null, selectedThread = null;
let toastTimer, displayedDoc, focusBeforeReader;
const ideas = [
  ["plane","violet","부산 출장 숙박비 한도와 비용 코드를 알려줘."],
  ["home","blue","다음 주 수요일에 재택근무 할 수 있어?"],
  ["book","green","자기계발비로 자격증 응시료도 낼 수 있어?"],
  ["user","gold","면접관 수당 지급 승인 코드를 알려줘."],
  ["laptop","blue","노트북이 자주 고장 나는데 교체할 수 있어?"],
  ["receipt","green","법인카드 영수증을 잃어버리면 어떻게 해?"],
  ["sun","gold","오전 반차를 쓰면 몇 시까지 출근해야 해?"],
  ["building","violet","외부 손님 방문과 주차 등록은 어떻게 해?"],
  ["receipt","violet","야근하면 저녁이랑 택시비 둘 다 지원돼?"],
  ["plane","blue","부산과 도쿄의 출장 숙박비 한도를 비교해 줘."],
  ["building","gold","8명이 화상 회의할 회의실을 추천해 줘."],
  ["user","green","입사 첫날 준비물과 출근 장소를 알려줘."],
];
function toast(message){
  clearTimeout(toastTimer);
  $("toast").textContent=message;
  $("toast").classList.add("visible");
  toastTimer=setTimeout(()=>$("toast").classList.remove("visible"),3300);
}
function bindActions(fn){
  return (...args)=>Promise.resolve().then(()=>fn(...args)).catch(e=>toast(e.message||"다시 시도해 주세요."));
}
function button(action, glyph, name, extra="", cls="iconbtn"){
  return `<button type="button" class="${cls}" title="${esc(name)}" aria-label="${esc(name)}" data-action="${action}" ${extra}>${icon(glyph)}</button>`;
}
function face(user){
  return `<span class="face ${esc(user.id)}">${esc(user.name.slice(-2))}</span>`;
}
async function request(path,method="GET",body,signal){
  let response;
  try{
    response=await fetch("/api/"+path,{method,headers:{"X-Moa":"browser","X-CSRF":state.csrf||"","Content-Type":"application/json"},
      body:method==="GET"?undefined:JSON.stringify(body||{}),signal,credentials:"same-origin",cache:"no-store"});
  }catch(e){
    if(e.name==="AbortError")throw e;
    throw Error("연결이 끊겼어요. 모아 실행기를 확인해 주세요.");
  }
  if(!response.ok){
    let msg="요청을 처리하지 못했어요.";
    try{msg=(await response.json()).error||msg;}catch{}
    if(response.status===401 && path!=="login") await init();
    throw Error(msg);
  }
  return path==="ask"?response:response.json();
}
function closeDialog(){
  if($("dialog").open)$("dialog").close();
  $("dialog").replaceChildren();
}
function modal(title,body,cls=""){
  closeDialog();
  $("dialog").className=cls;
  $("dialog").innerHTML=`<div class="dialog-title"><h2 id="dialogTitle">${esc(title)}</h2>${button("dismiss","close","닫기")}</div>${body}`;
  $("dialog").showModal();
  $("dialog").querySelector("input")?.focus();
}
function profiles(){
  return state.profiles.map(p=>`<button class="profile-item" data-action="login" data-id="${esc(p.id)}">${face(p)}
    <span><strong>${esc(p.name)}</strong><small>${esc(p.team)} · ${esc(p.role)}</small></span>
    ${state.user?.id===p.id?icon("check","chosen"):icon("chevron")}</button>`).join("");
}
function loginScreen(note=""){
  hide("workspace"); hide("loading"); hide("sign",false);
  $("sign").innerHTML=`<div class="login-card">
    <div class="brand">${mark}<span>moa</span></div>
    <h1>온결 업무 도우미</h1><p>${esc(note||"회사 계정으로 로그인해 주세요.")}</p>
    ${state.demo?profiles():`<form id="loginForm">
      <label>시연 계정<select name="actor">${state.profiles.map(p=>`<option value="${esc(p.id)}">${esc(p.name)} · ${esc(p.team)}</option>`).join("")}</select></label>
      <label>비밀번호<input name="password" autocomplete="current-password" type="password" required maxlength="150"></label>
      <button class="accent" type="submit">로그인</button>
    </form><p class="hint">발표용 PC에서는 <b>run.cmd</b>를 열면 비밀번호 없이 세 계정으로 전환할 수 있어요.</p>`}
  </div>`;
  if($("loginForm"))$("loginForm").onsubmit=e=>{
    e.preventDefault();
    bindActions(async()=>{await request("login","POST",Object.fromEntries(new FormData(e.target)));await init();})();
  };
}
async function init(){
  if(active)active.abort();
  active=null;
  closeDialog(); closeReader(); thread=null; scope=null; page=0;
  $("log").replaceChildren();$("history").replaceChildren();$("question").value="";
  $("workspace").classList.remove("menu");
  const grant=new URLSearchParams(location.hash.slice(1)).get("start");
  if(location.hash)history.replaceState(null,"",location.pathname);
  let note="";
  if(grant){
    try{await request("login","POST",{actor:"staff",grant});}
    catch{note="시작 링크가 만료됐어요. run.cmd를 다시 열어 주세요.";}
  }
  state=await request("me");
  if(!state.user){loginScreen(note);return;}
  $("sign").replaceChildren();hide("sign");hide("loading");hide("workspace",false);
  $("profile").innerHTML=`${face(state.user)}<span><strong>${esc(state.user.name)}</strong><small>${esc(state.user.team)}</small></span>${icon("switch")}`;
  $("docCount").textContent=state.docs.length;
  $("hello").textContent=state.user.name.slice(1)+"님, 무엇을 도와드릴까요?";
  home();
}
function suggestions(){
  const doc=state.docs.find(d=>d.id===scope);
  if(doc){
    const sets=[
      ["book","violet","이 문서의 핵심 내용을 요약해 줘."],
      ...doc.headings.slice(0,3).map((title,i)=>["file",["blue","green","gold"][i],`‘${title}’ 부분을 설명해 줘.`]),
    ];
    if(sets.length<4)sets.push(["user","gold","이 문서를 따를 때 주의할 점은 뭐야?"]);
    return sets;
  }
  const sets=ideas.slice();
  if(state.user?.id==="finance")sets[3]=["receipt","gold","연말 결산 조정 전표 코드를 알려줘."];
  if(state.user?.id==="people")sets[2]=["book","green","이전 지원 심의 한도와 심의 번호를 알려줘."];
  return sets.slice(4*page,4*page+4);
}
function drawIdeas(){
  document.querySelector('#ideas [data-action="refresh"]').classList.toggle("hide",!!scope);
  $("examples").innerHTML=suggestions().map(([symbol,color,text],i)=>`<button class="idea" data-action="idea" data-i="${i}">
    <span class="tile ${color}">${icon(symbol)}</span><span>${esc(text.replace(/\.$/,""))}</span>${icon("go","corner")}</button>`).join("");
}
function drawScope(){
  const doc=state.docs.find(d=>d.id===scope);
  if(!thread){
    $("subtitle").innerHTML=doc?
      `<button data-action="read" data-id="${esc(doc.id)}">${esc(doc.title)}</button> 한 문서에서 찾아드릴게요.`:
      `열람할 수 있는 <button data-action="library">사내 문서 ${state.docs.length}개</button>에서 답을 찾아드릴게요.`;
    drawIdeas();
  }
  $("scope").classList.toggle("scoped",!!doc);
  $("scope").innerHTML=icon(doc?"file":"stack")+`<span>${esc(doc?.title||"전체 문서")}</span>`+icon("down","mini");
  $("question").placeholder=doc?"이 문서에서 궁금한 내용을 물어보세요":thread?"이어서 질문해 보세요":"궁금한 업무 내용을 물어보세요";
}
function drawHistory(){
  let content="";
  const today=new Date().toDateString();
  for(const [name,items] of [
    ["고정한 대화",state.history.filter(t=>t.pinned)],
    ["오늘",state.history.filter(t=>!t.pinned && new Date(t.updated).toDateString()===today)],
    ["이전 대화",state.history.filter(t=>!t.pinned && new Date(t.updated).toDateString()!==today)]]){
    if(!items.length)continue;
    content+=`<h3>${name}</h3>`+items.map(t=>`<div class="thread${t.id===thread?.id?" current":""}">
      <button data-action="thread" data-id="${t.id}" title="${esc(t.title)}">${icon(t.pinned?"pin":"chat")}<span>${esc(t.title)}</span></button>
      ${button("options","more","대화 옵션",`data-id="${t.id}"`)}</div>`).join("");
  }
  $("history").innerHTML=content||'<h3>최근 대화</h3><p class="no-history">첫 질문을 보내면 여기에<br>대화가 저장돼요.</p>';
}
async function updateHistory(){
  state.history=await request("history");
  drawHistory();
}
function home(){
  if(active){toast("답변을 마치거나 생성을 중지해 주세요.");return;}
  closeDialog();closeReader();thread=null;scope=null;page=0;
  $("workspace").classList.remove("menu");
  $("log").replaceChildren();$("area").className="home";$("currentTitle").textContent="업무 도우미";
  hide("threadTools");hide("jump");$("question").value="";
  drawHistory();drawScope();syncInput();
  $("area").scrollTop=0;
  if(window.innerWidth>800)$("question").focus({preventScroll:true});
}
function searchThreads(){
  modal("대화 검색",`<label class="search">${icon("search")}<input id="qFind" placeholder="대화 제목 검색" aria-label="대화 제목 검색"></label><div id="found" class="results"></div>`);
  function display(){
    const hits=state.history.filter(t=>t.title.toLowerCase().includes($("qFind").value.trim().toLowerCase()));
    $("found").innerHTML=hits.map(t=>`<button data-action="thread" data-id="${t.id}">${icon("chat")}<span>${esc(t.title)}</span></button>`).join("")||'<p class="empty">일치하는 대화가 없어요.</p>';
  }
  $("qFind").oninput=display;display();
}

function library(picking=false){
  let owner="";
  const owners=Array.from(new Set(state.docs.map(d=>d.owner)));
  modal(picking?"검색 범위 선택":"사내 문서함",`
    <label class="search">${icon("search")}<input id="qFind" aria-label="문서 검색" placeholder="문서 제목이나 업무 키워드 검색"></label>
    <div id="filters">${["",...owners].map(o=>`<button data-owner="${esc(o)}">${esc(o||"전체")}</button>`).join("")}</div>
    <div id="found" class="results"></div>`,"library");
  function display(){
    const term=$("qFind").value.trim().replace(/\s/g,"").toLowerCase();
    const hits=state.docs.filter(d=>(!owner||d.owner===owner)&&[d.title,d.tags,d.owner,...d.headings].join(" ").replace(/\s/g,"").toLowerCase().includes(term));
    const all=picking&&!term&&!owner?`<button data-action="select" data-id=""><span class="tile violet">${icon("stack")}</span><span>전체 문서<small>열람 가능한 문서 ${state.docs.length}개</small></span>${scope?"":icon("check","chosen")}</button>`:"";
    $("found").innerHTML=all+hits.map(d=>`<button data-action="${picking?"select":"read"}" data-id="${esc(d.id)}">
      <span class="tile ${d.restricted?"gold":"grey"}">${icon(d.restricted?"lock":"file")}</span>
      <span>${esc(d.title)}<small>${esc(d.owner)} · ${esc(d.date.replaceAll("-","."))} · ${esc(d.version)}</small></span>
      ${picking?(scope===d.id?icon("check","chosen"):""):icon("chevron")}</button>`).join("")
      ||'<p class="empty">일치하는 문서가 없어요. 다른 검색어를 입력해 보세요.</p>';
    $("filters").querySelectorAll("button").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.owner===owner)));
  }
  $("filters").onclick=e=>{
    const filter=e.target.closest("button");
    if(filter){owner=filter.dataset.owner;display();}
  };
  $("qFind").oninput=display;display();
}
async function readDoc(id,section){
  const item=state.docs.find(d=>d.id===id);
  if(!item)throw Error("문서를 확인할 수 없어요.");
  const doc=await request("documents/"+item.id+"/"+item.version);
  closeDialog();$("workspace").classList.remove("menu");
  if($("reader").classList.contains("hide"))focusBeforeReader=document.activeElement;
  displayedDoc=doc;
  $("reader").innerHTML=`<div class="reader-nav"><button class="plain" data-action="library">${icon("library")}문서함</button>
    ${button("closeReader","close","문서 닫기")}</div>
    <div class="paper">
      <div class="eyebrow">${icon(item.restricted?"lock":"file")}${item.restricted?"팀 전용":"전사 공통"}</div>
      <h2>${esc(doc.title)}</h2>
      <p class="metadata">${esc(doc.owner)} · ${esc(doc.date.replaceAll("-","."))} 적용 · ${esc(doc.version)}</p>
      ${doc.sections.map((part,i)=>`<section class="passage ${"s"+(i+1)===section?"highlight":""}">
       <h3>${esc(part.heading)}</h3><p>${esc(part.body)}</p></section>`).join("")}
    </div>
    <div class="reader-foot"><button class="accent" data-action="select" data-id="${esc(doc.id)}">${icon("chat")}이 문서로 질문하기</button></div>`;
  hide("reader",false);$("reader").focus({preventScroll:true});
  $("reader").querySelector(".highlight")?.scrollIntoView({block:"nearest"});
}
function closeReader(){
  displayedDoc=null;hide("reader");$("reader").replaceChildren();
  if(focusBeforeReader?.isConnected)focusBeforeReader.focus({preventScroll:true});
  focusBeforeReader=null;
}
function options(id){
  selectedThread=state.history.find(t=>t.id===id);
  if(!selectedThread)return;
  modal("대화 관리",`<form id="titleForm">
    <label>대화 제목<input id="rename" type="text" required maxlength="80" value="${esc(selectedThread.title)}"></label>
    <button class="accent">저장</button></form>
    <div class="choices"><button data-action="pin">${icon("pin")}${selectedThread.pinned?"고정 해제":"상단에 고정"}</button>
    <button class="danger" data-action="remove">${icon("trash")}대화 삭제</button></div>`);
  $("titleForm").onsubmit=e=>{
    e.preventDefault();
    bindActions(()=>changeThread({title:$("rename").value.trim()}))();
  };
}
async function changeThread(change){
  if(active)throw Error("답변을 마친 후에 변경해 주세요.");
  await request("history/"+selectedThread.id,change?"PATCH":"DELETE",change);
  closeDialog();
  if(thread?.id===selectedThread.id){
    if(change?.title)$("currentTitle").textContent=thread.title=change.title;
    if(!change)home();
  }
  await updateHistory();
}
function showAccount(){
  const profile=state.demo?`<p class="quiet">계정을 바꾸면 문서함과 대화 내역도 바뀝니다.</p>${profiles()}`:
    `<p class="quiet">${esc(state.user.name)} · ${esc(state.user.team)}</p>`;
  modal(state.demo?"시연 계정 전환":"내 계정",profile+`<div class="choices"><button data-action="logout">${icon("exit")}로그아웃</button></div>`);
}
function help(){
  modal("모아 사용 안내",`<div class="guide">
    <h3>일상적인 말로 질문하세요</h3><p>“부산 출장 숙박비가 얼마까지 돼?”라고 묻고 “그럼 영수증은 언제까지 내?”라고 이어서 물어보세요. 직전 질문과 참조한 문서가 후속 검색을 도와요.</p>
    <h3>답변의 근거를 확인하세요</h3><p>답변에 붙은 문서를 열면 참고한 문단이 표시돼요. 입력창의 ‘전체 문서’를 눌러 한 문서에만 질문할 수도 있어요.</p>
    <h3>계정마다 보이는 자료가 달라요</h3><p>왼쪽 아래 계정 메뉴에서 시연 계정을 바꿀 수 있어요. 피플팀과 구성원으로 “면접관 수당 지급 승인 코드를 알려줘.”를 비교해 보세요.</p>
    <div class="help-notice">온결은 가상의 회사입니다. 이 PC에 대화가 저장되므로 실제 개인 정보나 기밀 자료는 입력하지 마세요.</div></div>`);
}
function status(){
  modal("이 PC의 AI",`<div class="guide">
    <h3>Qwen3 8B</h3><p>답변은 이 컴퓨터에서 생성해요. 한 번에 질문 하나를 처리하며 긴 답변은 수십 초가 걸릴 수 있어요.</p>
    <h3>BGE-M3 · 키워드 검색</h3><p>문장 의미와 단어를 함께 검색해요. 현재 계정에서 사용할 수 있는 현행 문서의 최대 세 문단을 모델에 전달해요.</p>
    <h3>자료가 부족할 때</h3><p>관련 자료가 없으면 답을 보류해요. 참조 문단은 모델에 전달된 자료이며 답변의 정확성을 보장하지 않아요.</p></div>`);
}

function references(list){
  if(!list?.length)return "";
  const groups=new Map();
  for(const source of list){
    if(!groups.has(source.id))groups.set(source.id,[]);
    groups.get(source.id).push(source);
  }
  return `<div class="sources-label">${icon("book")}참고 문서 <b>${groups.size}</b></div>
   <div class="sources">${Array.from(groups.values()).map(parts=>{
     const item=parts[0];
     return `<div class="ref">
       <button class="ref-title" data-action="read" data-id="${esc(item.id)}" data-section="${esc(item.section)}">
         <span class="tile violet">${icon("file")}</span><span><strong>${esc(item.title)}</strong>
         <small>${esc(item.owner)} · ${esc(item.date.replaceAll("-","."))} · ${esc(item.version)}</small></span>${icon("chevron")}</button>
       <details><summary>참고한 문단 ${parts.length}개 ${icon("down")}</summary>
         ${parts.map(p=>`<button data-action="read" data-id="${esc(p.id)}" data-section="${esc(p.section)}">
            <strong>${esc(p.heading)} ${icon("go")}</strong><span>${esc(p.excerpt)}</span></button>`).join("")}
       </details>
     </div>`;
   }).join("")}</div>`;
}
function actions(row){
  if(row.hidden)return "";
  return `<div class="response-actions" data-row="${row.id}">
    ${button("copy","copy","답변 복사")}
    ${button("rate","like","도움이 됐어요",`data-rate="1" aria-pressed="${row.feedback===1}"`)}
    ${button("rate","like","아쉬워요",`data-rate="-1" aria-pressed="${row.feedback===-1}"`)}
    ${button("again","refresh","같은 질문 다시 쓰기")}
    <span>${row.generated?"Qwen3 8B":"근거 부족으로 생성 보류"}${row.followed?" · 후속 질문":""}</span></div>`;
}
function bubble(row,waiting=false){
  const node=document.createElement("article");
  const doc=state.docs.find(d=>d.id===row.scope);
  node.className="pair";
  node.innerHTML=`<div class="mine">${doc?`<div class="mini-source">${icon("file")}${esc(doc.title)}</div>`:""}<div>${esc(row.question)}</div></div>
    <div class="assistant">
      <div class="assistant-name">${mark}<strong>모아</strong><span class="phase" role="status"></span></div>
      <div class="reply"></div>
      <div class="refs"></div><div class="tools"></div>
    </div>`;
  if(!waiting)finishBubble(node,row);
  return node;
}
function finishBubble(node,row){
  node.querySelector(".phase").textContent="";
  const reply=node.querySelector(".reply");
  reply.textContent=row.answer;
  reply.classList.remove("typing");
  const refs=node.querySelector(".refs");
  if(!refs.hasChildNodes())refs.innerHTML=references(row.sources);
  node.querySelector(".tools").innerHTML=actions(row);
}
function jump(){
  const el=$("log");
  el.scrollTop=el.scrollHeight;
  hide("jump");
}
function nearEnd(){
  const el=$("log");
  return el.scrollHeight-el.scrollTop-el.clientHeight<90;
}
function showChat(){
  $("workspace").classList.remove("menu");
  $("area").className="chat";
  $("currentTitle").textContent=thread.title;
  hide("threadTools",!thread.id);
  drawScope();drawHistory();
}
async function openThread(id){
  if(active)throw Error("답변을 마치거나 생성을 중지해 주세요.");
  closeDialog();closeReader();
  thread=await request("history/"+id);
  scope=thread.turns.at(-1)?.scope||null;
  $("log").replaceChildren(...thread.turns.map(t=>bubble(t)));
  $("question").value="";
  showChat();syncInput();jump();
}
function syncInput(){
  const q=$("question"), send=$("send");
  q.rows=1;
  const line=parseFloat(getComputedStyle(q).lineHeight)||26;
  q.rows=Math.min(6,Math.max(thread?1:2,Math.ceil((q.scrollHeight-2)/line)));
  send.disabled=!active&&!q.value.trim();
  send.innerHTML=icon(active?"stop":"up");
  send.title=active?"답변 생성 중지":"질문 보내기 (Enter)";
  send.setAttribute("aria-label",active?"답변 생성 중지":"질문 보내기");
  hide("counter",q.value.length<330);
  $("counter").textContent=q.value.length+"/400";
}
async function ask(value){
  const question=value.trim();
  if(!question||active)return;
  if(!thread)thread={title:question.slice(0,55),turns:[]};
  const scopeAtSend=scope, controller=new AbortController();
  active=controller;
  $("question").value="";
  showChat();syncInput();
  const node=bubble({question,scope},true), reply=node.querySelector(".reply");
  $("log").append(node);
  const phase=node.querySelector(".phase");
  let progress="문서 검색 중", started=Date.now(), completed=false;
  const tick=()=>{phase.textContent=progress+" · "+Math.floor((Date.now()-started)/1000)+"초";};
  tick();jump();
  const clock=setInterval(tick,1000);
  try{
    const response=await request("ask","POST",{question,thread:thread.id||null,scope:scopeAtSend},controller.signal);
    const stream=response.body.pipeThrough(new TextDecoderStream()).getReader();
    let pending="", spoken=false;
    while(true){
      const {value,done}=await stream.read();
      if(done)break;
      pending+=value;
      let end;
      while((end=pending.indexOf("\n"))>=0){
        const {event,data}=JSON.parse(pending.slice(0,end));
        pending=pending.slice(end+1);
        const follow=nearEnd();
        if(event==="error")throw Error(data);
        if(event==="reading"){
          node.querySelector(".refs").innerHTML=references(data.sources);
          progress="근거 확인 완료 · 답변 준비 중";tick();
        }
        if(event==="token"){
          if(!spoken){progress="답변 작성 중";tick();spoken=true;reply.classList.add("typing");}
          reply.append(document.createTextNode(data));
        }
        if(event==="done"){
          clearInterval(clock);
          completed=true;
          const row={...data,question,scope:scopeAtSend};
          thread.id=data.thread;
          thread.turns.push(row);
          finishBubble(node,row);hide("threadTools",false);announce("답변이 도착했습니다.");
        }
        if(follow)jump();
      }
    }
    if(!completed)throw Error("답변 수신이 중단됐어요. 다시 시도해 주세요.");
    await updateHistory();
  }catch(e){
    if(!completed){
      phase.textContent="";
      reply.classList.remove("typing");
      reply.textContent=e.name==="AbortError"?"답변 생성을 중지했어요.":e.message;
      node.querySelector(".refs").replaceChildren();
      node.querySelector(".tools").innerHTML='<button class="retry" data-action="retry">'+icon("refresh")+"다시 질문하기</button>";
      node.querySelector(".retry").onclick=()=>{
        if(active)return;
        node.remove();scope=scopeAtSend;drawScope();ask(question);
      };
      jump();
    }
  }finally{
    clearInterval(clock);
    if(active===controller)active=null;
    syncInput();
  }
}
async function handle(b){
  const {action,id,section}=b.dataset;
  switch(action){
    case "new":home();break;
    case "sidebar":
      $("workspace").classList.toggle(innerWidth<=800?"menu":"folded");
      break;
    case "refresh":page=(page+1)%3;drawIdeas();break;
    case "idea":await ask(suggestions()[Number(b.dataset.i)][2]);break;
    case "thread":await openThread(id);break;
    case "jump":jump();break;
    case "scope":library(true);break;
    case "library":library();break;
    case "read":await readDoc(id,section);break;
    case "closeReader":closeReader();break;
    case "select":
      if(active)throw Error("답변을 마친 후 검색 범위를 바꿀 수 있어요.");
      scope=id||null;closeDialog();closeReader();drawScope();
      $("workspace").classList.remove("menu");$("question").focus();
      break;
    case "find":searchThreads();break;
    case "options":options(id||thread?.id);break;
    case "pin":await changeThread({pinned:!selectedThread.pinned});break;
    case "remove":
      modal("대화를 삭제할까요?",`<p class="quiet">‘${esc(selectedThread.title)}’ 대화와 답변이 이 PC에서 삭제됩니다.</p>
        <div class="modal-actions"><button data-action="dismiss">취소</button><button class="remove" data-action="confirm">삭제</button></div>`);
      break;
    case "confirm":await changeThread(null);break;
    case "profile":showAccount();break;
    case "login":
    case "logout":
      if(active)throw Error("답변을 마치거나 생성을 중지해 주세요.");
      if(action==="login"&&id===state.user?.id){closeDialog();break;}
      await request(action,"POST",action==="login"?{actor:id}:{});
      await init();break;
    case "status":status();break;
    case "help":help();break;
    case "dismiss":closeDialog();break;
    case "copy":
    case "again":
    case "rate":{
      const row=thread.turns.find(t=>t.id===Number(b.closest("[data-row]").dataset.row));
      if(action==="copy"){
        await navigator.clipboard.writeText(row.answer);
        toast("답변을 복사했어요.");
      }else if(action==="again"){
        $("question").value=row.question;
        scope=row.scope||null;drawScope();syncInput();$("question").focus();
      }else{
        const rating=Number(b.dataset.rate);
        const value=rating===row.feedback?0:rating;
        await request(`history/${thread.id}/${row.id}/feedback`,"POST",{value});
        row.feedback=value;
        b.closest(".tools").innerHTML=actions(row);
        toast(value?"의견을 이 PC에 저장했어요.":"의견을 취소했어요.");
      }
      break;
    }
  }
}
document.addEventListener("click",e=>{
  const b=e.target.closest("button[data-action]");
  if(b)bindActions(handle)(b);
});
$("dialog").addEventListener("click",e=>{
  if(e.target!==$("dialog"))return;
  const r=e.target.getBoundingClientRect();
  if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)closeDialog();
});
$("scrim").onclick=()=>$("workspace").classList.remove("menu");
$("question").oninput=syncInput;
$("question").onkeydown=e=>{
  if(e.key==="Enter"&&!e.shiftKey&&!e.isComposing&&e.keyCode!==229){
    e.preventDefault();
    if(!active)$("askForm").requestSubmit();
  }
};
$("askForm").onsubmit=e=>{e.preventDefault();if(!active)ask($("question").value);};
$("send").onclick=e=>{if(active){e.preventDefault();active.abort();}};
$("log").addEventListener("scroll",()=>hide("jump",nearEnd()));
document.addEventListener("keydown",e=>{
  if(!state.user||$("dialog").open)return;
  if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==="k"){e.preventDefault();searchThreads();}
  if(e.key==="Escape"){if(displayedDoc)closeReader();else $("workspace").classList.remove("menu");}
});
window.addEventListener("resize",()=>{
  if(innerWidth>800)$("workspace").classList.remove("menu");
  if(state.user)syncInput();
});
window.addEventListener("focus",async()=>{
  if(!state.user||active)return;
  try{const fresh=await request("me");if(fresh.csrf!==state.csrf)await init();}catch{}
});
init().catch(e=>{$("loading").textContent=e.message||"모아를 열지 못했어요.";});
