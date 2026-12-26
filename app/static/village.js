// 픽셀 마을: 구역마다 섬 하나, 도구마다 정해진 자리 하나. 코인·자리·저장은 app/village.py가 맡고 여기서는 그리고 누르는 일만 한다.
// 차례: 1 값  2 자리  3 땅  4 그림  5 카메라  6 위에 뜨는 글자와 움직임  7 오른쪽 판  8 하는 일  9 누르기와 글쇠  10 시작과 끝
// 크기 단위: 땅의 1칸 = 그림 1픽셀. 땅 위 (x, y)는 화면에서 (x - y, (x + y) / 2)에 온다.
(() => {
"use strict";

// ═════════ 1. 값 ═════════
const WIDE = 5, DX = 36, DY = 50, LOT = 28;   // 섬 하나에 빈 터 다섯 칸, 칸 간격(가로·세로), 빈 터 크기. 세로가 넓은 것은 앞 건물이 뒷자리를 가리지 않게
const RING = 14, GAP = 34, SKEW = 80, CLIFF = 14;   // 섬 둘레, 물길, 한 칸 옆 섬이 뒤로 밀리는 만큼, 섬 높이
const W = WIDE * DX + RING * 2;
const HALL = "회관", KNOW = "기타 지식", EXTRA = "노트 밖 도구";
const ZID = { extra: EXTRA, hall: HALL, know: KNOW };   // 서버가 쓰는 이름 → 화면 이름
// 구역: [줄, 칸, 상징물, 바닥색, 줄눈색, 팻말색, 언제 쓰나, 나무]. 줄과 칸은 늘 같다 (도구가 늘어도 섬이 자리를 바꾸지 않는다)
const ZONES = {
  [KNOW]:             [0, 1, "library",  0xe3c08f, 0xd3ab74, "#74492b", "도구가 없는 노트", "autumn"],
  [EXTRA]:            [0, 2, "extra",    0x9fdacb, 0x86c7b6, "#1f6470", "노트에 없는데 깔린 것", "palm"],
  "프론트엔드·디자인":   [1, 0, "ui",       0xffc9b3, 0xf0b098, "#a83560", "화면 만들 때", "cherry"],
  "백엔드·개발":        [1, 1, "server",   0x7389b8, 0x6379aa, "#2b57a0", "서버·데이터 만들 때", "pine"],
  "영상·음악":         [1, 2, "video",    0xf08f78, 0xdc7a64, "#a3292f", "영상·소리 만들 때", "palm"],
  "게임·3D":          [1, 3, "game",     0x9a8be0, 0x8879d0, "#4b3a9b", "게임 만들 때", "tree"],
  "AI 모델":          [2, 0, "ai",       0xd3c4f5, 0xbfade8, "#59489c", "모델을 고르거나 돌릴 때", "pine"],
  "코딩 에이전트":      [2, 1, "agent",    0x6cc7ab, 0x57b397, "#17614e", "AI에게 코딩 시킬 때", "tree"],
  "작업 방식·스킬 모음": [2, 2, "work",     0xb4de78, 0x9fcb62, "#3a702a", "AI에게 일하는 법을 줄 때", "tree"],
  "기억·토큰 절약":     [2, 3, "memory",   0xf0c4e4, 0xdfadd1, "#83428f", "AI 기억과 사용량을 아낄 때", "cherry"],
  "웹 자료·브라우저":   [3, 1, "web",      0xf9e4a0, 0xe9d083, "#0d6873", "웹에서 찾고 읽을 때", "palm"],
  "업무 자동화·앱 연결": [3, 2, "auto",     0xc3ccd4, 0xaeb9c3, "#7a5400", "다른 앱과 이을 때", "autumn"],
  "보안·원격":         [3, 3, "security", 0xaabd9d, 0x96aa88, "#4a505a", "지키거나 멀리서 쓸 때", "pine"],
  "PC·생활 도구":      [3, 4, "pc",       0xffc170, 0xeeac56, "#964708", "내 컴퓨터에서 바로 쓸 때", "autumn"],
  [HALL]:             [4, 2, "",         0xc3e68c, 0xb0d676, "#2d3f38", "마을 소식과 코인", "tree"],
  "기타":             [4, 3, "etc",      0xdcdcaa, 0xcacb93, "#56622a", "아직 구역을 못 정한 것", "tree"],
};
const BANDS = [["마을", [HALL, KNOW, EXTRA, "기타"]], ["만들기", 1], ["AI", 2], ["연결·생활", 3]];
const KINDS = { "스킬": ["skill", "AI에게 주는 방법서"], "플러그인": ["plugin", "묶음으로 더하는 기능"], "MCP": ["mcp", "AI를 다른 앱에 잇는 선"], "오픈소스": ["open", "직접 받아 쓰는 프로그램"] };
const FOOT = { dock: 26, sail: 26, pier: 24, crate: 9, tree: 4, pine: 4, cherry: 4, palm: 4, autumn: 4, bush: 5, rock: 5, lamp: 3, cat: 8, bench: 9, board: 10, windmill: 13, boat: 6 };   // 그림 밑이 자리 가운데보다 내려오는 만큼
const ZOOMS = [["전체", 0], ["구역", 2], ["가까이", 3]];
const won = (n) => Number(n || 0).toLocaleString("ko-KR");
const cutName = (s, n) => [...s].length > n ? [...s].slice(0, n - 1).join("") + "…" : s;
const hash = (s) => { let h = 7; for (const c of s) h = Math.imul(h ^ c.charCodeAt(0), 16777619) >>> 0; return (h ^ (h >>> 13)) >>> 0; };
const media = (q) => matchMedia(q);
const DARK = media("(prefers-color-scheme: dark)"), CALM = media("(prefers-reduced-motion: reduce)"), PHONE = media("(max-width: 760px)");
const mem = { get: (k) => { try { return localStorage.getItem("village-" + k); } catch { return null; } }, set: (k, v) => { try { localStorage.setItem("village-" + k, v); } catch { /* 저장이 막힌 브라우저 */ } } };
const moving = () => !CALM.matches || mem.get("motion") === "on";

let V = null, tools = new Map(), root = null, map, top2d, ui = {};   // 서버 자료, 키 → 도구, 화면 요소들
let L = null, items = [], T = { x: 0, y: 0, s: 1 };   // 자리, 그릴 것들(뒤에서 앞으로), 지금 카메라
const st = { kind: "", query: "", unused: false, sel: null, hover: null, deco: null, spot: null, panel: "", undo: null, busy: false, sail: null };   // sail: 배가 움직이는 모습 {phase: out·sea·back, t0, step, error}

// ═════════ 2. 자리 ═════════
function readData(v) {
  V = v; tools = new Map();
  const idle = new Set(v.idle), tried = new Set(v.tried);
  const add = (t, key, zone) => {
    const state = t.installed.length ? (idle.has(key) ? "idle" : tried.has(key) ? "used" : "unknown") : t.status === "안 맞음" ? "no" : "lot";
    tools.set(key, { ...t, key, zone, state, kind: (KINDS[t.type] || KINDS["오픈소스"])[0], notes: t.sources.length });
  };
  for (const t of v.tools) add(t, t.key, t.theme);
  for (const t of v.extra) add({ ...t, installed: t.where, sources: [], installs: [], desc: "", url: "" }, `extra:${t.name.toLowerCase()}`, EXTRA);
}
const days = (t) => t.last_used ? Math.max(0, Math.round((new Date().setHours(0, 0, 0, 0) - new Date(t.last_used + "T00:00")) / 864e5)) : 999;
const recent = (t) => t.state === "used" && days(t) <= 14;
const ago = (t) => { const d = days(t); return d === 0 ? "오늘" : d === 1 ? "어제" : `${d}일 전`; };
const words = (t) => t.state === "idle" ? "한 번도 안 씀" : t.state === "unknown" ? "사용 기록 없음"
  : t.state === "used" ? (t.uses ? `${t.uses}번 씀 · ${ago(t)}` : "써 봄") : t.status || "설치 안 함";
const seenIn = (t) => t.notes ? `노트 ${t.notes}개` : "외부에서 찾음";
const zoneId = (name) => Object.keys(ZID).find((z) => ZID[z] === name) || name;
const isle = (name) => V.game?.islands?.[zoneId(name)];   // 섬 레벨 {level, xp, from, next, parts}. 회관은 없다
const rowCol = (name, n) => { const p = n + (name === HALL ? 3 : 2); return [p / WIDE | 0, p % WIDE]; };
/* 이 자리에 이 꾸미기를 놓으면 수입이 느는 도구들. 규칙은 village.py의 _deco_gain과 같다: 같은 꾸미기는 도구 하나에 한 번만 */
function reached(type, name, n, skip) {
  const s = V.game.shop.find((x) => x.type === type), near = (m) => {
    const [r, c] = rowCol(name, m);
    return [...tools.values()].filter((t) => { const [z, k] = home(t.key), [a, b] = rowCol(z, k), i = Math.abs(a - r), j = Math.abs(b - c); return z === name && t.state !== "idle" && t.state !== "no" && (t.installed.length || !s.built) && (!s.reach || (Math.max(i, j) === 1 && (s.reach === 8 || !i || !j))); });
  };
  const had = new Set(V.game.decos.filter((d) => d.type === type && d.id !== skip && (ZID[d.zone] || d.zone) === name).flatMap((d) => near(d.n)).map((t) => t.key));
  return near(n).filter((t) => !had.has(t.key));
}
const home = (key) => V.seats[key] && [ZID[V.seats[key][0]] || V.seats[key][0], V.seats[key][1]];

/* 섬 자리. 같은 줄의 섬은 깊이가 같고, 가장 많이 찬 섬에 빈 줄 하나를 더한 만큼만 앞으로 자란다 */
function layout(mode) {
  const last = {}, isl = new Map();
  for (const t of tools.values()) { const [z, n] = home(t.key); last[z] = Math.max(last[z] ?? -1, n); }
  last[KNOW] = Math.ceil(V.knowledge.length / 10) - 1;
  for (const d of V.game?.decos || []) { const z = ZID[d.zone] || d.zone; last[z + "+"] = Math.max(last[z + "+"] ?? -1, d.n); }
  const names = Object.keys(ZONES).filter((n) => n !== "기타" || last[n] >= 0 || last[n + "+"] >= 0);
  const skip = (n) => n === HALL ? 3 : 2;   // 뒷줄 왼쪽 두 칸은 상징물, 회관은 안내판까지 세 칸
  const rowsOf = (n) => Math.max(Math.ceil(((last[n] ?? -1) + 1 + skip(n)) / WIDE) + 1, Math.ceil(((last[n + "+"] ?? -1) + 1 + skip(n)) / WIDE), n === HALL ? 3 : 2);
  const depth = (band) => Math.max(...names.filter((n) => ZONES[n][0] === band).map(rowsOf), 2);
  if (mode === "phone") names.unshift(...names.splice(names.indexOf(HALL), 1));
  const bandY = [0]; for (let b = 0; b < 4; b++) bandY.push(bandY[b] + depth(b) * DY + RING * 2 + GAP);
  let px = 0, py = 0;
  names.forEach((name, i) => {
    const [band, col, land, ground, line, sign, when, tree] = ZONES[name], rows = depth(band), h = rows * DY + RING * 2;
    let x = 0, y = 0;
    if (mode === "wide") { x = col * (W + GAP); y = bandY[band] - col * SKEW; }
    else {   // 휴대폰: 한 줄에 섬 하나, 좌우로 번갈아
      if (i % 2) { px += W + GAP; py += 70; } else if (i) { const before = isl.get(names[i - 1]); py = before.y + before.h + GAP; px = py + (isl.get(names[0]).x - isl.get(names[0]).y); if (px < before.x - W) px = before.x; }
      x = px; y = py;
    }
    const cells = [];
    for (let j = 0; j < rows; j++) for (let k = 0; k < WIDE; k++) if (j || k >= skip(name)) cells.push([x + RING + k * DX, y + RING + j * DY]);
    isl.set(name, { name, zone: zoneId(name), lv: isle(name)?.level ?? 5, x, y, h, rows, cells, land, ground, line, sign, when, tree, busy: Math.max(1, Math.ceil(((last[name] ?? -1) + 1 + skip(name)) / WIDE)), used: new Set() });   // busy: 도구가 선 줄 수. 그 앞은 정원
  });
  let u0 = 1e9, u1 = -1e9, v0 = 1e9, v1 = -1e9;
  for (const s of isl.values()) { u0 = Math.min(u0, s.x - s.y - s.h); u1 = Math.max(u1, s.x + W - s.y); v0 = Math.min(v0, (s.x + s.y) / 2); v1 = Math.max(v1, (s.x + W + s.y + s.h) / 2); }
  const M = 60, U = Math.floor(u0) - M, Y = Math.floor(v0) - 120;
  return { mode, isl, bandY, U, V: Y, w: Math.ceil(u1 - U) + M, h: Math.ceil(v1 - Y) + CLIFF + 60, box: [u0 - U, v0 - Y - 62, u1 - U, v1 - Y + CLIFF + 14] };
}
const at = (x, y) => [x - y - L.U, (x + y) / 2 - L.V];
const mid = (cell) => [cell[0] + DX / 2, cell[1] + LOT / 2 + 4];   // 빈 터 한가운데

/* 그릴 것들: 자리마다 무엇이 서 있는지. 뒤에서 앞으로 */
function build() {
  items = [];
  const put = (spr, x, y, more) => {
    const a = window.VILLAGE_ATLAS[spr], [u, v] = at(x, y), foot = FOOT[spr.split("/")[1]] ?? FOOT[spr] ?? Math.min(20, a[2] / 4);
    items.push({ spr, u, v, x: Math.round(u - a[2] / 2), y: Math.round(v + foot - a[3]), w: a[2], h: a[3], z: x + y, ...more });
  };
  for (const s of L.isl.values()) {
    s.used.clear();
    const c = [s.x + RING + DX, s.y + RING + LOT / 2 + 6];
    if (s.name === HALL) { put(`hall/${(V.game?.rank.index ?? 0) + 1}`, c[0], c[1] + 2, { id: "hall", isl: s }); put("board", s.x + RING + DX * 2.5, s.y + RING + 14, { id: "board", isl: s }); }
    else put("land/" + s.land, ...c, { id: "zone:" + s.name, isl: s });
    if (s.name === KNOW) for (let i = 0; i * 10 < V.knowledge.length; i++) { put("shelf", ...mid(s.cells[i]), { id: "shelf:" + i, isl: s, n: i }); s.used.add(i); }
  }
  for (const t of tools.values()) {
    const [zone, n] = home(t.key) || [], s = L.isl.get(zone), built = t.installed.length > 0;
    if (!s?.cells[n]) continue;
    s.used.add(n);
    const spr = !built ? (t.state === "no" ? "prop/" + s.tree : "lot/" + t.kind) : `b/${t.kind}/${t.state === "idle" ? "closed" : V.game?.levels[t.key] || 1}`;
    put(spr, ...mid(s.cells[n]), { id: t.key, tool: t, isl: s, n, built });
  }
  for (const d of V.game?.decos || []) {
    const s = L.isl.get(ZID[d.zone] || d.zone);
    if (!s?.cells[d.n]) continue;
    s.used.add(d.n); put("deco/" + d.type, ...mid(s.cells[d.n]), { id: "deco:" + d.id, deco: d, isl: s, n: d.n });
  }
  // 회관 앞 부두: 배가 나가 있으면 비어 있고, 아직 열지 않은 상자는 부두 앞에 놓인다
  if (V.game?.ship) {
    const s = L.isl.get(HALL), y = s.y + s.h;
    put("pier", s.x + 30, y + 24, {});
    if (!st.sail?.phase) put("ship/dock", ...berth(), { id: "ship", isl: s });
    if (cargo()) put("crate", s.x + 34, y - 14, { id: "crate", isl: s });
  }
  // 남은 자리는 정원. 섬 레벨이 오를수록 나무가 는다. 꾸미는 동안에는 빈자리가 보이게 비워 둔다
  for (const s of L.isl.values()) if (!st.deco) s.cells.forEach((c, n) => {
    if (s.used.has(n)) return;
    const r = hash(s.name + n) % 20, [x, y] = mid(c);
    if (r < 9) { if (r % 5 < s.lv) put("prop/" + s.tree, x + r - 4, y - 3 + r % 5); } else if (r < 13) put("prop/bush", x - 6, y + r - 10); else if (r < 15) put("prop/rock", x + 5, y);
    if (r > 5 && r < 10 && s.lv > 1) put("prop/bush", x + 12, y + 8);
  });
  if (L.mode === "wide") for (const [col, band] of [[0, 0], ...(V.game?.ship ? [] : [[1, 4]]), [4, 2]]) put("prop/boat", col * (W + GAP) + 80, L.bandY[band] - col * SKEW + 90);
  items.sort((a, b) => a.z - b.z);
}

/* 배가 묶인 자리와 멀리 나간 자리 (땅 위 좌표) */
const berth = (far = 0) => { const s = L.isl.get(HALL); return [s.x + 132 - far * 100, s.y + s.h + 48 + far * 124]; };
/* 아직 열어 보지 않은 상자(마지막으로 가져온 도구) */
const cargo = () => { const t = V.game?.ship?.trips[0]; return t && !st.sail?.phase && mem.get("trip") !== t.key ? t : null; };

// ═════════ 3. 땅 ═════════
// 섬 둘레: 나무(0~2레벨) → 돌(3~5) → 흰 대리석과 푸른 띠(6~8) → 금테(9~10)
const EDGES = [[0xf0c48a, 0xa9713f, 0x8f5a30, 0xd29a5f], [0xfffaf0, 0xcdc3b8, 0xd5ccc1, 0xf0e9de], [0xffffff, 0xb9d3e6, 0x6fa7cf, 0xf4fbff], [0xfff6c4, 0xe0a92c, 0xc98a14, 0xffd95a]];
const mix = (a, b, t) => { const f = (s) => Math.round((a >> s & 255) * (1 - t) + (b >> s & 255) * t) << s; return f(16) | f(8) | f(0); };
const night = (c) => (Math.round((c >> 16) * .47 + 10) << 16) | (Math.round((c >> 8 & 255) * .51 + 14) << 8) | Math.round((c & 255) * .64 + 36);
/* 섬 바닥과 돌 가장자리, 다리를 한 점씩 찍는다. 자리가 바뀔 때만 다시 그린다 */
let groundOf = null, groundCache = null;
function ground() {
  if (groundOf === L && groundCache.dark === DARK.matches) return groundCache;
  const { w, h } = L, cv = canvas(w, h), g = cv.getContext("2d"), img = g.createImageData(w, h), out = new Uint32Array(img.data.buffer), dark = DARK.matches;
  const dot = (u, v, c) => { if (u >= 0 && v >= 0 && u < w && v < h) { if (dark) c = night(c); out[v * w + u] = 0xff000000 | (c & 255) << 16 | c & 0xff00 | c >> 16; } };
  /* 네모난 땅 하나: top(x, y)가 색, 아래로 deep만큼 옆면 side(왼쪽인가, 가로, 깊이) */
  const slab = (x0, y0, ww, hh, top, deep, side) => {
    const u0 = x0 - y0 - L.U, v0 = Math.floor((x0 + y0) / 2 - L.V);
    for (let u = -hh; u < ww; u++) {
      const k = u >> 1, a = Math.max(-k, k), b = Math.min(ww - k, hh + k);   // 이 세로줄에서 땅이 보이는 범위
      for (let v = a; v < b; v++) { const c = top(v + k, v - k); if (c !== undefined) dot(u0 + u, v0 + v, c); }
      if (b > a) for (let d = 0; d < deep; d++) { const c = side(u < ww - hh, u, d); if (c !== undefined) dot(u0 + u, v0 + b + d, c); }
    }
  };
  // 다리: 이웃한 섬마다 하나
  const all = [...L.isl.values()], plank = (along) => (x, y) => { const a = along ? x : y, b = along ? y : x; return b < 2 || b > 19 ? (a % 9 < 2 ? 0x7a4a2c : 0xa8693c) : a % 6 === 5 ? 0xb97f4d : 0xdba46a; };
  const under = (left, u, d) => d > 4 ? undefined : left ? 0x8a5733 : 0x6f4429;
  for (const a of all) for (const b of all) {
    const y0 = Math.max(a.y, b.y), y1 = Math.min(a.y + a.h, b.y + b.h), x0 = Math.max(a.x, b.x);
    if (b.x === a.x + W + GAP && y1 - y0 > 60) slab(a.x + W - 2, y0 + ((y1 - y0) >> 1) - 11, GAP + 4, 22, plank(true), 5, under);
    if (a.x === b.x && b.y === a.y + a.h + GAP) slab(x0 + 150, a.y + a.h - 2, 22, GAP + 4, plank(false), 5, under);
  }
  for (const s of all) {
    const yard = RING + s.busy * DY - 6;   // 여기부터 정원
    const [rim, seamed, inner, stone] = EDGES[s.lv < 3 ? 0 : s.lv < 6 ? 1 : s.lv < 9 ? 2 : 3];
    slab(s.x, s.y, W, s.h, (x, y) => {
      const e = Math.min(x, y, W - 1 - x, s.h - 1 - y), along = Math.min(y, s.h - 1 - y) === e ? x : y;
      if (e < 5) return e === 0 ? rim : along % 13 === 0 ? seamed : e === 4 ? inner : stone;   // 가장자리
      if (e === 5) return mix(s.line, 0x3a2b50, .22);
      const r = (y - RING) % DY;
      if (y >= yard) {   // 정원: 풀포기와 작은 꽃
        const n = hash(`${s.land}${x >> 1},${y >> 1}`) % 420, soft = y - yard < 3 ? s.line : mix(s.ground, s.line, hash(`${x / 23 | 0}${s.name}${y / 17 | 0}`) % 3 ? 0 : .3);
        return n === 0 ? 0xffffff : n < 14 ? s.line : soft;
      }
      if (x >= RING && x < W - RING && r >= LOT + 9 && r < LOT + 19) return (x % 10 === 0 || r === LOT + 9 || r === LOT + 18) ? 0xe6d0a4 : 0xf8e8c4;   // 골목길
      const t = x % 9 === 0 || y % 9 === 0;
      return t ? s.line : hash(`${s.land}${x / 9 | 0},${y / 9 | 0}`) % 9 === 0 ? mix(s.ground, s.line, .45) : s.ground;
    }, CLIFF + 6, (left, u, d) => {
      if (d >= CLIFF) return d < CLIFF + 2 ? 0xf4feff : d < CLIFF + 4 ? 0xb9f0fa : undefined;   // 물가 거품
      const r = d / 7 | 0, seam = d % 7 === 6 || (u + r * 9 + 900) % 18 < 1;
      return left ? (seam ? 0xa99d94 : 0xd6cbc0) : (seam ? 0x857a78 : 0xb0a4a0);
    });
  }
  g.putImageData(img, 0, 0);
  groundOf = L; groundCache = cv; cv.dark = dark;
  return cv;
}
const canvas = (w, h) => Object.assign(document.createElement("canvas"), { width: w, height: h });

// ═════════ 4. 그림 ═════════
let atlas = null, solid = null, skins = {}, world = null;   // 그림판, 빈 곳이 아닌 점, 낮밤·연한 그림판, 다 그린 마을
function skin(pale) {
  const key = (DARK.matches ? "n" : "d") + (pale ? "p" : "");
  if (skins[key]) return skins[key];
  const cv = canvas(atlas.width, atlas.height), g = cv.getContext("2d", { willReadFrequently: true });
  g.drawImage(atlas, 0, 0);
  const img = g.getImageData(0, 0, cv.width, cv.height), p = img.data, lit = new Uint8Array(cv.width * cv.height);
  solid ??= Uint8Array.from({ length: p.length / 4 }, (_, i) => p[i * 4 + 3] > 0);
  // 밤에도 밝은 곳: 문 연 건물·회관·등불의 노란 창 (접시 지붕은 창과 색이 같아 위쪽을 뺀다)
  if (DARK.matches) for (const [n, [x, y, w, h]] of Object.entries(window.VILLAGE_ATLAS)) if (/^(b\/\w+\/\d|hall|deco\/lamp)/.test(n))
    for (let j = /mcp/.test(n) ? h * .45 | 0 : 0; j < h; j++) for (let i = 0; i < w; i++) { const q = (y + j) * cv.width + x + i; if (p[q * 4] > 236 && p[q * 4 + 1] > 150 && p[q * 4 + 2] < 130) lit[q] = 1; }
  for (let q = 0, i = 0; i < p.length; i += 4, q++) if (p[i + 3]) {
    let c = p[i] << 16 | p[i + 1] << 8 | p[i + 2];
    if (DARK.matches && !lit[q]) c = night(c);
    if (pale) { const l = (c >> 16) * .3 + (c >> 8 & 255) * .55 + (c & 255) * .15 | 0; c = mix(mix(c, l * 0x10101, .7), DARK.matches ? 0x141c2c : 0xe4eef0, DARK.matches ? .55 : .62); }
    p[i] = c >> 16; p[i + 1] = c >> 8 & 255; p[i + 2] = c & 255;
  }
  g.putImageData(img, 0, 0);
  return skins[key] = cv;
}
const blit = (g, it, pale, x = it.x, y = it.y) => { const a = window.VILLAGE_ATLAS[it.spr]; g.drawImage(skin(pale), a[0], a[1], a[2], a[3], x, y, a[2], a[3]); };
/* 골라 보는 중이면 보일 도구들, 아니면 null */
function picked() {
  if (st.unused) return new Set(pins().map((t) => t.key));
  const q = st.query.trim().toLowerCase();
  if (!q && !st.kind) return null;
  return new Set([...tools.values()].filter((t) => (!st.kind || t.kind === st.kind) && (!q || found(t, q))).map((t) => t.key));
}
const found = (t, q) => `${t.name} ${t.repo || ""} ${t.desc} ${t.zone} ${t.type}`.toLowerCase().includes(q);
function compose() {
  const only = st.deco ? null : picked(), cv = canvas(L.w, L.h), g = cv.getContext("2d");
  g.drawImage(ground(), 0, 0);
  if (only) { g.globalCompositeOperation = "source-atop"; g.fillStyle = DARK.matches ? "rgb(18 26 40 / .55)" : "rgb(232 242 244 / .66)"; g.fillRect(0, 0, L.w, L.h); g.globalCompositeOperation = "source-over"; }
  const diamond = (u, v, r) => { g.beginPath(); g.moveTo(u, v - r / 2); g.lineTo(u + r, v); g.lineTo(u, v + r / 2); g.lineTo(u - r, v); g.fill(); };
  for (const it of items) {   // 그림자, 건물 밑 마당
    if (it.built) { g.fillStyle = DARK.matches ? "#4b4a5c" : "#efe2c6"; diamond(it.u, it.v, 34); }
    if (/^ship/.test(it.spr)) { g.fillStyle = "rgb(255 255 255 / .4)"; g.beginPath(); g.ellipse(it.u + 2, it.v + 4, 46, 17, -.3, 0, 7); g.fill(); }
    else if (!/^lot|boat|pier/.test(it.spr)) { g.fillStyle = "rgb(40 24 60 / .2)"; diamond(it.u + 5, it.v + 1, Math.min(44, it.w * .52)); }
  }
  if (DARK.matches) {   // 밤: 불 켜진 곳 둘레가 은은하게 밝다
    g.globalCompositeOperation = "lighter";
    for (const it of items) if ((it.built && it.tool.state !== "idle") || it.id === "hall" || it.spr === "deco/lamp") for (const r of [58, 42, 26]) { g.fillStyle = "rgb(255 176 80 / .1)"; g.beginPath(); g.ellipse(it.u - 6, it.v + 6, r, r / 2, 0, 0, 7); g.fill(); }
    g.globalCompositeOperation = "source-over";
  }
  for (const it of items) blit(g, it, only && !only.has(it.id));
  return cv;
}
function redraw(newSeats) {
  if (newSeats || !L) {
    L = layout(PHONE.matches ? "phone" : "wide");
    ui.signs.replaceChildren(...[...L.isl.values()].map((s) => {
      const i = isle(s.name), n = i ? `<b>Lv.${i.level}</b>` : s.name === KNOW ? V.knowledge.length : s.name === HALL ? "" : [...tools.values()].filter((t) => t.zone === s.name).length;
      const name = s.name === HALL && V.game ? `${HALL} · ${V.game.rank.name}` : s.name.length > 7 ? s.name.replace("·", "·<br>") : s.name;
      s.el = Object.assign(document.createElement("button"), { className: "v-sign", tabIndex: -1, innerHTML: `${name} ${n}<small>${s.when}</small>` });
      s.el.dataset.sign = s.name; s.el.style.setProperty("--c", s.sign);
      return s.el;
    }));
  }
  build();
  const cv = compose();
  cv.className = "v-ground"; world?.replaceWith(cv); if (!world?.isConnected && !cv.isConnected) ui.world.append(cv);
  world = cv;
  placeSigns(); view();
}

// ═════════ 5. 카메라 ═════════
const cam = { x: 0, y: 0, s: 0 };   // 보는 가운데(마을 픽셀)와 배율
let run = 0, frame = 0;
const size = () => [map.clientWidth, map.clientHeight];
/* 옆 판에 가리지 않은 곳 */
const room = () => { const [w, h] = size(), p = ui.panel; return p.hidden ? [w, h] : PHONE.matches ? [w, h - p.offsetHeight] : w > 900 ? [w - p.offsetWidth, h] : [w, h]; };
const fit = () => { const [w, h] = room(), b = L.box, sx = (w - 16) / (b[2] - b[0]), sy = (h - 12) / (b[3] - b[1]); return Math.max(PHONE.matches ? .55 : .6, Math.min(1, PHONE.matches ? sx : Math.min(sx, sy))); };
const steps = () => { const f = fit(); return f > .93 ? [f, 2, 3] : [f, 1, 2, 3]; };
function clampCam(c) {
  const [w, h] = room(), b = L.box, hold = (v, a, z, half) => z - a < half * 2 ? (a + z) / 2 : Math.max(a + half, Math.min(z - half, v)), pad = 40;
  return { s: c.s, x: hold(c.x, b[0] - pad, b[2] + pad, w / 2 / c.s), y: hold(c.y, b[1] - pad, b[3] + pad, h / 2 / c.s) };
}
/* 카메라를 화면에 옮긴다. 마을은 CSS로 옮기고 키우고, 글자는 키운 뒤에 따로 쓴다 */
function view() {
  if (!world) return;
  const [w, h] = room(), r = devicePixelRatio || 1, snap = (v) => Math.round(v * r) / r;
  T = { s: cam.s, x: snap(w / 2 - cam.x * cam.s), y: snap(h / 2 - cam.y * cam.s) };
  ui.world.style.transform = `translate(${T.x}px, ${T.y}px) scale(${T.s})`;
  ui.world.classList.toggle("crisp", T.s >= 1);
  for (const s of L.isl.values()) if (s.el) moveSign(s);
  const near = ZOOMS.reduce((a, z) => Math.abs((z[1] || fit()) - cam.s) < Math.abs((a[1] || fit()) - cam.s) ? z : a);
  ui.zoom.querySelectorAll("[data-zoom]").forEach((b) => b.setAttribute("aria-pressed", b.dataset.zoom === String(near[1])));
  paintTop();
}
function glide(to, quick) {
  const a = { ...cam }, b = clampCam({ ...cam, ...to }), t0 = performance.now(), ms = quick ? 160 : 340;
  cancelAnimationFrame(run); st.goal = b;
  const step = (now) => {
    const k = moving() ? Math.min(1, (now - t0) / ms) : 1, e = 1 - (1 - k) ** 3;
    cam.s = a.s * (b.s / a.s) ** e;
    const m = b.s === a.s ? e : (1 / a.s - 1 / cam.s) / (1 / a.s - 1 / b.s);   // 커지는 동안에도 목표가 곧게 다가오게
    cam.x = a.x + (b.x - a.x) * m; cam.y = a.y + (b.y - a.y) * m;
    if (k === 1) { Object.assign(cam, b); st.goal = null; }
    view(); if (k < 1) run = requestAnimationFrame(step); else placeSigns();
  };
  step(t0);
}
/* 화면의 한 점을 붙잡고 키우거나 줄인다 */
function zoomAt(s, px, py, quick = true) {
  const [w, h] = room(), wx = (px - T.x) / T.s, wy = (py - T.y) / T.s;
  glide({ s, x: wx - (px - w / 2) / s, y: wy - (py - h / 2) / s }, quick);
}
function stepZoom(dir, px, py) {
  const all = steps(), now = st.goal?.s ?? cam.s, next = dir > 0 ? all.find((s) => s > now + .01) : all.findLast((s) => s < now - .01), [w, h] = room();
  if (next) zoomAt(next, px ?? w / 2, py ?? h / 2);
}
const goAll = () => { const b = L.box; glide({ s: fit(), x: (b[0] + b[2]) / 2, y: PHONE.matches ? b[1] : (b[1] + b[3]) / 2 }); };
function goZone(name, s = PHONE.matches ? 1 : 2) { const i = L.isl.get(name), [u, v] = at(i.x + W / 2, i.y + i.h / 2 - 12), [w, h] = room(); if (s === 2 && Math.min(w / (W + i.h), h / ((W + i.h) / 2 + 70)) < 1.3) s = 1; glide({ s, x: u, y: v - 8 }); }
const goItem = (it, s = 2) => glide({ s: Math.max(cam.s, s), x: it.u, y: it.v - 24 });
const itemOf = (id) => items.find((it) => it.id === id);

// ═════════ 6. 위에 뜨는 글자와 움직임 ═════════
/* 구역 팻말: 제 섬 앞 모서리에 건다. 다른 섬의 상징물·건물을 덮는 자리는 고르지 않는다 */
function placeSigns() {
  const s = cam.s, far = s < 1.5, marked = new Set([...(st.unused ? pins().map((t) => t.key) : V.idle), "crate"]);   // 위에 핀이나 느낌표, 단추가 뜨는 것
  for (const i of L.isl.values()) {
    const el = i.el; if (!el) continue;
    el.classList.toggle("far", far);
    const w = (i.sw = el.offsetWidth) / s, h = (i.sh = el.offsetHeight) / s, [u, v] = at(i.x + W, i.y + i.h);
    const close = items.filter((it) => it.id && Math.abs(it.u - u) < 160 + w && it.y < v + h + 20 && it.y + it.h > v - i.h - h);
    let best = null;
    for (let dy = 6; dy >= -i.h * .7; dy -= 4) for (const dx of [0, -12, 12, -26, 26, -42, 42, -64, 64, -90, 90]) {
      const x = u - 14 + dx - w / 2, y = v + dy - h / 2; let cost = Math.abs(dx) * .3 + Math.abs(dy - 2) * .5;
      for (const it of close) if (it.x + 1 < x + w && x < it.x + it.w - 1 && it.y + 1 - (marked.has(it.id) ? 36 / s : 0) < y + h && y < it.y + it.h - 1)
        cost += (marked.has(it.id) ? 2e3 : 0) + (it.isl !== i ? (it.spr.startsWith("lot/") ? 60 : 1e4) : it.built || /^(zone|hall)/.test(it.id) ? 400 : 25);
      if (!best || cost < best[0]) best = [cost, x + w / 2, y + h / 2];
    }
    [i.cost, i.su, i.sv] = best;
  }
}
function moveSign(i) {
  let x = T.x + i.su * T.s, y = T.y + i.sv * T.s;
  const [w, h] = room();
  if (T.s >= 1.5) {   // 구역 안을 보는 동안에는 팻말이 화면 위쪽에 붙는다
    const [u0, v0] = at(i.x, i.y + i.h), [u1] = at(i.x + W, i.y), [, v1] = at(i.x + W, i.y + i.h), cx = (w / 2 - T.x) / T.s, cy = (h / 2 - T.y) / T.s;
    if (cx > u0 && cx < u1 && cy > at(i.x, i.y)[1] && cy < v1 && (y > h - 24 || y < 24 || x < 40 || x > w - 40)) { x = i.sw / 2 + 12; y = i.sh / 2 + 12; }
  }
  i.el.style.transform = `translate(${Math.round(x - i.sw / 2)}px, ${Math.round(y - i.sh / 2)}px)`;
}
const rank = (t) => [t.state === "idle" ? 0 : t.state === "lot" && t.status === "써 볼 것" ? 1 : t.notes >= 3 ? 2 : 3, -t.notes, t.latest ? -Date.parse(t.latest) : 0];
const unused = () => [...tools.values()].filter((t) => (t.state === "idle" || t.state === "lot") && (!st.kind || t.kind === st.kind)).sort((a, b) => { const x = rank(a), y = rank(b); return x[0] - y[0] || x[1] - y[1] || x[2] - y[2]; });
const pins = () => unused().filter((t) => rank(t)[0] < 3).slice(0, 10);

const css = {};
function colors() { const c = getComputedStyle(root); for (const k of ["ink", "muted", "surface", "accent", "on-accent", "line", "font"]) css[k] = c.getPropertyValue("--" + k).trim(); }
/* 마을 위 한 장: 이름, 느낌표, 핀, 코인, 연기, 주민 */
function paintTop() {
  const r = devicePixelRatio || 1, [w, h] = size(), g = top2d, now = performance.now();
  if (g.canvas.width !== Math.round(w * r) || g.canvas.height !== Math.round(h * r)) { g.canvas.width = Math.round(w * r); g.canvas.height = Math.round(h * r); }
  g.setTransform(r, 0, 0, r, 0, 0); g.clearRect(0, 0, w, h);
  const X = (u) => T.x + u * T.s, Y = (v) => T.y + v * T.s, bob = moving() ? Math.sin(now / 320) * 2 : 0;
  const seen = (it) => X(it.x + it.w) > -60 && X(it.x) < w + 60 && Y(it.y + it.h) > -20 && Y(it.y) < h + 40;
  const only = st.deco ? null : picked();
  if (!only) alive(g, now);
  sailing(g, now);
  const ring = (u, v, color, fill, front) => {   // front: 건물을 가로지르지 않게 앞쪽 두 변만
    const a = 31 * T.s, b = a / 2; g.beginPath(); g.moveTo(X(u) + a, Y(v)); g.lineTo(X(u), Y(v) + b); g.lineTo(X(u) - a, Y(v)); if (!front) { g.lineTo(X(u), Y(v) - b); g.closePath(); }
    if (fill) { g.fillStyle = fill; g.fill(); } g.lineWidth = 3; g.lineJoin = "round"; g.strokeStyle = color; g.stroke();
  };
  // 꾸미는 동안: 놓을 수 있는 자리와 거기 놓으면 느는 하루 수입
  const gains = [];
  if (st.deco) for (const s of L.isl.values()) if (s.name !== KNOW) s.cells.forEach((c, n) => {
    if (s.used.has(n)) return;
    const [u, v] = at(...mid(c)), me = st.spot?.isl === s && st.spot.n === n;
    if (X(u) < -80 || X(u) > w + 80 || Y(v) < -50 || Y(v) > h + 50) return;
    ring(u, v, me ? css.accent : "rgb(255 255 255 / .95)", me ? "rgb(255 255 255 / .85)" : "rgb(255 255 255 / .5)");
    const type = st.deco.type || V.game.decos.find((d) => d.id === st.deco.move)?.type, hit = type && V.game.shop[0].bonus ? reached(type, s.name, n, st.deco.move) : [];
    if (me) for (const t of hit) { const it = itemOf(t.key); if (it) ring(it.u, it.v, "#ffcf3f", "", true); }
    if (hit.length) gains.push([X(u), Y(v), hit.length * V.game.shop.find((x) => x.type === type).bonus, me]);
    if (me && st.deco.type) { const spr = "deco/" + st.deco.type, a = window.VILLAGE_ATLAS[spr]; g.imageSmoothingEnabled = false; g.globalAlpha = .85; g.drawImage(skin(), ...a, X(u - a[2] / 2), Y(v + (FOOT[st.deco.type] ?? a[2] / 4) - a[3]), a[2] * T.s, a[3] * T.s); g.globalAlpha = 1; }
  });
  for (const [x, y, n, me] of gains) { g.font = `800 ${me ? 16 : 13}px ${css.font}`; g.textAlign = "center"; g.textBaseline = "middle"; g.lineWidth = 4; g.lineJoin = "round"; g.strokeStyle = "#5a3a00"; g.strokeText("+" + n, x, y); g.fillStyle = "#ffd95a"; g.fillText("+" + n, x, y); }
  for (const id of new Set([st.sel, st.hover])) { const it = id && itemOf(id); if (it && !/^(zone|ship|crate)/.test(it.id) && !st.deco) ring(it.u, it.v + (it.built ? 3 : 0), id === st.sel ? css.accent : "#fff", "", !it.spr.startsWith("lot/")); }
  // 이름과 상태. 겹치면 앞선 것만: 팻말 → 안 써 본 건물 → 쓰는 건물 → 써 볼 것 → 나머지
  const taken = [...L.isl.values()].filter((i) => i.el).map((i) => { const m = new DOMMatrixReadOnly(i.el.style.transform); return [m.e, m.f, m.e + i.sw, m.f + i.sh]; });
  if (!st.unused) for (const i of items) if (i.tool?.state === "idle") taken.push([X(i.x + 6), Y(i.y + 8), X(i.x + i.w - 6), Y(i.y + i.h - 8)]);
  const bodies = items.filter((i) => i.built || /^(zone|hall|ship)/.test(i.id)).map((i) => Object.assign([X(i.x + 6), Y(i.y + 8), X(i.x + i.w - 6), Y(i.y + i.h - 8)], { it: i }));
  const hits = (a, b) => a[0] < b[2] && b[0] < a[2] && a[1] < b[3] && b[1] < a[3];
  const free = (a, me) => !taken.some((b) => hits(a, b)) && !(me && bodies.some((b) => b.it !== me && hits(a, b)));
  const pill = (x, y, lines, force, tone, me) => {   // me: 이 건물 말고 다른 건물·상징물을 덮지 않을 때만   // 가운데 위가 (x, y)
    g.font = `600 13px ${css.font}`; const wide = Math.max(...lines.map((t) => g.measureText(t).width)) + 12, tall = lines.length * 17 + 4, box = [Math.round(x - wide / 2), Math.round(y), Math.round(x + wide / 2), Math.round(y) + tall];
    if (!force && !free(box, me)) return false;
    taken.push(box);
    g.fillStyle = tone ? css.accent : css.surface; g.strokeStyle = tone ? css.accent : css.line; g.lineWidth = 1; g.beginPath(); g.roundRect(box[0] + .5, box[1] + .5, box[2] - box[0] - 1, tall - 1, 5); g.fill(); g.stroke();
    g.textAlign = "center"; g.textBaseline = "middle";
    lines.forEach((t, i) => { g.font = `${i ? 400 : 600} 13px ${css.font}`; g.fillStyle = tone ? css["on-accent"] : i ? css.muted : css.ink; g.fillText(t, (box[0] + box[2]) / 2, box[1] + 11 + i * 17); });
    return box;
  };
  const near = T.s >= 2.5, middle = T.s >= 1.5, built = items.filter((i) => i.built), crowded = built.length > 12;
  const pinned = st.unused ? pins() : [];
  const order = (it) => it.id === st.sel || it.id === st.hover ? -1 : !it.tool ? 9 : it.tool.state === "idle" ? 0 : it.built ? (recent(it.tool) ? 1 : 2) : it.tool.status === "써 볼 것" ? 3 : 4 + 1 / (it.tool.notes + 1);
  const list = items.filter((it) => it.id && seen(it)).sort((a, b) => order(a) - order(b));
  const alarm = (x, y) => {   // 마을에서 하나뿐인 빨강: 깔고 한 번도 안 쓴 건물
    y += bob; g.lineWidth = 2; g.strokeStyle = "#fff"; g.fillStyle = "#c62828"; g.beginPath(); g.moveTo(x, y + 17); g.arc(x, y, 11, Math.PI * .75, Math.PI * .25); g.closePath(); g.stroke(); g.fill();
    g.fillStyle = "#fff"; g.font = `800 15px ${css.font}`; g.textAlign = "center"; g.textBaseline = "middle"; g.fillText("!", x, y + 1); taken.push([x - 12, y - 12, x + 12, y + 17]);
  };
  pinned.forEach((t, i) => {
    const it = itemOf(t.key); if (!it || !seen(it)) return;
    const x = X(it.u), y = Y(it.y) - 16;
    g.fillStyle = css.accent; g.strokeStyle = css.surface; g.lineWidth = 2; g.beginPath(); g.moveTo(x, y + 20); g.arc(x, y, 13, Math.PI * .75, Math.PI * .25); g.closePath(); g.stroke(); g.fill();
    g.fillStyle = css["on-accent"]; g.font = `700 13px ${css.font}`; g.textAlign = "center"; g.textBaseline = "middle"; g.fillText(i + 1, x, y + 1); taken.push([x - 14, y - 14, x + 14, y + 20]);
  });
  const inc = V.game?.income, hall = inc && itemOf("hall");
  st.bubble = null;
  if (hall && seen(hall) && !st.deco) {   // 받을 코인은 회관 위에 한 곳만
    const x = X(hall.u), y = Y(hall.y) - 34 + bob; if (pill(x, y, [`+${won(inc)} 코인 받기`], true, true)) st.bubble = taken.at(-1);
  }
  const box = !st.deco && itemOf("crate");
  st.box = box && seen(box) && pill(X(box.u), Y(box.y) - 26 - bob, ["상자 열기"], true, true) || null;
  if (st.sail?.phase && st.sail.at && !st.deco) { const [x, y] = st.sail.at; pill(X(x), Y(y) - 108 * T.s, [st.sail.phase === "back" ? "돌아오는 중" : "탐험하는 중"], true); }
  for (const it of list) {
    const me = it.id === st.sel || it.id === st.hover, t = it.tool;
    if (!me && only && !only.has(it.id)) continue;
    const below = Y(it.v) + 9 * T.s + 2, over = (n) => Y(it.y) - n * 17 - 7;   // 땅 위 것은 제 자리 안에, 건물은 지붕 위에
    if (!t) {
      if (me || middle) { const name = it.id === "hall" ? (me ? HALL : "") : it.id === "board" ? "부탁" : it.id === "ship" ? "탐험선" : it.n !== undefined && it.isl.name === KNOW ? `노트 ${it.n * 10 + 1}–${Math.min(V.knowledge.length, it.n * 10 + 10)}` : it.deco && me ? shopName(it.deco.type) : ""; if (name) pill(X(it.u), below, [name], me); }
      continue;
    }
    const lines = [cutName(t.name, me ? 40 : near ? 20 : 14)], more = t.state === "lot" ? t.status || seenIn(t) : words(t);
    if (me || near || (middle && it.built)) lines.push(more);
    const idle = t.state === "idle", roof = [X(it.u), Y(it.y) - 14];
    // 이름표를 놓아 볼 자리: [옆으로, 아래인가, 다른 건물을 덮어도 되나]. 보고 있는 것은 자리가 없어도 쓴다
    const tag = (spots) => spots.reduce((box, [a, low, cover]) => box || pill(X(it.u + a * it.w), low ? Y(it.v + 15) + 2 : over(lines.length), lines, false, false, cover ? null : it), false) || (me && pill(X(it.u), over(lines.length), lines, true));
    if (it.built) {
      const box = (me || middle || !crowded || idle || recent(t)) && tag([[0, 0, idle || me], [.6, 0], [-.6, 0], [0, 1], [0, 0, 1], [.6, 0, 1], [-.6, 0, 1], [1.3, 0, 1], [-1.3, 0, 1]]);
      if (idle && !st.unused) alarm(roof[0], box && box[1] < roof[1] - 5 && Math.abs((box[0] + box[2]) / 2 - roof[0]) < 3 ? box[1] - 16 : roof[1]);
    } else if (me || st.unused || (middle && (near || t.state !== "no"))) pill(X(it.u), st.unused ? below : Y(it.v) - (lines.length > 1 ? 9 : 8) * T.s, lines, me);
    if (t.state === "lot" && !near && !st.unused && t.notes >= (middle ? 2 : 3)) {   // 흰 숫자 = 이 도구를 다룬 노트 수
      const x = X(it.u + 17), y = Y(it.v - 17); if (!free([x - 6, y - 7, x + 6, y + 7])) continue; g.font = `800 13px ${css.font}`; g.textAlign = "center"; g.textBaseline = "middle"; g.lineWidth = 4; g.lineJoin = "round"; g.strokeStyle = "#4a2a16"; g.strokeText(t.notes, x, y); g.fillStyle = "#fff"; g.fillText(t.notes, x, y);
    }
  }
}
/* 바다에 나간 배. 나갈 때는 뱃머리 쪽으로, 돌아올 때는 뒤집어서 */
function sailing(g, now) {
  const s = st.sail; if (!s?.phase) return;
  const k = moving() ? Math.min(1, (now - s.t0) / 2600) : 1, e = k * k * (3 - 2 * k), far = s.phase === "sea" ? 1 : s.phase === "out" ? e : 1 - e;
  if (s.phase === "out" && k === 1) s.phase = "sea";
  if (s.phase === "back" && k === 1) { st.sail = { ...s, phase: "" }; setTimeout(landed); }
  const time = moving() ? now / 1000 : 0, [u, v0] = at(...berth(far)), v = v0 + Math.sin(time * 1.7) * 1.5, a = window.VILLAGE_ATLAS["ship/sail"], back = s.phase === "back", x = u - a[2] / 2, y = v + FOOT.sail - a[3];
  s.at = [u, v]; s.hit = [T.x + x * T.s, T.y + y * T.s, T.x + (x + a[2]) * T.s, T.y + (y + a[3]) * T.s];
  g.save(); g.translate(T.x, T.y); g.scale(T.s, T.s); g.imageSmoothingEnabled = T.s < 1;
  g.fillStyle = "rgb(255 255 255 / .45)"; g.beginPath(); g.ellipse(u + 2, v + 4, 46 + Math.sin(time * 3) * 2, 17, back ? .3 : -.3, 0, 7); g.fill();
  if (back) { g.translate(u * 2, 0); g.scale(-1, 1); }
  g.drawImage(skin(), ...a, Math.round(x), y, a[2], a[3]); g.restore();
}
/* 최근 쓴 건물의 연기와 주민, 회관 앞을 걷는 주민. 앞에 선 그림에 가려지게 그 부분만 다시 그린다 */
function alive(g, now) {
  g.imageSmoothingEnabled = T.s < 1;
  const time = moving() ? now / 1000 : 0, X = (u) => T.x + u * T.s, Y = (v) => T.y + v * T.s;
  items.forEach((it, i) => {
    const mine = it.id === "hall" || (it.built && recent(it.tool));
    if (!mine) return;
    if (it.built) for (let k = 0; k < 3; k++) {
      const p = (time / 3 + k / 3) % 1, a = 4 + Math.round(p * 5); g.fillStyle = `rgb(255 255 255 / ${(.85 * (1 - p)).toFixed(2)})`;
      g.fillRect(X(Math.round(it.x + it.w * .28 + Math.sin(p * 5 + k) * 3)), Y(Math.round(it.y + 2 - p * 26)), a * T.s, a * T.s);
    }
    for (let k = 0; k < (it.id === "hall" ? 2 : 1); k++) {   // 골목길을 천천히 오간다
      const id = (hash(it.id) + k * 2) % 6, span = 44, p = (time * 9 + k * 37 + hash(it.id) % 60) % (span * 2), go = p < span, d = go ? p : span * 2 - p;
      const a = window.VILLAGE_ATLAS[`folk/${id}/${time && Math.floor(time * 4) % 2 ? "step" : "stand"}`], x0 = it.isl.x + RING + (it.n === undefined ? 0 : 0), [, cy] = it.id === "hall" ? [0, it.isl.y + RING + LOT / 2 + 4] : mid(it.isl.cells[it.n]);
      const x = Math.max(x0 + 4, (it.id === "hall" ? x0 + 60 : it.isl.cells[it.n][0]) - 8) + d, y = cy + LOT / 2 + 10, [u, v] = at(x, y), px = Math.round(u - a[2] / 2), py = Math.round(v + 2 - a[3]);
      g.save(); g.beginPath(); g.rect(X(px), Y(py), a[2] * T.s, a[3] * T.s); g.clip();
      if (!go) { g.translate(X(u) * 2, 0); g.scale(-1, 1); }
      g.drawImage(skin(), a[0], a[1], a[2], a[3], X(px), Y(py), a[2] * T.s, a[3] * T.s);
      if (!go) { g.scale(-1, 1); g.translate(-X(u) * 2, 0); }
      for (let q = i + 1; q < items.length; q++) { const o = items[q]; if (o.z > x + y && o.x < px + a[2] && px < o.x + o.w && o.y < py + a[3] && py < o.y + o.h) { const b = window.VILLAGE_ATLAS[o.spr]; g.drawImage(skin(), b[0], b[1], b[2], b[3], X(o.x), Y(o.y), b[2] * T.s, b[3] * T.s); } }
      g.restore();
    }
  });
}

// ═════════ 7. 오른쪽 판 ═════════
const pics = new Map();
/* 그림판의 한 그림을 HTML에서 쓰게. roof면 빈 터 푯말의 작은 지붕만 */
function pic(spr, roof, cls = "") {
  const key = spr + (roof ? "^" : ""), a = window.VILLAGE_ATLAS[spr], b = roof ? [a[0] + 13, a[1], 28, 23] : a;
  if (!pics.has(key)) { const c = canvas(b[2], b[3]); c.getContext("2d").drawImage(atlas, ...b, 0, 0, b[2], b[3]); pics.set(key, c.toDataURL()); }
  return `<img class="v-pic ${cls}" src="${pics.get(key)}" width="${b[2]}" height="${b[3]}" alt="">`;
}
const roofOf = (kind) => pic("lot/" + kind, true, "roof");
const kindName = (t) => t.type === "오픈소스" ? "오픈소스 GitHub" : t.type;
const shopName = (type) => V.game?.shop.find((s) => s.type === type)?.name || "꾸미기";
const swatch = (z) => `<i class="v-sw" style="background:${ZONES[z][5]}"></i>`;
const top = (title, sub = "", face = "") => `<header class="v-ph">${face}<div><h2 tabindex="-1">${title}</h2>${sub}</div><button class="btn sm" data-do="close" title="닫기 (Esc)" aria-label="닫기">${ico("x")}</button></header>`;
const row = (t) => `<button class="v-row" data-tool="${esc(t.key)}">${roofOf(t.kind)}<span>${esc(t.name)}</span><small class="${t.state === "idle" ? "v-idle" : ""}">${esc(t.state === "lot" ? t.status || seenIn(t) : words(t))}</small></button>`;
const copyRow = (text, talk) => `<div class="v-copy"><code class="${talk ? "talk" : ""}">${esc(text)}</code><button class="btn line sm" data-copy="${esc(text)}">${ico("copy")}복사</button></div>`;

const REACH = { 4: "앞뒤·양옆", 8: "둘레", 0: "섬 전체" };
const effect = (s) => s.bonus ? `${REACH[s.reach]} ${s.built ? "건물" : "도구"}마다 하루 +${s.bonus}` : "";
const PARTS = [["notes", "노트", "개"], ["found", "밖에서 찾은 도구", "개"], ["decided", "정한 도구 (써 볼 것·안 맞음 등)", "개"], ["built", "설치한 도구", "개"], ["tried", "써 본 도구", "개"]];
/* 섬 레벨 한 덩어리: 지금 레벨, 다음까지, 무엇으로 자랐나 */
const growth = (name) => {
  const i = isle(name); if (!i) return "";
  const each = V.game.xp_each, know = name === KNOW, parts = PARTS.filter(([k]) => know ? k === "notes" : name === EXTRA ? k === "built" || k === "tried" : true);
  return `<h3>섬 ${i.level}레벨</h3><p class="v-note">날마다 ${i.level}코인이 모입니다.${i.next ? ` 다음 레벨까지 ${i.next - i.xp}점 남았습니다.` : " 가장 높은 레벨입니다."}</p>
    ${i.next ? `<div class="bar" role="img" aria-label="다음 레벨까지 ${i.next - i.from}점 중 ${i.xp - i.from}점"><i style="width:${Math.max(0, (i.xp - i.from) / (i.next - i.from) * 100)}%"></i></div>` : ""}
    <table class="v-sum">${parts.map(([k, n, u]) => `<tr><td>${n}</td><td class="num">${won(i.parts[k])}${u} × ${each[k]}</td><td class="num">${won(i.parts[k] * each[k])}점</td></tr>`).join("")}</table>`;
};
/* 탐험선이 가져온 도구 하나 */
const haul = (trip) => {
  const t = tools.get(trip.key); if (!t) return "";
  const mark = (s) => `<button class="chip" data-status="${s}" data-key="${esc(t.key)}" aria-pressed="${t.status === s}">${s}</button>`;
  return `<div class="v-haul">${pic("crate")}<div><b>${esc(t.name)}</b><small>${kindName(t)} · ${esc(t.zone)}</small></div></div>
    <p class="v-desc">${esc(t.desc)}</p>${trip.why ? `<p class="v-note">${esc(trip.why)}</p>` : ""}
    <p class="v-note num">GitHub 별 ${won(trip.stars)}개 · 하루 평균 ${won(trip.per_day)}개씩 늘어남 · ${esc((trip.made || "").slice(0, 7).replace("-", "년 "))}월 시작</p>
    <p class="v-note">새로 나온 도구라 안전한지는 확인하지 못했습니다. 설치하기 전에 GitHub에서 만든 사람과 내용을 살펴보세요.</p>
    <div class="v-marks">${mark("써 볼 것")}${mark("안 맞음")}<button class="btn line sm" data-tool="${esc(t.key)}">설치 방법 보기</button></div>`;
};

const PANELS = {
  zone() {
    const name = st.arg, mine = [...tools.values()].filter((t) => t.zone === name).sort((a, b) => home(a.key)[1] - home(b.key)[1]), ship = V.game?.ship;
    return top(esc(name), `<p class="v-sub">${ZONES[name][6]}</p>`) + `<div class="v-body">${growth(name)}
      ${ship && !ship.at && SAIL().includes(name) ? `<div class="v-marks"><button class="btn line" data-harbor="${esc(name)}">이쪽으로 탐험선 보내기</button></div>` : ""}
      <h3>도구 ${mine.length}개</h3>${mine.map(row).join("") || `<p class="v-note">아직 도구가 없습니다.</p>`}</div>`;
  },
  ship() {
    const s = V.game.ship, last = s.trips[0], old = s.trips.slice(1).filter((t) => tools.has(t.key)), short = s.price - V.game.coins;
    if (s.at || st.sail?.phase) return top("탐험선") + `<div class="v-body"><p class="v-state">${pic("ship/sail")}</p>${s.at ? `<p class="v-desc"><b>${esc(s.at)}</b> 분야를 탐험하고 있습니다.</p><p class="v-note" role="status">${esc(st.sail?.step || "떠나는 중")}</p>
      <div class="v-marks"><button class="btn line" data-do="recall">불러들이고 ${s.price}코인 돌려받기</button></div>` : `<p class="v-desc">항구로 돌아오고 있습니다.</p>`}</div>`;
    if (last) mem.set("trip", last.key);
    const to = st.port ||= last?.zone || SAIL()[0];
    return top("탐험선", `<p class="v-sub num">${won(V.game.coins)}코인</p>`) + `<div class="v-body">
      ${st.sail?.error ? `<p class="v-fail">${ico("warn")}${esc(st.sail.error)}. ${s.price}코인은 돌려받았습니다.</p>` : ""}
      ${last && tools.has(last.key) ? `<h3>${last.date === today() ? "오늘" : esc(last.date.slice(5).replace("-", "."))} 가져온 도구</h3>${haul(last)}` : ""}
      <h3>어느 분야를 찾아볼까요?</h3><p class="v-note">GitHub에서 요즘 빠르게 뜨는 도구를 찾아, 창고에 없는 것 하나를 골라 넣습니다. 고를 때 Claude 사용량을 조금 씁니다.</p>
      <div class="v-ports" role="radiogroup" aria-label="탐험할 곳">${SAIL().map((z) => `<button role="radio" data-port="${esc(z)}" aria-checked="${z === to}">${swatch(z)}${esc(z)}</button>`).join("")}</div>
      <button class="btn main v-go" data-do="sail" ${short > 0 ? "disabled" : ""}>${s.price}코인으로 보내기</button>${short > 0 ? `<p class="v-note">${won(short)}코인이 모자랍니다. 날마다 ${won(Object.values(V.game.daily).reduce((a, b) => a + b))}코인이 모입니다.</p>` : ""}
      ${old.length ? `<h3>그동안 가져온 도구</h3>${old.map((t) => row(tools.get(t.key))).join("")}` : ""}</div>`;
  },
  list() {
    const q = st.query.trim(), only = picked(), notes = q && !st.kind ? V.knowledge.filter((n) => n.title.toLowerCase().includes(q.toLowerCase())) : [];
    let body;
    if (st.unused) {
      const all = unused(), pin = pins().length;
      body = `<p class="v-note">깔고 안 쓴 것, 써 볼 것, 여러 노트에 나온 것 차례입니다. 앞의 ${pin}개는 마을에 번호로 표시했습니다.</p><ol class="v-rank">${all.map((t, i) => `<li>${i < pin ? `<b>${i + 1}</b>` : "<b></b>"}${row(t)}</li>`).join("")}</ol>`;
    } else if (only) {
      const hits = [...tools.values()].filter((t) => only.has(t.key));
      body = hits.length + notes.length ? hits.map(row).join("") + notes.map(noteRow).join("") : `<p class="v-note">찾는 것이 없습니다.</p>`;
    } else body = BANDS.map(([name, band]) => {
      const zones = (Array.isArray(band) ? band : Object.keys(ZONES).filter((z) => ZONES[z][0] === band)).filter((z) => L.isl.has(z));
      return `<h3>${name}</h3>` + zones.map((z) => {
        const mine = [...tools.values()].filter((t) => t.zone === z).sort((a, b) => home(a.key)[1] - home(b.key)[1]);
        const dots = mine.map((t) => `<i class="${t.installed.length ? "on" : ""}"></i>`).join("");
        const more = z === HALL ? `<button class="v-row" data-show="hall"><span>회관</span><small>${esc(V.game?.rank.name || "")}</small></button><button class="v-row" data-show="quests"><span>부탁</span></button>` : z === KNOW ? V.knowledge.map(noteRow).join("") : mine.map(row).join("");
        return `<details class="v-zone" data-zone="${esc(z)}" ${st.openZone === z ? "open" : ""}><summary>${swatch(z)}<span>${esc(z)}<small>${ZONES[z][6]}</small></span><b class="num">${z === KNOW ? V.knowledge.length : z === HALL ? "" : mine.length}</b><span class="v-dots" aria-hidden="true">${dots}</span></summary>${more}</details>`;
      }).join("");
    }).join("");
    const title = st.unused ? `안 써 본 것 ${unused().length}개` : only ? `찾은 것 ${only.size + notes.length}개` : "마을 안내판";
    return top(title) + `<div class="v-find"></div><div class="v-body">${body}</div>`;
  },
  tool() {
    const t = tools.get(st.sel), g = V.game, lv = g?.levels[t.key] || 1, extra = t.zone === EXTRA;
    const say = { "스킬": `${t.name} 스킬을 써서 지금 작업을 도와줘`, "플러그인": `${t.name} 플러그인으로 할 수 있는 일을 알려 주고, 지금 작업에 하나 써 줘`, "MCP": `${t.name} MCP로 할 수 있는 일을 알려 주고, 하나 해 봐` }[t.type] || `${t.name} 사용법을 알려 주고, 지금 작업에 써 줘`;
    const mark = (s) => `<button class="chip" data-status="${s}" aria-pressed="${t.status === s}">${s}</button>`;
    let main = "";
    if (t.state === "idle") main = `<h3>깔아 놓고 한 번도 안 썼습니다</h3><p class="v-note">이 말을 ${t.installed.includes("claude") ? "Claude" : "Codex"}에 붙여 넣으면 바로 써 볼 수 있습니다.</p>${copyRow(say, true)}`;
    else if (t.state === "unknown") main = `<h3>써 본 적 있어요?</h3><p class="v-note">사용 기록이 남지 않는 도구라서 직접 표시합니다.</p><button class="btn main" data-status="써 봄">네, 써 봤어요</button>`;
    else if (t.status === "써 봄" && !t.uses) main = `<div class="v-marks">${mark("써 봄")}</div>`;
    else if (t.state !== "used") main = `<h3>설치하기</h3>${t.installs.length ? t.installs.map((c) => copyRow(c)).join("") : t.url ? `<p class="v-note">적어 둔 설치 명령이 없습니다. 이 말을 Claude나 Codex에 붙여 넣으세요.</p>${copyRow(`${t.url} 설치해 줘`, true)}` : `<p class="v-note">노트에 설치 방법이 없습니다. 아래 노트를 확인하세요.</p>`}
      <div class="v-marks">${mark("써 볼 것")}${mark("안 맞음")}</div>`;
    const next = g?.level_cost[lv], daily = (n) => won(g.level_income[n - 1] * (recent(t) ? 2 : 1)), why = t.state === "idle" ? "한 번 써 본 뒤에 올릴 수 있습니다" : g && next > g.coins ? `${won(next - g.coins)}코인이 모자랍니다` : "";
    return top(esc(t.name), `<p class="v-sub">${roofOf(t.kind)}${kindName(t)} · <button class="v-link" data-go-zone="${esc(t.zone)}">${esc(t.zone)}</button></p>`)
      + `<div class="v-body"><p class="v-state ${t.state}">${pic(itemOf(t.key)?.spr || "lot/" + t.kind)}<b>${esc(words(t))}</b></p>
      <p class="v-desc">${esc(t.desc || (extra ? "노트에는 없지만 이 컴퓨터에 깔려 있습니다." : ""))}</p>${main}
      ${t.sources.length ? `<h3>소개한 노트 ${t.notes}개</h3>${t.sources.map(noteRow).join("")}` : ""}
      ${g && t.installed.length ? `<h3>건물 ${lv}단계</h3><p class="v-note">${t.state === "idle" ? "써 보기 전에는 수입이 없습니다." : `하루에 ${daily(lv)}코인이 모입니다${recent(t) ? " (최근에 써서 두 배)" : ""}.${next ? ` ${lv + 1}단계로 올리면 ${daily(lv + 1)}코인이 모입니다.` : ""}`}</p>
        <div class="v-marks">${next ? `<button class="btn line" data-do="up" ${why ? "disabled" : ""}>${lv + 1}단계로 올리기 · ${won(next)}코인</button>` : ""}${lv > 1 ? `<button class="btn" data-do="down">한 단계 내리기 · ${won(g.level_cost[lv - 1])}코인 돌려받기</button>` : ""}</div>${next && why ? `<p class="v-note">${why}</p>` : ""}` : ""}
      ${extra ? "" : `<p class="v-foot"><a href="#tools" data-go="tools" data-tool="${esc(t.key)}">도구 창고에서 보기</a>${t.url ? `<a href="${esc(t.url)}" target="_blank" rel="noopener">${t.repo ? "GitHub 열기" : "공식 페이지 열기"}</a>` : ""}</p>`}</div>`;
  },
  hall() {
    const g = V.game, r = g?.rank, built = [...tools.values()].filter((t) => t.installed.length).length;
    if (!g) return top(HALL) + `<div class="v-body"><p class="v-note">${esc(V.game_error)}</p></div>`;
    const total = r.total ?? r.tried, d = g.daily, lines = [["정리한 노트", g.earned.notes], ["설치한 도구", g.earned.built], ["처음 써 본 도구", g.earned.tried], ["사용 횟수", g.earned.uses]];
    return top(`${HALL} · ${esc(r.name)}`) + `<div class="v-body"><p class="v-desc">모은 도구 ${V.tools.length}개, 지은 집 ${built}채, 써 본 도구 ${r.tried}개.</p>
      ${r.next ? `<div class="bar" role="img" aria-label="${r.next} 중 ${total}"><i style="width:${Math.round((total - r.need) / (r.next - r.need) * 100)}%"></i></div><p class="v-note">섬 레벨을 모두 더하면 ${total}입니다. ${r.next}부터 ‘${esc(r.next_name)}’ 등급입니다.</p>` : ""}
      ${g.income ? `<button class="btn main" data-do="collect">그동안 모인 ${won(g.income)}코인 받기</button>` : ""}
      ${d ? `<h3>날마다 모이는 코인 ${won(d.islands + d.buildings + d.decos)}</h3><table class="v-sum">${[["섬 레벨", d.islands], ["써 본 건물", d.buildings], ["꾸미기", d.decos]].map(([n, v]) => `<tr><td>${n}</td><td class="num">${won(v)}</td></tr>`).join("")}</table>
      <p class="v-note">건물을 올리거나 도구 옆에 꾸미기를 놓으면 더 모입니다. 최근 14일 안에 쓴 도구의 건물은 두 배입니다. 7일치까지 쌓입니다.</p>` : ""}
      <h3>코인이 모인 곳</h3><table class="v-sum">${lines.map(([n, e]) => `<tr><td>${n}</td><td class="num">${won(e.count)} × ${e.each}</td><td class="num">${won(e.count * e.each)}</td></tr>`).join("")}</table></div>`;
  },
  quests: () => top("부탁") + `<div class="v-body">${(V.game?.quests || []).map((q) => `<div class="v-quest"><p>${esc(q.text)}</p><div class="bar" role="img" aria-label="${q.goal}개 중 ${q.now}개"><i style="width:${q.now / q.goal * 100}%"></i></div>
      <div class="v-marks"><span class="v-note">${q.now} / ${q.goal}</span>${q.now >= q.goal ? `<button class="btn main sm" data-claim="${esc(q.id)}">${q.reward}코인 받기</button>` : `<span class="v-note">끝내면 ${q.reward}코인</span>${q.key ? `<button class="btn line sm" data-tool="${esc(q.key)}">보러 가기</button>` : ""}`}</div></div>`).join("")}</div>`,
  library: () => top(`${KNOW} ${V.knowledge.length}개`, `<p class="v-sub">도구가 나오지 않는 노트입니다</p>`) + `<div class="v-body">${growth(KNOW)}${V.knowledge.map((n, i) => (i % 10 ? "" : `<h3 id="v-shelf-${i / 10}">책꽂이 ${i / 10 + 1}</h3>`) + noteRow(n)).join("")}</div>`,
  deco: () => top("꾸미기", `<p class="v-sub num">${ico("tag", "s")}${won(V.game.coins)}코인</p>${V.game.daily ? `<p class="v-note">도구 옆에 놓으면 날마다 모이는 코인이 늘어납니다. 같은 꾸미기는 도구 하나에 한 번만 셉니다.</p>` : ""}`) + `<div class="v-body v-shop" role="group" aria-label="놓을 것 고르기">${V.game.shop.map((s) => `<button data-buy="${s.type}" aria-pressed="${st.deco?.type === s.type}" ${!s.open || s.price > V.game.coins ? "disabled" : ""}>${pic("deco/" + s.type)}<b>${esc(s.name)}</b><small class="num">${s.open ? `${s.price}코인` : `‘${esc(s.rank_name)}’부터`}</small><small>${effect(s)}</small></button>`).join("")}</div>`,
  thing() {
    const d = V.game.decos.find((d) => d.id === st.arg), s = V.game.shop.find((s) => s.type === d.type);
    return top(esc(s.name)) + `<div class="v-body"><p class="v-state">${pic("deco/" + d.type)}${s.bonus ? `<b>하루 +${d.gain}코인</b>` : ""}</p>${s.bonus ? `<p class="v-note">${effect(s)}. 같은 꾸미기는 도구 하나에 한 번만 셉니다.</p>` : ""}<div class="v-marks"><button class="btn line" data-do="move">옮기기</button><button class="btn line" data-do="remove">치우고 ${s.price}코인 돌려받기</button></div></div>`;
  },
};
const noteRow = (n) => `<button class="v-row v-n" data-note="${esc(n.id)}">${ico({ video: "video", article: "article", text: "text" }[n.kind] || "note")}<span>${esc(n.title)}</span><small class="num">${esc((n.date || "").slice(5).replace("-", "."))}</small></button>`;

function show(name, arg, focus) {
  const p = ui.panel, same = st.panel === name && !p.hidden, y = same ? p.querySelector(".v-body")?.scrollTop : 0, was = p.hidden;
  st.panel = name; st.arg = arg;
  if (name !== "tool") st.sel = null;
  if (st.deco && name !== "deco") endDeco(true);
  const whole = Math.abs(cam.s - fit()) < .01, box = name === "ship" && cargo();   // 전체를 보던 중이면 판이 열려도 전체가 보이게
  p.hidden = false; p.className = "v-panel p-" + name;
  p.innerHTML = PANELS[name]();
  if (name === "list" && PHONE.matches) p.querySelector(".v-find").append(ui.find);
  if (y) p.querySelector(".v-body").scrollTop = y;
  if (name === "library" && arg !== undefined && !same) p.querySelector("#v-shelf-" + arg)?.scrollIntoView();
  if (focus) p.querySelector("h2").focus({ preventScroll: true });
  root.classList.add("paneled"); hud();
  if (box) redraw();   // 상자를 열었다
  if (whole) goAll(); else view();
}
function hide(back = true) {
  if (ui.panel.hidden) return;
  if (st.deco) endDeco(true);
  if (PHONE.matches) ui.hud.append(ui.find);
  const inside = ui.panel.contains(document.activeElement), whole = Math.abs(cam.s - fit()) < .01;
  ui.panel.hidden = true; ui.panel.innerHTML = ""; st.panel = ""; st.sel = null; root.classList.remove("paneled");
  if (st.unused || st.query) { st.unused = false; ui.input.value = st.query = ""; redraw(); }
  if (inside && back) map.focus({ preventScroll: true });
  hud(); if (whole) goAll(); else glide({}, true);
}
/* 판을 그대로 두고 새 자료로 다시 */
function refresh(seats) {
  redraw(seats);
  if (st.panel === "tool" && !tools.has(st.sel) || st.panel === "thing" && !V.game?.decos.some((d) => d.id === st.arg)) hide();
  else if (st.panel) { const id = document.activeElement?.dataset?.do; show(st.panel, st.arg); if (id) ui.panel.querySelector(`[data-do="${id}"]`)?.focus(); }
  hud();
}

/* 맨 윗줄 */
function hud() {
  const g = V.game, q = g?.quests.filter((q) => q.now >= q.goal).length;
  ui.left.innerHTML = `<h1 tabindex="-1">픽셀 마을</h1>`
    + (g ? `<button class="btn v-coin num" data-show="hall" title="회관: 코인이 모인 곳과 마을 등급"><i></i>${won(g.coins)}</button>${g.income ? `<button class="btn main sm" data-do="collect">+${won(g.income)} 받기</button>` : ""}`
       : `<button class="btn line v-bad" data-show="hall">${ico("warn")}마을 저장을 읽지 못했습니다</button>`)
    + `<button class="btn line" data-do="unused" aria-pressed="${st.unused}">안 써 본 것</button>`
    + (g ? `<button class="btn line" data-show="quests" aria-pressed="${st.panel === "quests"}">부탁${q ? `<b class="v-dot num">${q}</b>` : ""}</button><button class="btn line" data-do="deco" aria-pressed="${!!st.deco}">꾸미기</button>${g.ship ? `<button class="btn line" data-show="ship" aria-pressed="${st.panel === "ship"}">탐험선${cargo() ? `<b class="v-dot">!</b>` : g.ship.at ? `<b class="v-dot">…</b>` : ""}</button>` : ""}` : "");
  ui.kinds.innerHTML = Object.entries(KINDS).map(([name, [k, tip]]) => `<button class="chip" data-kind="${k}" aria-pressed="${st.kind === k}" title="${tip}">${roofOf(k)}${name}</button>`).join("");
  ui.bar.hidden = true;
  if (st.deco) {
    const touch = st.spot && st.touch, d = st.deco, s = d.type && g.shop.find((s) => s.type === d.type);
    bar(touch && (s || d.move) ? `<span>${s ? `${esc(s.name)} · ${s.price}코인` : "여기로 옮길까요?"}</span><button class="btn main sm" data-do="put">놓기</button><button class="btn sm" data-do="unput">취소</button>`
      : `<span>${s || d.move ? "빈자리를 누르세요" : "놓을 것을 고르세요"}</span>${st.undo ? `<button class="btn line sm" data-do="undo">${ico("undo")}되돌리기</button>` : ""}<button class="btn sm" data-do="end">끝내기</button>`);
  } else if (!st.panel) hint();
}
const bar = (html) => { ui.bar.innerHTML = html; ui.bar.hidden = false; };
/* 첫 방문: 짧은 한마디씩 다섯 번. 닫으면 다시 나오지 않는다 */
function hint() {
  const n = Number(mem.get("hint") || 0), first = [...tools.values()].find((t) => t.state === "idle");
  if (!V.game || n > (V.game.ship ? 4 : 3)) return;
  if (n === 1 && !first) { mem.set("hint", 2); return hint(); }
  const [text, name, act] = [["건물은 설치한 도구, 빈 터는 아직 설치하지 않은 도구예요", "다음", "h0"], [`느낌표가 뜬 ${esc(cutName(first?.name || "", 20))}: 설치하고 한 번도 안 썼어요`, "보러 가기", "h1"],
    [`지금까지 ${won(V.game.coins)}코인 모았어요`, "어떻게 모였나", "h2"], ["모은 코인으로 마을을 꾸며 보세요", "꾸미기", "h3"], ["탐험선을 보내면 요즘 뜨는 새 도구를 찾아 와요", "탐험선", "h4"]][n];
  bar(`<span>${text}</span><button class="btn main sm" data-do="${act}">${name}</button><button class="btn sm" data-do="hintoff" aria-label="도움말 닫기">${ico("x")}</button>`);
}

// ═════════ 8. 하는 일 ═════════
async function load(first) {
  const v = await api("/api/village");
  if (!root?.isConnected) return;
  readData(v); if (!first) { refresh(true); news(); }
}
const today = () => new Date().toLocaleDateString("sv");
const SAIL = () => V.themes.slice(0, -1);   // '기타'로는 보내지 않는다
/* 탐험선: 값과 창고에 넣는 일은 서버가 하고, 여기서는 나가 있는 동안 어디까지 했는지 물어본다 */
let lookout = 0;
function watchShip() {
  clearInterval(lookout);
  lookout = setInterval(async () => {
    let s; try { s = await api("/api/village/ship"); } catch { return; }   // 앱이 꺼졌으면 다시 켤 때까지 기다린다
    if (!root?.isConnected || !st.sail) return clearInterval(lookout);
    if (s.step) { if (s.step !== st.sail.step) { st.sail.step = s.step; if (st.panel === "ship") show("ship"); } return; }
    clearInterval(lookout);
    const had = V.game.ship.trips[0]?.key;
    st.sail = { ...st.sail, phase: "back", t0: performance.now(), error: s.error };
    try { await load(); } catch (e) { return fail("마을을 다시 읽지 못했습니다")(e); }
    const got = V.game?.ship.trips[0];
    if (got && got.key !== had) st.panel === "ship" ? say(`탐험선이 ${got.name} 도구를 가져왔습니다`) : toast({ kind: "ok", title: "탐험선이 새 도구를 가져왔습니다", body: got.name, actions: [{ label: "상자 열기", fn: () => { if (!root) return openVillage(); landed(); show("ship", undefined, true); } }] });
    else if (s.error) toast({ kind: "err", title: "탐험선이 빈손으로 돌아왔습니다", body: s.error });
  }, 1200);
}
/* 항구에 닿았다: 가져온 상자를 보여 준다 */
const landed = () => { if (!root || !st.sail) return; st.sail.phase = ""; redraw(); hud(); if (st.panel === "ship") show("ship"); };
async function sail() {
  if (st.busy) return;
  st.busy = true;
  try {
    const r = await api("/api/village/ship", { method: "POST", body: JSON.stringify({ zone: st.port }) });
    if (!root?.isConnected) return;
    V.game = r.game; st.undo = null; st.sail = { phase: "out", t0: performance.now(), step: "", error: "" };
    refresh(); goItem(itemOf("hall"), 1); watchShip();
  } catch (e) { fail("보내지 못했습니다")(e); } finally { st.busy = false; }
}
let told = null;
const tell = (what) => { told?.close(); told = toast(what); };   // 앞 알림의 ‘되돌리기’가 다른 일을 되돌리지 않게 하나만 남긴다
const fail = (title) => (e) => toast({ kind: "err", title, body: e.message });
/* 실제 기록으로 늘어난 코인과 오른 등급을 알린다. 어디까지 알렸는지는 이 브라우저에 적어 두고, 처음 열 때는 적기만 한다 */
const EARNED = { notes: ["정리한 노트", "개"], built: ["설치한 도구", "개"], tried: ["처음 써 본 도구", "개"], uses: ["도구 사용", "번"] };
function news() {
  const g = V.game;
  if (!g) return;
  let old = null;
  try { old = JSON.parse(mem.get("seen")); } catch {}
  const now = Object.fromEntries(Object.entries(g.earned).map(([k, e]) => [k, e.count]));
  const isles = Object.fromEntries(Object.entries(g.islands || {}).map(([z, i]) => [z, i.level]));
  mem.set("seen", JSON.stringify({ ...now, rank: g.rank.index, isles }));
  if (!old) return;
  const grown = Object.keys(isles).filter((z) => old.isles && isles[z] > (old.isles[z] ?? 0));
  if (grown.length) toast({ kind: "ok", title: grown.length === 1 ? `${ZID[grown[0]] || grown[0]} 섬이 ${isles[grown[0]]}레벨이 됐습니다` : `섬 ${grown.length}곳의 레벨이 올랐습니다`, body: grown.length === 1 ? "" : grown.map((z) => `${ZID[z] || z} ${isles[z]}레벨`).join(", ") });
  const more = Object.keys(now).filter((k) => now[k] > old[k]), coins = more.reduce((sum, k) => sum + (now[k] - old[k]) * g.earned[k].each, 0);
  const why = more.map((k) => `${EARNED[k][0]} ${won(now[k] - old[k])}${EARNED[k][1]}`).join(", ");
  if (g.rank.index > old.rank) {
    const opened = g.shop.filter((s) => s.rank > old.rank && s.open).map((s) => s.name).join(", ");
    tell({ kind: "ok", title: `마을 등급이 ‘${g.rank.name}’로 올랐습니다`, body: [coins && `${won(coins)}코인을 받았습니다 (${why}).`, opened && `꾸미기에 새로 열린 것: ${opened}`].filter(Boolean).join(" "),
      actions: [{ label: "회관 보기", fn: () => root ? openItem(itemOf("hall"), true) : openVillage() }] });
  } else if (coins) tell({ kind: "ok", title: `${won(coins)}코인을 받았습니다`, body: why });
}
/* 마을 규칙이 걸린 일은 모두 서버가 정한다. undo는 바로 앞 일 하나만 되돌린다 */
async function act(body, undo) {
  if (st.busy) return null;
  st.busy = true;
  try {
    const r = await api("/api/village", { method: "POST", body: JSON.stringify(body) });
    if (!root?.isConnected) return null;
    V.game = r.game; st.undo = undo ? undo(r) : null;
    return r;
  } catch (e) { fail("하지 못했습니다")(e); return null; } finally { st.busy = false; }
}
async function undo() { const u = st.undo; if (!u) return; st.undo = null; if (await act(u)) { refresh(); say("되돌렸습니다"); } }
async function collect() { const n = V.game.income, r = await act({ do: "collect" }); if (r) { refresh(); tell({ kind: "ok", title: `${won(r.gained ?? n)}코인을 받았습니다`, timeout: 4000 }); } }
async function level(up) {
  const t = tools.get(st.sel), r = await act({ do: up ? "upgrade" : "downgrade", key: t.key }, () => ({ do: up ? "downgrade" : "upgrade", key: t.key }));
  if (r) { refresh(); tell({ kind: "ok", title: `${t.name} 건물이 ${r.game.levels[t.key]}단계가 됐습니다`, actions: [{ label: "되돌리기", fn: undo }] }); }
}
async function status(value, key = st.sel) {
  const t = tools.get(key), next = t.status === value ? "" : value;
  try { await api("/api/toolbox", { method: "PUT", body: JSON.stringify({ key: t.key, status: next }) }); await load(); say(next || "표시를 지웠습니다"); } catch (e) { fail("표시하지 못했습니다")(e); }
}
async function claim(id) { const r = await act({ do: "claim", id }); if (r) { refresh(); tell({ kind: "ok", title: `${r.gained}코인을 받았습니다`, timeout: 4000 }); } }

/* 꾸미기를 놓으면 수입이 느는 곳: 건물이 가장 많은 섬 */
const richest = () => { const n = {}; for (const t of tools.values()) if (t.installed.length) n[t.zone] = (n[t.zone] || 0) + 1; return Object.keys(n).sort((a, b) => n[b] - n[a])[0] || HALL; };
function startDeco(what) {   // {type} 새로 놓기, {move: id} 옮기기
  told?.close();   // 휴대폰에서 알림이 꾸미기 목록을 가리지 않게
  const first = !st.deco;
  st.deco = what; st.spot = null; st.unused = false; st.sel = null;
  if (!what.move) show("deco"); else { ui.panel.hidden = true; st.panel = ""; }
  root.classList.add("placing"); redraw(); hud();
  if (first && PHONE.matches) goZone(richest(), 1.5);
}
function endDeco(keep) { st.deco = st.spot = null; root.classList.remove("placing"); redraw(); if (!keep) { hide(); hud(); } }
async function put(spot) {
  const d = st.deco, to = { zone: spot.isl.zone, n: spot.n };
  if (d.move) {
    const old = V.game.decos.find((x) => x.id === d.move);
    if (await act({ do: "move", id: d.move, ...to }, () => ({ do: "move", id: d.move, zone: old.zone, n: old.n }))) { endDeco(); tell({ kind: "ok", title: "옮겼습니다", actions: [{ label: "되돌리기", fn: undo }] }); }
  } else if (d.type && await act({ do: "place", type: d.type, ...to }, (r) => ({ do: "remove", id: r.game.decos.at(-1).id }))) {
    st.spot = null; say(`${shopName(d.type)} 놓았습니다. 남은 코인 ${won(V.game.coins)}`); refresh();
  }
}
async function removeDeco() {
  const d = V.game.decos.find((x) => x.id === st.arg);
  if (await act({ do: "remove", id: d.id }, () => ({ do: "place", type: d.type, zone: d.zone, n: d.n }))) { refresh(); tell({ kind: "ok", title: `${shopName(d.type)} 치웠습니다`, actions: [{ label: "되돌리기", fn: undo }] }); }
}

/* 섬으로 다가간다. 상징물이나 팻말을 눌렀으면 섬 레벨도 보여 준다 */
function openZone(name, tell, focus) {
  if (tell && V.game?.islands) show(name === HALL ? "hall" : name === KNOW ? "library" : "zone", name === KNOW ? undefined : name, focus);
  goZone(name);
}
function openItem(it, far, focus) {
  const id = it.id;
  if (id === "hall" || id === "board") show(id === "hall" ? "hall" : "quests", undefined, focus);
  else if (id === "ship" || id === "crate") show("ship", undefined, focus);
  else if (id.startsWith("shelf:")) show("library", it.n, focus);
  else if (id.startsWith("zone:")) return it.isl.name === KNOW && !it.ground ? show("library", undefined, focus) : openZone(it.isl.name, !it.ground, focus);
  else if (it.deco) show("thing", it.deco.id, focus);
  else { if (mem.get("hint") === "1" && it.tool.state === "idle") mem.set("hint", 2); st.sel = id; show("tool", undefined, focus); }
  const now = itemOf(id), [w, h] = room(), x = T.x + now.u * T.s, y = T.y + now.v * T.s;
  if (far) goItem(now); else if (x < 60 || x > w - 60 || y < 90 || y > h - 40) glide({ x: now.u, y: now.v - 20 });
}
const say = (text) => { ui.live.textContent = text; };

// ═════════ 9. 누르기와 글쇠 ═════════
/* 화면의 한 점 아래에 있는 것. 그림의 빈 곳은 지나가고, 그림이 없으면 땅의 자리로 찾는다 */
function pick(px, py) {
  const x = (px - T.x) / T.s, y = (py - T.y) / T.s, X = x + L.U, Y = y + L.V, gx = Y + X / 2, gy = Y - X / 2;
  const isl = [...L.isl.values()].find((s) => gx >= s.x && gy >= s.y && gx < s.x + W && gy < s.y + s.h);
  const n = isl ? isl.cells.findIndex(([a, b]) => gx >= a && gx < a + DX && gy >= b && gy < b + DY) : -1;
  if (st.deco) return n >= 0 && isl.name !== KNOW && !isl.used.has(n) ? { isl, n } : null;
  const i = x | 0, j = y | 0, wide = atlas.width;
  for (let k = items.length - 1; k >= 0; k--) { const it = items[k], a = window.VILLAGE_ATLAS[it.spr]; if (it.id && i >= it.x && j >= it.y && i < it.x + it.w && j < it.y + it.h && solid[(a[1] + j - it.y) * wide + a[0] + i - it.x]) return it; }
  return (n >= 0 && items.find((it) => it.id && it.isl === isl && it.n === n)) || (isl && { id: "zone:" + isl.name, isl, ground: true }) || null;
}
const fingers = new Map();
let drag = null, wheel = 0;
const where = (e) => { const b = map.getBoundingClientRect(); return [e.clientX - b.left, e.clientY - b.top]; };
function down(e) {
  if (e.target.closest("button:not(.v-sign)") || e.button > 0) return;
  map.setPointerCapture(e.pointerId); fingers.set(e.pointerId, where(e));
  const [x, y] = where(e); cancelAnimationFrame(run); st.goal = null;
  drag = { x, y, cx: cam.x, cy: cam.y, moved: false, sign: e.target.closest(".v-sign")?.dataset.sign };
  if (fingers.size === 2) { const [a, b] = [...fingers.values()]; drag = { pinch: Math.hypot(a[0] - b[0], a[1] - b[1]), s: cam.s, moved: true, x: (a[0] + b[0]) / 2, y: (a[1] + b[1]) / 2 }; drag.wx = (drag.x - T.x) / T.s; drag.wy = (drag.y - T.y) / T.s; }
}
function move(e) {
  const [x, y] = where(e);
  if (!fingers.has(e.pointerId)) { if (e.pointerType === "mouse" && !e.target.closest("button")) hover(x, y); return; }
  fingers.set(e.pointerId, [x, y]);
  if (drag.pinch && fingers.size === 2) {
    const [a, b] = [...fingers.values()], [w, h] = room(), mx = (a[0] + b[0]) / 2, my = (a[1] + b[1]) / 2;
    const s = Math.max(fit(), Math.min(3, drag.s * Math.hypot(a[0] - b[0], a[1] - b[1]) / drag.pinch));
    Object.assign(cam, clampCam({ s, x: drag.wx - (mx - w / 2) / s, y: drag.wy - (my - h / 2) / s })); later();
  } else if (!drag.pinch) {
    if (!drag.moved && Math.hypot(x - drag.x, y - drag.y) < 5) return;
    if (!drag.moved) { drag.moved = true; map.classList.add("drag"); }
    Object.assign(cam, clampCam({ s: cam.s, x: drag.cx - (x - drag.x) / cam.s, y: drag.cy - (y - drag.y) / cam.s })); later();
  }
}
const later = () => { frame ||= requestAnimationFrame(() => { frame = 0; view(); }); };
function up(e) {
  if (!fingers.delete(e.pointerId)) return;
  map.classList.remove("drag");
  if (drag.pinch) { if (!fingers.size) { const near = steps().reduce((a, s) => Math.abs(s - cam.s) < Math.abs(a - cam.s) ? s : a); if (cam.s > 1) glide({ s: near }, true); else placeSigns(), view(); drag = null; } return; }
  const [x, y] = where(e), { moved, sign } = drag; drag = null;
  if (moved || e.type === "pointercancel") return;
  if (sign) return openZone(sign, !PHONE.matches);
  if ([st.box, st.sail?.phase && st.sail.hit].some((b) => b && x >= b[0] && x <= b[2] && y >= b[1] && y <= b[3]) && !st.deco) return show("ship");
  if (st.bubble && x >= st.bubble[0] && x <= st.bubble[2] && y >= st.bubble[1] && y <= st.bubble[3]) return collect();
  const it = pick(x, y);
  st.touch = e.pointerType === "touch";
  if (st.deco) { if (it && (st.deco.type || st.deco.move)) { if (st.touch) { st.spot = it; hud(); view(); } else put(it); } return; }
  if (it) openItem(it); else hide(false);
}
function hover(x, y) {
  const it = pick(x, y);
  if (st.deco) { if (it?.n !== st.spot?.n || it?.isl !== st.spot?.isl) { st.spot = it; paintTop(); } map.style.cursor = it ? "pointer" : ""; return; }
  const id = it && !it.ground ? it.id : null;
  if (id !== st.hover) { st.hover = id; paintTop(); }
  map.style.cursor = it ? "pointer" : "";
}
/* 방향 글쇠: 그 방향에서 가장 가까운 것으로 */
function walk(dx, dy) {
  const all = st.deco ? [...L.isl.values()].filter((s) => s.name !== KNOW).flatMap((s) => s.cells.map((c, n) => ({ isl: s, n, c })).filter((c) => !s.used.has(c.n)).map((c) => { const [u, v] = at(...mid(c.c)); return { ...c, u, v }; }))
    : items.filter((it) => it.id && !it.id.startsWith("zone") && (!picked() || picked().has(it.id)));
  const now = st.deco ? all.find((c) => c.isl === st.spot?.isl && c.n === st.spot.n) : itemOf(st.hover || st.sel), from = now || { u: cam.x, v: cam.y };
  let best = null;
  for (const it of all) { const u = it.u - from.u, v = (it.v - from.v) * 2, go = u * dx + v * dy, off = Math.abs(u * dy) + Math.abs(v * dx); if (it === now || (now && go <= 4)) continue; const c = now ? go + off * 2.2 : Math.hypot(u, v); if (!best || c < best[0]) best = [c, it]; }
  if (!best) return;
  const it = best[1], [w, h] = room(), x = T.x + it.u * T.s, y = T.y + it.v * T.s;
  if (st.deco) { st.spot = it; st.touch = false; say(`${it.isl.name} ${it.n + 1}번째 자리`); }
  else { st.hover = it.id; const t = it.tool; say(t ? `${t.name}, ${kindName(t)}, ${it.isl.name}, ${words(t)}` : it.deco ? shopName(it.deco.type) : it.id === "hall" ? HALL : it.id === "board" ? "부탁 안내판" : it.id === "ship" ? "탐험선" : it.id === "crate" ? "탐험선이 가져온 상자" : `기타 지식 책꽂이 ${it.n + 1}`); }
  if (x < 70 || x > w - 70 || y < 90 || y > h - 60) glide({ x: it.u, y: it.v }, true); else paintTop();
}
function keys(e) {
  const typing = /^(INPUT|TEXTAREA)$/.test(e.target.tagName);
  if (e.key === "Escape") {
    if (st.deco) endDeco(); else if (typing && st.query) search(""); else if (st.panel) hide(); else if (st.kind || st.hover) { st.kind = ""; st.hover = null; redraw(); hud(); } else return;
    return e.stopPropagation();
  }
  if (typing) { if (e.key === "Enter" && !e.isComposing) ui.panel.querySelector(".v-row")?.click(); return; }
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z" && st.undo) { e.preventDefault(); return undo(); }
  if (e.target !== map || e.ctrlKey || e.metaKey || e.altKey) return;
  const way = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
  if (way) walk(...way);
  else if (e.key === "Enter" || e.key === " ") { if (st.deco) st.spot && put(st.spot); else if (st.hover && itemOf(st.hover)) openItem(itemOf(st.hover), false, true); }
  else if (e.key === "+" || e.key === "=") stepZoom(1); else if (e.key === "-") stepZoom(-1); else if (e.key === "0") goAll(); else return;
  e.preventDefault();
}
function search(q) { ui.input.value = st.query = q; st.unused = false; redraw(); show("list"); }
const DO = {
  close: () => hide(), sail, recall: () => api("/api/village/ship", { method: "DELETE" }).catch(fail("불러들이지 못했습니다")), collect, undo, up: () => level(true), down: () => level(false), end: () => endDeco(), put: () => put(st.spot), unput: () => { st.spot = null; hud(); view(); },
  list: () => st.panel === "list" && !st.unused ? hide() : (st.unused = false, redraw(), show("list", undefined, true)),
  unused: () => { if (st.unused) return hide(); st.query = ui.input.value = ""; st.unused = true; redraw(); show("list"); goAll(); },
  deco: () => st.deco ? endDeco() : startDeco({ type: null }), move: () => startDeco({ move: st.arg }), remove: removeDeco,
  motion: () => { mem.set("motion", moving() ? "off" : "on"); motionButton(); tick(); },
  h0: () => { mem.set("hint", 1); hud(); }, h1: () => { mem.set("hint", 2); openItem(itemOf([...tools.values()].find((t) => t.state === "idle").key), true); },
  h2: () => { mem.set("hint", 3); show("hall"); }, h3: () => { mem.set("hint", 4); DO.deco(); }, h4: () => { mem.set("hint", 9); show("ship", undefined, true); },
  hintoff: () => { mem.set("hint", 9); hud(); },
};
function click(e) {
  const b = e.target.closest("button, summary"), d = b?.dataset;
  if (!b) return;
  if (d.do) DO[d.do]();
  else if (d.show) st.panel === d.show ? hide() : show(d.show, undefined, true);
  else if (d.zoom) { const z = Number(d.zoom); if (z) glide({ s: z }); else goAll(); }
  else if (d.kind) { st.kind = st.kind === d.kind ? "" : d.kind; redraw(); hud(); if (st.panel === "list") show("list"); }
  else if (d.tool) { st.unused = st.unused && st.panel === "list"; openItem(itemOf(d.tool), true, true); }
  else if (d.note) open(d.note);
  else if (d.copy) copyMarkdown(d.copy, b, true);
  else if (d.status) status(d.status, d.key);
  else if (d.port) { st.port = d.port; show("ship"); ui.panel.querySelector(`[data-port="${CSS.escape(d.port)}"]`).focus(); }
  else if (d.harbor) { st.port = d.harbor; show("ship", undefined, true); }
  else if (d.claim) claim(d.claim);
  else if (d.buy) { st.deco = { type: d.buy }; show("deco"); ui.panel.querySelector(`[data-buy="${d.buy}"]`).focus(); }
  else if (d.goZone) goZone(d.goZone);
  else if (d.sign) openZone(d.sign, true);
  else if (b.tagName === "SUMMARY") { const z = b.parentElement, name = z.dataset.zone; st.openZone = z.open ? "" : name; if (!z.open) goZone(name); }
}

// ═════════ 10. 시작과 끝 ═════════
let ready = null, watcher = null, timer = 0, off = null;
/* 그림판과 모양 파일은 처음 한 번만 */
const prepare = () => ready ??= new Promise((ok, no) => {
  const link = Object.assign(document.createElement("link"), { rel: "stylesheet", href: "/static/village.css?v=3" }), s = Object.assign(document.createElement("script"), { src: "/static/village/atlas.js?v=2" }), img = new Image();
  const wait = [link, s, img].map((x) => new Promise((a, b) => { x.onload = a; x.onerror = () => b(new Error("마을 그림을 불러오지 못했습니다")); }));
  document.head.append(link, s); img.src = "/static/village/atlas.png?v=2"; atlas = img;
  Promise.all(wait).then(ok, (e) => { ready = null; no(e); });
});
const motionButton = () => { ui.motion.hidden = !CALM.matches; ui.motion.textContent = moving() ? "움직임 끄기" : "움직임 켜기"; };
/* 움직이는 것이 있을 때만 1초에 12번 다시 그린다 */
function tick() {
  clearInterval(timer); timer = 0;
  if (moving()) timer = setInterval(() => { if (!document.hidden && !st.goal && !drag?.moved) paintTop(); }, 84); else if (world) paintTop();
}
const SEA = () => DARK.matches ? "#1f4159" : "#97e2f7";
/* 물결: 배경 무늬 한 장 */
function water() {
  const c = canvas(320, 240), g = c.getContext("2d"), dark = DARK.matches;
  g.fillStyle = SEA(); g.fillRect(0, 0, 320, 240);
  for (let i = 0; i < 26; i++) { const h = hash("물" + i * 7), x = h % 300, y = (h >> 9) % 230, w = 5 + (h >> 18) % 9; g.fillStyle = i % 3 ? (dark ? "#2b5470" : "#c4f3fd") : (dark ? "#1a3a51" : "#82d4ee"); g.fillRect(x, y, w, 1); if (i % 3 === 1) g.fillRect(x + 3, y + 2, w - 5, 1); }
  return `url(${c.toDataURL()})`;
}
function theme() { skins = {}; colors(); ui.world.style.setProperty("--water", water()); map.style.backgroundColor = SEA(); redraw(); }

window.showVillage = async (el) => {
  window.hideVillage();
  root = el; root.innerHTML = `<div class="empty">마을을 불러오는 중입니다.</div>`;
  try { await Promise.all([prepare(), load(true)]); } catch (e) {
    if (root === el) { el.innerHTML = `<div class="empty loadfail"><h1>픽셀 마을</h1><p>${esc(e.message)}</p><button class="btn line">다시 시도</button></div>`; el.querySelector("button").onclick = () => window.showVillage(el); }
    return;
  }
  if (root !== el || !el.isConnected) return;
  Object.assign(st, { query: "", unused: false, kind: "", sel: null, hover: null, deco: null, spot: null, panel: "", undo: null, busy: false, sail: V.game?.ship?.at ? { phase: "sea", t0: 0, step: "", error: "" } : null }); L = null; world = null; fingers.clear(); drag = null;
  el.className = "v-root";
  el.innerHTML = `<div class="v-hud"><div class="v-left"></div><div class="v-kinds" role="group" aria-label="종류만 보기"></div>
      <div class="search v-search">${ico("search")}<input class="field" type="search" placeholder="도구 찾기" aria-label="마을에서 도구 찾기"></div><button class="btn line v-guide" data-do="list">${ico("list")}안내판</button></div>
    <div class="v-stage"><div class="v-map" tabindex="0" role="application" aria-label="픽셀 마을 지도. 방향 글쇠로 옮기고 Enter로 엽니다. 모든 도구는 안내판에 글로도 있습니다."><div class="v-world"></div><canvas class="v-top"></canvas><div class="v-signs"></div>
      <div class="v-zoom"><button class="btn line sm" data-do="motion" hidden></button><div class="seg" role="group" aria-label="보는 거리">${ZOOMS.map(([n, z]) => `<button data-zoom="${z}">${n}</button>`).join("")}</div></div>
      <div class="v-bar" hidden></div></div><aside class="v-panel" aria-label="마을 정보" hidden></aside></div><div class="vh" role="status"></div>`;
  const q = (s) => el.querySelector(s);
  map = q(".v-map"); top2d = q(".v-top").getContext("2d");
  ui = { hud: q(".v-hud"), left: q(".v-left"), kinds: q(".v-kinds"), find: q(".v-search"), input: q("input"), world: q(".v-world"), signs: q(".v-signs"), zoom: q(".v-zoom"), motion: q("[data-do=motion]"), bar: q(".v-bar"), panel: q(".v-panel"), live: q("[role=status]") };
  el.onclick = click; el.onkeydown = keys;
  map.onpointerdown = down; map.onpointermove = move; map.onpointerup = map.onpointercancel = up;
  map.onpointerleave = () => { if (st.hover || (st.deco && !st.touch && st.spot)) { st.hover = null; if (!st.touch) st.spot = null; paintTop(); } };
  map.oncontextmenu = (e) => { e.preventDefault(); if (st.deco) endDeco(); };
  map.onwheel = (e) => { e.preventDefault(); wheel += e.deltaY * (e.deltaMode ? 30 : 1); if (Math.abs(wheel) < 60 || st.goal) return; const [x, y] = where(e); stepZoom(wheel < 0 ? 1 : -1, x, y); wheel = 0; };
  ui.input.oninput = () => { st.query = ui.input.value; st.unused = false; redraw(); if (st.panel !== "list" || !PHONE.matches) show("list"); else { ui.panel.querySelector(".v-body").innerHTML = new DOMParser().parseFromString(PANELS.list(), "text/html").querySelector(".v-body").innerHTML; } };
  hud(); motionButton(); theme(); goHome();
  const change = () => theme(), wide = () => { hide(); redraw(true); goHome(); };
  DARK.addEventListener("change", change); PHONE.addEventListener("change", wide); CALM.addEventListener("change", motionButton);
  off = () => { DARK.removeEventListener("change", change); PHONE.removeEventListener("change", wide); CALM.removeEventListener("change", motionButton); };
  let was = fit();
  watcher = new ResizeObserver(() => { const f = fit(); if (Math.abs(cam.s - was) < .01) goHome(); else Object.assign(cam, clampCam(cam)); was = f; placeSigns(); view(); });
  watcher.observe(map); tick(); news(); if (st.sail) watchShip();
};
function goHome() { cam.s = fit(); const b = L.box; Object.assign(cam, clampCam({ s: cam.s, x: (b[0] + b[2]) / 2, y: PHONE.matches ? b[1] : (b[1] + b[3]) / 2 })); placeSigns(); view(); }
window.hideVillage = () => { clearInterval(timer); clearInterval(lookout); cancelAnimationFrame(run); cancelAnimationFrame(frame); frame = 0; timer = 0; watcher?.disconnect(); off?.(); watcher = off = root = world = st.goal = null; };
})();
