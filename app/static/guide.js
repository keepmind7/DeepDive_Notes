// 사용법: 노트에서 뽑은 AI의 명령·옵션과 잘 쓰는 법. 뽑기·합치기는 app/guide.py가 하고 여기서는 찾고 거르고 복사하는 일만 한다.
// 고르는 차례: 어느 AI(Claude·GPT·Gemini) → 그 AI의 무엇(Claude Code·Claude 앱) → 명령·요령 → 주제
// $·api·esc·ico·enterPlace 같은 공통 함수는 index.html에 있다.
const GU_KINDS = { "명령": "명령·옵션", "요령": "잘 쓰는 법" };
// AI마다 카드의 app 이름: [하는 일, 여는 곳, 찾기에 쓰는 다른 이름]
const GU_AIS = {
  "Claude": { "Claude Code": ["내 컴퓨터의 파일을 직접 만들고 고칩니다.", "터미널, VS Code, Claude 데스크톱 앱의 Code 탭", "클로드 코드"],
              "Claude 앱": ["묻고 답하고, 자료를 읽히고, Gmail 같은 앱을 연결합니다.", "claude.ai, 데스크톱·휴대폰 앱", "클로드 앱"] },
  "GPT": { "Codex": ["내 컴퓨터의 파일을 직접 만들고 고칩니다.", "터미널, VS Code, Codex 앱", "코덱스 gpt 지피티"],
           "ChatGPT": ["묻고 답하고, 그림을 만들고, 자료를 찾습니다.", "chatgpt.com, 데스크톱·휴대폰 앱", "챗gpt 챗지피티"] },
  "Gemini": { "Gemini": ["묻고 답하고, Google 문서·메일과 함께 씁니다.", "gemini.google.com, 휴대폰 앱", "제미나이"],
              "Antigravity": ["내 컴퓨터의 파일을 직접 만들고 고칩니다.", "터미널(agy), Antigravity 앱", "안티그래비티 제미나이"] },
  "어느 AI나": { "공통": ["AI를 바꿔도 그대로 통하는 요령", "", ""] },
};
const GU_COMMON = "어느 AI나";
const GU_WHERE = { "대화창": "대화창에 입력", "터미널": "터미널에 입력", "화면": "화면에서 고르기", "단축키": "키보드로 누르기", "설정 파일": "설정 파일에 적기" };
const guView = { ai: localStorage.getItem("guideAi") in GU_AIS ? localStorage.getItem("guideAi") : "Claude", kind: "명령", q: "", app: "", topic: "" };
const guIn = (ai) => (c) => c.app in GU_AIS[ai];
const GU_ALIAS = Object.fromEntries(Object.values(GU_AIS).flatMap(Object.entries).map(([app, [, , alias]]) => [app, alias]));
let gu = null, guTimer = 0, guJobHtml = "", guTop = null;   // guTop: 노트를 보고 돌아왔을 때 다시 갈 자리
const saveGuTop = () => { if (place === "guide" && guTop !== null) guTop = $("content").scrollTop; };

async function showGuide() {
  const top = place === "guide" ? 0 : guTop || 0;   // 이미 이 화면이면 맨 위로
  guTop = null;
  enterPlace("guide");
  guJobHtml = "";
  $("content").innerHTML = `<div class="phead"><h1>사용법</h1><span class="muted num" id="guInfo"></span></div>
    <div class="guais" id="guAis" role="group" aria-label="어느 AI의 사용법을 볼지"></div>
    <div class="guapps" id="guApps" role="group" aria-label="그 AI의 무엇을 볼지"></div>
    <div class="tbbar"><div class="seg" id="guKind" role="group" aria-label="볼 것"></div>
      <div class="search">${ico("search")}<input id="guSearch" type="search" class="field" aria-label="사용법 찾기" placeholder="명령·하고 싶은 일로 찾기" autocomplete="off" value="${esc(guView.q)}"></div>
      <button type="button" class="btn line side-open" id="guSideOpen">${ico("list")}<span></span></button></div>
    <div id="guJob" role="status"></div>
    <section id="guBody">${LOADING}</section>`;
  const side = $("placeSide"), app = $("app");
  side.setAttribute("aria-label", "사용법 주제");
  side.innerHTML = `<button type="button" class="btn main side-close" id="guSideClose"></button><div class="tbside" id="guSide"></div>`;
  const closeSide = () => { app.classList.remove("list-shown"); $("guSideOpen")?.focus(); };
  $("guSideClose").addEventListener("click", closeSide);
  side.onkeydown = (e) => { if (e.key === "Escape" && app.classList.contains("list-shown")) closeSide(); };
  $("guSideOpen").addEventListener("click", () => { app.classList.add("list-shown"); $("guSideClose").focus(); });
  const pick = (e) => {
    const b = e.target.closest("[data-f]");
    if (!b) return;
    const { f, v } = b.dataset;
    guView[f] = guView[f] === v && (f === "app" || f === "topic") ? "" : v;   // 거르기는 켜진 것을 다시 누르면 꺼진다
    if (f === "ai") { localStorage.setItem("guideAi", v); guView.app = ""; if (b.dataset.kind) guView.kind = b.dataset.kind; }
    if (f === "app" || f === "ai" && !b.dataset.kind) guFit();
    if (f === "ai" || f === "kind") guView.topic = "";   // 주제 이름은 종류마다 다르다
    drawGuide();
    guFocus(f, v);
    $("content").scrollTop = 0;
  };
  for (const id of ["guSide", "guAis", "guApps", "guKind", "guBody"]) $(id).addEventListener("click", pick);
  $("guSearch").addEventListener("input", (e) => { guView.q = e.target.value; drawGuide(); });
  $("content").querySelector("#guBody").addEventListener("click", (e) => {
    const b = e.target.closest("[data-copy]");
    if (b) copyMarkdown(b.dataset.copy, b, true);
    if (e.target.closest("[data-gu-reset]")) { Object.assign(guView, { q: "", app: "", topic: "" }); $("guSearch").value = ""; drawGuide(); $("guSearch").focus(); }
  });
  $("guJob").addEventListener("click", (e) => {
    const act = e.target.closest("[data-gu]")?.dataset.gu;
    if (act) api(`/api/guide/${act}`, { method: "POST" }).then(loadGuide, (err) => toast({ kind: "err", title: "사용법을 모으지 못했습니다", body: err.message }));
  });
  loadList();   // 목록의 선택 표시 해제
  await loadGuide();
  if (place !== "guide") return;
  if (gu?.cards.length) { guFit(); drawGuide(); }
  $("content").scrollTop = guTop = top;
  $("content").addEventListener("scroll", saveGuTop, { passive: true });
}

const guFocus = (f, v) => document.querySelector(`#app [data-f="${f}"][data-v="${CSS.escape(v)}"]`)?.focus({ preventScroll: true });

// 고른 곳에 지금 종류(명령·요령)가 하나도 없으면 있는 쪽을 보여 준다 ('어느 AI나'에는 요령만 있다)
function guFit() {
  const mine = gu.cards.filter((c) => guIn(guView.ai)(c) && (!guView.app || c.app === guView.app));
  if (mine.length && !mine.some((c) => c.kind === guView.kind)) Object.assign(guView, { kind: mine[0].kind, topic: "" });
}

// 카드를 받아 그린다. 모으는 동안에는 몇 초마다 다시 받는다
async function loadGuide() {
  clearTimeout(guTimer);
  let next;
  try { next = await api("/api/guide"); }
  catch (err) {
    if (!$("guBody")) return;
    if (gu) guTimer = setTimeout(loadGuide, 5000);
    else $("guBody").innerHTML = failHtml(err);
    return;
  }
  if (!$("guBody")) return;   // 그사이 다른 화면으로 갔다
  const same = gu && $("guBody").dataset.n === String(next.cards.length) && gu.pending === next.pending;
  gu = next;
  drawGuideJob();
  if (!same) redrawInPlace();
  if (gu.job.running) guTimer = setTimeout(loadGuide, 3000);
}

function drawGuideJob() {
  const { job, pending, notes, cards, calls, old } = gu, some = cards.length > 0;
  const cost = `Claude가 노트 요약을 읽고 뽑습니다. 구독 사용량을 씁니다 (약 ${calls}번에 나눠 읽음).`;
  const btn = (act, label, cls = "main") => `<div class="actions"><button type="button" class="btn ${cls}" data-gu="${act}">${label}</button></div>`;
  let html = "";
  if (job.running) html = `<div class="status"><span class="spinner"></span><div class="body"><strong>노트를 읽고 있습니다 (${job.total}개 중 ${job.done}개)</strong>
      <div class="muted">읽는 대로 아래에 나타납니다. 다른 화면으로 가도 계속됩니다.</div></div>${btn("stop", "그만하기", "line")}</div>`;
  else if (job.error) html = `<div class="status">${ico("warn")}<div class="body"><strong>모으다가 멈췄습니다</strong><div class="muted">${esc(job.error)}</div></div>${btn("collect", "이어서 모으기")}</div>`;
  else if (pending) html = `<div class="status"><div class="body"><strong>${some ? old ? `예전에 모은 노트 ${old}개를 다시 읽으면 ChatGPT와 쓰는 곳까지 나뉩니다` : `아직 읽지 않은 노트가 ${pending}개 있습니다` : `노트 ${pending}개에서 AI 쓰는 법을 모읍니다`}</strong>
      <div class="muted">${cost}${some ? "" : " 한 번 모은 뒤에는 새 노트가 정리될 때마다 저절로 더해집니다."}</div></div>${btn("collect", some ? old ? "다시 모으기" : "이어서 모으기" : "모으기 시작")}</div>`;
  if (guJobHtml !== html) {
    const had = $("guJob").contains(document.activeElement);
    $("guJob").innerHTML = guJobHtml = html;
    if (had) $("guJob").querySelector("button")?.focus();
  }
  $("guInfo").textContent = some ? `노트 ${notes - pending + (old || 0)}개에서 모음` : "";
}

// 모으는 동안 새 카드가 끼어들어도 읽던 줄, 펼친 노트 목록, 키보드 위치를 그대로 둔다
function redrawInPlace() {
  const box = $("content"), el = document.activeElement, was = el?.closest?.(".gurow, [data-f]");
  const rows = () => [...$("guBody").querySelectorAll(".gurow")], y = (r) => r.getBoundingClientRect().top;
  const read = box.scrollTop > 0 && rows().find((r) => r.getBoundingClientRect().bottom > box.getBoundingClientRect().top + 48);
  const at = read && y(read), open = rows().filter((r) => r.querySelector("details[open]")).map((r) => r.dataset.k);
  const nth = was?.dataset.k && [...was.querySelectorAll("a, button, summary")].indexOf(el);
  drawGuide();
  const row = (k) => rows().find((r) => r.dataset.k === k);
  for (const k of open) row(k)?.querySelector("details")?.setAttribute("open", "");
  if (read && row(read.dataset.k)) box.scrollTop += y(row(read.dataset.k)) - at;
  if (was?.dataset.k) row(was.dataset.k)?.querySelectorAll("a, button, summary")[nth]?.focus({ preventScroll: true });
  else if (was) guFocus(was.dataset.f, was.dataset.v);
}

function drawGuide() {
  const terms = guView.q.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const found = gu.cards.filter((c) => {
    const hay = `${c.name} ${c.what} ${c.say} ${c.need} ${c.app} ${GU_ALIAS[c.app]} ${c.notes.map((n) => n.title).join(" ")}`.toLowerCase();
    return terms.every((t) => hay.includes(t));
  });
  const mine = found.filter(guIn(guView.ai)), inApp = mine.filter((c) => !guView.app || c.app === guView.app), kind = inApp.filter((c) => c.kind === guView.kind);
  const n = (list, f, v) => list.filter((c) => !v || c[f] === v).length;
  const btn = (f, v, on, inner, cls = "") => `<button type="button" ${cls && `class="${cls}"`} data-f="${f}" data-v="${esc(v)}" aria-pressed="${on}">${inner}</button>`;
  $("guAis").innerHTML = Object.entries(GU_AIS).map(([ai, apps]) =>
    btn("ai", ai, guView.ai === ai, `<b data-ai="${ai}">${ai}</b> <span class="num">${found.filter(guIn(ai)).length}</span><small>${ai === GU_COMMON ? apps["공통"][0] : Object.keys(apps).join(" · ")}</small>`)).join("");
  const apps = GU_AIS[guView.ai];
  $("guApps").hidden = guView.ai === GU_COMMON;
  $("guApps").innerHTML = Object.entries(apps).map(([app, [does, open]]) => {
    const has = gu.cards.some((c) => c.app === app);
    return btn("app", app, guView.app === app, `<b>${app}</b> <span class="num">${has ? n(mine, "app", app) : "노트에 아직 없음"}</span><small>${does}</small><small>여는 곳: ${open}</small>`, has ? "" : "none");
  }).join("");
  $("guKind").innerHTML = Object.entries(GU_KINDS).map(([k, label]) =>
    btn("kind", k, guView.kind === k, `${label} <span class="num">${n(inApp, "kind", k)}</span>`)).join("");
  $("guKind").hidden = guView.ai === GU_COMMON && !gu.cards.some((c) => c.app === "공통" && c.kind === "명령");   // 고를 것이 요령뿐이다
  const topics = gu.topics[guView.kind];
  $("guSide").innerHTML = `<h2>주제</h2>${["", ...topics].map((t) => { const k = n(kind, "topic", t); return k || !t || guView.topic === t
    ? btn("topic", t, guView.topic === t, `<span>${esc(t || "모든 주제")}</span><small class="num">${k}</small>`, "tbf") : ""; }).join("")}`;
  const rows = kind.filter((c) => !guView.topic || c.topic === guView.topic);
  $("guSideOpen").lastElementChild.textContent = guView.topic || "주제 고르기";
  $("guSideClose").textContent = `${rows.length}개 보기`;
  $("guBody").dataset.n = gu.cards.length;
  // 다른 AI나 다른 종류로 건너가는 단추
  const jump = (ai, k, text) => `<button type="button" class="btn line sm" data-f="ai" data-v="${ai}" data-kind="${k}">${text}</button>`;
  const common = n(gu.cards, "app", "공통");
  const more = guView.kind === "요령" && guView.ai !== GU_COMMON && common && !terms.length ? jump(GU_COMMON, "요령", `어느 AI에서나 통하는 요령 ${common}개 보기`) : "";
  // 찾는 말이 있을 때: 지금 보는 곳 말고 어디에 더 있나
  const at = !terms.length ? "" : Object.keys(GU_AIS).flatMap((ai) => Object.keys(GU_KINDS).map((k) => {
    const m = ai === guView.ai && k === guView.kind && !guView.app && !guView.topic ? 0 : found.filter((c) => c.kind === k && guIn(ai)(c)).length;
    return m ? jump(ai, k, `${ai} · ${GU_KINDS[k]} ${m}개`) : "";
  })).join(" ").trim();
  const none = () => !terms.length && !guView.topic ? `<div class="empty">${guView.app || guView.ai}만의 ${GU_KINDS[guView.kind]}은 아직 노트에 없습니다. ${more}</div>`
    : `<div class="empty">여기에는 맞는 것이 없습니다. ${at && `다른 곳에는 있습니다. ${at}`} <button type="button" class="btn line sm" data-gu-reset>모두 보기</button></div>`;
  $("guBody").innerHTML = (rows.length && at ? `<div class="guat">다른 곳에도 있습니다. ${at}</div>` : "") + Object.keys(apps).flatMap((app) => topics.map((t) => {
    const part = rows.filter((c) => c.app === app && c.topic === t);
    return part.length ? `<h2 class="tbgroup">${guView.ai === GU_COMMON ? "" : `<b data-ai="${guView.ai}">${app}</b>`}<span>${esc(t)}</span><small class="num">${part.length}개</small></h2>${part.map(guideRow).join("")}` : "";
  })).join("") + (rows.length && more ? `<div class="empty">${more}</div>` : "") || (gu.cards.length ? none()
      : gu.pending || gu.job.running ? "" : `<div class="empty">${gu.notes ? "정리한 노트에 AI 쓰는 법이 없습니다. " : "아직 노트가 없습니다. "}Claude나 GPT를 다룬 영상·글을 넣으면 거기 나온 명령과 잘 쓰는 법을 여기에 모아 볼 수 있습니다.</div>`);
  $("content").querySelector(".tbbar").hidden = $("guAis").hidden = $("guSide").hidden = !gu.cards.length;   // 찾거나 거를 것이 없을 때
  if (!gu.cards.length) $("guApps").hidden = true;
}

function guideRow(c) {
  const copy = (text, what) => `<button type="button" class="btn sm" data-copy="${esc(text)}" title="${what} 복사" aria-label="${what} 복사: ${esc(c.name)}">${ico("copy")}</button>`;
  const typed = ["대화창", "터미널"].includes(c.where) || c.where === "설정 파일" && !/[가-힣]/.test(c.name);   // 메뉴와 단축키는 칠 수 없다
  const code = (s) => esc(s).replace(/`([^`]+)`/g, "<code>$1</code>");
  const src = (n) => `<a href="#${esc(n.id)}" data-open="${esc(n.id)}">${esc(n.title)}</a>${n.at ? ` <small class="num">${esc(n.at)}</small>` : ""}`;
  const [first, ...more] = c.notes;
  return `<article class="gurow" data-k="${esc(`${c.app}|${c.name}|${c.kind === "명령" ? "" : first.id}`)}">
    <h3>${typed ? `<code>${c.name.split(" ").map((w) => `<span>${esc(w)}</span>`).join(" ")}</code>${copy(c.name, "명령")}` : esc(c.name)}${GU_WHERE[c.where] ? `<small>${GU_WHERE[c.where]}</small>` : ""}</h3>
    <div class="gutext"><p>${code(c.what)}</p>
      ${c.say ? `<div class="gusay"><span><small>${c.kind === "명령" ? "예시" : "이렇게 말하기"}</small>${esc(c.say)}</span>${copy(c.say, "예시")}</div>` : ""}
      ${c.need ? `<p class="guneed">먼저 필요한 것: ${code(c.need)}</p>` : ""}
      ${more.length ? `<details class="tbmore"><summary>${ico("right", "s")}나온 노트 ${c.notes.length}개</summary>${c.notes.map((n) => `<div class="gusrc">${src(n)}</div>`).join("")}</details>`
        : `<div class="gusrc">${src(first)}</div>`}</div></article>`;
}
