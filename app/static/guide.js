// 사용법: 노트에서 뽑은 AI 도구의 명령·옵션과 잘 쓰는 법. 뽑기·합치기는 app/guide.py가 하고 여기서는 찾고 거르고 복사하는 일만 한다.
// $·api·esc·ico·enterPlace 같은 공통 함수는 index.html에 있다.
const GU_KINDS = { "명령": "명령·옵션", "요령": "잘 쓰는 법" };
const guView = { kind: "명령", q: "", app: "", topic: "" };
let gu = null, guTimer = 0, guJobHtml = "", guTop = null;   // guTop: 노트를 보고 돌아왔을 때 다시 갈 자리
const saveGuTop = () => { if (place === "guide" && guTop !== null) guTop = $("content").scrollTop; };

async function showGuide() {
  const top = place === "guide" ? 0 : guTop || 0;   // 이미 이 화면이면 맨 위로
  guTop = null;
  enterPlace("guide");
  guJobHtml = "";
  $("content").innerHTML = `<div class="phead"><h1>사용법</h1><span class="muted num" id="guInfo"></span></div>
    <div class="tbbar"><div class="seg" id="guKind" role="group" aria-label="볼 것"></div>
      <div class="search">${ico("search")}<input id="guSearch" type="search" class="field" aria-label="사용법 찾기" placeholder="명령·하고 싶은 일로 찾기" autocomplete="off" value="${esc(guView.q)}"></div>
      <button type="button" class="btn line side-open" id="guSideOpen">${ico("list")}<span></span></button></div>
    <div id="guJob" role="status"></div>
    <section id="guBody">${LOADING}</section>`;
  const side = $("placeSide"), app = $("app");
  side.setAttribute("aria-label", "사용법 거르기");
  side.innerHTML = `<button type="button" class="btn main side-close" id="guSideClose"></button><div class="tbside" id="guSide"></div>`;
  const closeSide = () => { app.classList.remove("list-shown"); $("guSideOpen")?.focus(); };
  $("guSideClose").addEventListener("click", closeSide);
  side.onkeydown = (e) => { if (e.key === "Escape" && app.classList.contains("list-shown")) closeSide(); };
  $("guSideOpen").addEventListener("click", () => { app.classList.add("list-shown"); $("guSideClose").focus(); });
  $("guSide").addEventListener("click", (e) => {
    const b = e.target.closest("[data-f]");
    if (!b) return;
    guView[b.dataset.f] = guView[b.dataset.f] === b.dataset.v ? "" : b.dataset.v;   // 켜진 것을 다시 누르면 꺼진다
    drawGuide();
    $("guSide").querySelector(`[data-f="${b.dataset.f}"][data-v="${CSS.escape(b.dataset.v)}"]`)?.focus();
    $("content").scrollTop = 0;
  });
  $("guKind").addEventListener("click", (e) => {
    const kind = e.target.closest("[data-kind]")?.dataset.kind;
    if (!kind) return;
    Object.assign(guView, { kind, topic: "" });   // 주제 이름은 종류마다 다르다
    drawGuide();
    $("guKind").querySelector("[aria-pressed=true]").focus();
  });
  $("guSearch").addEventListener("input", (e) => { guView.q = e.target.value; drawGuide(); });
  $("content").querySelector("#guBody").addEventListener("click", (e) => {
    const b = e.target.closest("[data-copy]");
    if (b) copyMarkdown(b.dataset.copy, b, true);
    if (e.target.closest("[data-gu-reset]")) { Object.assign(guView, { q: "", app: "", topic: "" }); $("guSearch").value = ""; drawGuide(); }
  });
  $("guJob").addEventListener("click", (e) => {
    const act = e.target.closest("[data-gu]")?.dataset.gu;
    if (act) api(`/api/guide/${act}`, { method: "POST" }).then(loadGuide, (err) => toast({ kind: "err", title: "사용법을 모으지 못했습니다", body: err.message }));
  });
  loadList();   // 목록의 선택 표시 해제
  await loadGuide();
  if (place !== "guide") return;
  $("content").scrollTop = guTop = top;
  $("content").addEventListener("scroll", saveGuTop, { passive: true });
}

// 카드를 받아 그린다. 모으는 동안에는 몇 초마다 다시 받는다
async function loadGuide() {
  clearTimeout(guTimer);
  let next;
  try { next = await api("/api/guide"); }
  catch (err) {
    if (!$("guBody")) return;
    if (gu) guTimer = setTimeout(loadGuide, 5000);
    else $("guBody").innerHTML = noticeHtml(`사용법을 불러오지 못했습니다: ${esc(err.message)}`);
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
  const { job, pending, notes, cards, calls } = gu, some = cards.length > 0;
  const cost = `Claude가 노트 요약을 읽고 뽑습니다. 구독 사용량을 씁니다 (약 ${calls}번에 나눠 읽음).`;
  const btn = (act, label, cls = "main") => `<div class="actions"><button type="button" class="btn ${cls}" data-gu="${act}">${label}</button></div>`;
  let html = "";
  if (job.running) html = `<div class="status"><span class="spinner"></span><div class="body"><strong>노트를 읽고 있습니다 (${job.total}개 중 ${job.done}개)</strong>
      <div class="muted">읽는 대로 아래에 나타납니다. 다른 화면으로 가도 계속됩니다.</div></div>${btn("stop", "그만하기", "line")}</div>`;
  else if (job.error) html = `<div class="status">${ico("warn")}<div class="body"><strong>모으다가 멈췄습니다</strong><div class="muted">${esc(job.error)}</div></div>${btn("collect", "이어서 모으기")}</div>`;
  else if (pending) html = `<div class="status"><div class="body"><strong>${some ? `아직 읽지 않은 노트가 ${pending}개 있습니다` : `노트 ${pending}개에서 AI 쓰는 법을 모읍니다`}</strong>
      <div class="muted">${cost}${some ? "" : " 한 번 모은 뒤에는 새 노트가 정리될 때마다 저절로 더해집니다."}</div></div>${btn("collect", some ? "이어서 모으기" : "모으기 시작")}</div>`;
  if (guJobHtml !== html) {
    const had = $("guJob").contains(document.activeElement);
    $("guJob").innerHTML = guJobHtml = html;
    if (had) $("guJob").querySelector("button")?.focus();
  }
  $("guInfo").textContent = some ? `노트 ${notes - pending}개에서 모음` : "";
}

// 모으는 동안 새 카드가 끼어들어도 읽던 줄, 펼친 노트 목록, 키보드 위치를 그대로 둔다
function redrawInPlace() {
  const box = $("content"), el = document.activeElement, was = el?.closest?.(".gurow, [data-kind], [data-f]");
  const rows = () => [...$("guBody").querySelectorAll(".gurow")], y = (r) => r.getBoundingClientRect().top;
  const read = box.scrollTop > 0 && rows().find((r) => r.getBoundingClientRect().bottom > box.getBoundingClientRect().top + 48);
  const at = read && y(read), open = rows().filter((r) => r.querySelector("details[open]")).map((r) => r.dataset.k);
  const nth = was?.dataset.k && [...was.querySelectorAll("a, button, summary")].indexOf(el);
  drawGuide();
  const row = (k) => rows().find((r) => r.dataset.k === k);
  for (const k of open) row(k)?.querySelector("details")?.setAttribute("open", "");
  if (read && row(read.dataset.k)) box.scrollTop += y(row(read.dataset.k)) - at;
  if (was?.dataset.k) row(was.dataset.k)?.querySelectorAll("a, button, summary")[nth]?.focus({ preventScroll: true });
  else if (was) document.querySelector(was.dataset.kind ? `#guKind [data-kind="${was.dataset.kind}"]` : `#guSide [data-f="${was.dataset.f}"][data-v="${CSS.escape(was.dataset.v)}"]`)?.focus({ preventScroll: true });
}

function drawGuide() {
  const terms = guView.q.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const found = gu.cards.filter((c) => {
    const hay = `${c.name} ${c.what} ${c.say} ${c.need} ${c.topic} ${c.app} ${c.notes.map((n) => n.title).join(" ")}`.toLowerCase();
    return terms.every((t) => hay.includes(t));
  });
  const count = (list, f, v) => list.filter((c) => !v || c[f] === v).length;
  $("guKind").innerHTML = Object.entries(GU_KINDS).map(([k, label]) =>
    `<button type="button" data-kind="${k}" aria-pressed="${guView.kind === k}">${label} <span class="num">${count(found.filter((c) => !guView.app || c.app === guView.app), "kind", k)}</span></button>`).join("");
  const kind = found.filter((c) => c.kind === guView.kind);
  // 왼쪽 칸의 숫자: 그 줄을 누르면 보일 개수 (다른 쪽 거르기는 그대로 둔 채)
  const list = (f, title, all, values) => {
    const rest = kind.filter((c) => f === "app" ? !guView.topic || c.topic === guView.topic : !guView.app || c.app === guView.app);
    const row = (v, label) => { const n = count(rest, f, v); return n || !v || guView[f] === v
      ? `<button type="button" class="tbf" data-f="${f}" data-v="${esc(v)}" aria-pressed="${guView[f] === v}"><span>${esc(label)}</span><small class="num">${n}</small></button>` : ""; };
    return `<h2>${title}</h2>${row("", all)}${values.map((v) => row(v, v === "공통" ? "어느 AI나" : v)).join("")}`;
  };
  $("guSide").innerHTML = list("app", "AI", "모든 AI", gu.apps) + list("topic", "주제", "모든 주제", gu.topics[guView.kind]);
  const rows = kind.filter((c) => (!guView.app || c.app === guView.app) && (!guView.topic || c.topic === guView.topic));
  const now = [guView.app, guView.topic].filter(Boolean).join(" · ");
  $("guSideOpen").lastElementChild.textContent = now || "AI·주제 고르기";
  $("guSideClose").textContent = `${rows.length}개 보기`;
  $("guBody").dataset.n = gu.cards.length;
  $("guBody").innerHTML = gu.topics[guView.kind].map((t) => {
    const part = rows.filter((c) => c.topic === t).sort((a, b) => gu.apps.indexOf(a.app) - gu.apps.indexOf(b.app));
    return part.length ? `<h2 class="tbgroup">${esc(t)}<small class="num">${part.length}개</small></h2>${part.map(guideRow).join("")}` : "";
  }).join("") || (gu.cards.length ? `<div class="empty">조건에 맞는 것이 없습니다. <button type="button" class="btn line sm" data-gu-reset>모두 보기</button></div>`
      : gu.pending || gu.job.running ? "" : `<div class="empty">${gu.notes ? "정리한 노트에 AI 도구 쓰는 법이 없습니다. " : "아직 노트가 없습니다. "}Claude Code나 Codex를 다룬 영상·글을 넣으면 거기 나온 명령과 잘 쓰는 법을 여기에 모아 볼 수 있습니다.</div>`);
  $("content").querySelector(".tbbar").hidden = $("guSide").hidden = !gu.cards.length;   // 찾거나 거를 것이 없을 때
}

function guideRow(c) {
  const copy = (text, what) => `<button type="button" class="btn sm" data-copy="${esc(text)}" title="${what} 복사" aria-label="${what} 복사: ${esc(c.name)}">${ico("copy")}</button>`;
  const typed = c.kind === "명령" && !c.name.includes("→") && /^[\/$@!-]|^(claude|codex|agy|gemini)\b|^[A-Z_]+=/.test(c.name);   // 메뉴 이름은 칠 수 없다
  const code = (s) => esc(s).replace(/`([^`]+)`/g, "<code>$1</code>");
  const src = (n) => `<a href="#${esc(n.id)}" data-open="${esc(n.id)}">${esc(n.title)}</a>${n.at ? ` <small class="num">${esc(n.at)}</small>` : ""}`;
  const [first, ...more] = c.notes;
  return `<article class="gurow" data-k="${esc(`${c.app}|${c.name}|${c.kind === "명령" ? "" : first.id}`)}">
    <h3>${typed ? `<code>${c.name.split(" ").map((w) => `<span>${esc(w)}</span>`).join(" ")}</code>${copy(c.name, "명령")}` : esc(c.name)}</h3>
    <div class="gutext"><p>${code(c.what)}</p>
      ${c.say ? `<div class="gusay"><span>${esc(c.say)}</span>${copy(c.say, "예시")}</div>` : ""}
      ${c.need ? `<p class="guneed">먼저 필요한 것: ${code(c.need)}</p>` : ""}
      ${more.length ? `<details class="tbmore"><summary>${ico("right", "s")}나온 노트 ${c.notes.length}개</summary>${c.notes.map((n) => `<div class="gusrc">${src(n)}</div>`).join("")}</details>`
        : `<div class="gusrc">${src(first)}</div>`}</div>
    <span class="badge">${c.app === "공통" ? "어느 AI나" : esc(c.app)}</span></article>`;
}
