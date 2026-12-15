"""도구 창고: 노트 요약(summary.md)에 나온 GitHub 저장소·스킬·플러그인·MCP를 한곳에 모은다.

모으기는 부를 때마다 요약 파일에서 다시 한다 (규칙 기반이라 AI 사용량을 쓰지 않는다). 사용자가 붙인 ⭐·상태·메모만
notes/_toolbox.json에 따로 둔다. 그래서 노트를 지우거나 다시 요약하면 창고 목록도 따라 바뀌고, 붙여 둔 표시·메모는 남는다.

항목 하나 = GitHub 저장소 하나(gh:주인/저장소) 또는 저장소 주소 없이 설치 명령만 나온 플러그인·MCP(plugin:이름@마켓, mcp:이름).
플러그인·MCP 이름이 노트에 나온 저장소 이름과 같으면 그 저장소 항목에 설치 명령으로 붙인다.
"""
import json
import re
import threading

from . import config, pipeline as P

USER_FILE = "_toolbox.json"
STATUSES = ("", "써 볼 것", "쓰는 중", "써 봄", "안 맞음")
TYPES = ("스킬", "플러그인", "MCP", "오픈소스")
MEMO_MAX = 4000
_lock = threading.Lock()

_GH = re.compile(r"(?<![\w.-])(?:https?://)?(?:www\.)?github\.com/([A-Za-z0-9][A-Za-z0-9-]{0,38})/([A-Za-z0-9_.-]+)(/[^\s)`>\]]*)?", re.I)
# github.com/<여기>가 사용자·저장소가 아닌 경우
_NOT_OWNER = {"features", "orgs", "topics", "sponsors", "settings", "marketplace", "trending", "login", "about", "apps",
              "collections", "search", "notifications", "pricing", "enterprise", "customer-stories", "readme", "site",
              "security", "explore", "new", "organizations", "codespaces", "users", "issues", "pulls"}
# 설치 명령 (명령 글자는 ASCII만: '...add a/b로' 같은 조사·'→ /reload-plugins' 같은 안내는 빠진다. 백틱도 끊는다)
_CMD = re.compile(r"(?:(?:/plugin|claude plugin|agy plugin) install|npx skills add|claude mcp add|git clone)"
                  r"[ \t]+[!-_a-~]+(?:[ \t]+[!-_a-~]+)*")
_PLUGIN = re.compile(r"install\s+([A-Za-z0-9_.-]+)@([A-Za-z0-9_.-]+)")
_MCP_NAME = re.compile(r"claude mcp add\s+(?:-{1,2}[\w-]+(?:[ =](?!-)[^\s]+)?\s+)*([A-Za-z0-9_.-]+)")
_ASK = re.compile(r"(?:https?://)?github\.com/\S+?[^\n]*?설치해\s?(?:줘|주세요)")   # Claude에게 '<주소> 설치해 줘'
_LINKED = r"\[([^\]\n]{1,80})\]\(\s*{url}/?\s*\)\s*(?:[—–]|-{1,2}|:)\s*(.+)"   # [이름](주소) — 설명
_TICKED = r"`([^`\n]{1,60})`\s*\(\s*`?{url}/?`?"                                # `이름`(`주소`, ★…)
_TS_TAIL = re.compile(r"\s*`?\[(?:\d{1,2}:)?\d{1,2}:\d{2}(?:\s*[~–-]\s*(?:\d{1,2}:)?\d{1,2}:\d{2})?\]`?\s*$")
_LABEL_TAIL = re.compile(r"\s*(?:\(?GitHub\)?|저장소|소스 저장소|GitHub 저장소)$", re.I)


def _repo_key(owner: str, repo: str) -> tuple[str, str] | None:
    repo = re.sub(r"\.git$", "", repo.rstrip("."), flags=re.I)
    if not repo or owner.lower() in _NOT_OWNER or repo in {".", ".."}:
        return None
    return f"gh:{owner.lower()}/{repo.lower()}", f"{owner}/{repo}"


def _clean(line: str) -> str:
    """요약의 한 줄 → 화면에 보일 글 (목록 기호·강조·링크 문법 제거)."""
    s = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", line.strip())
    s = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", s)
    s = s.replace("**", "").replace("`", "")
    return re.sub(r"\s+", " ", s).strip()[:220]


def _type(it: dict) -> str:
    name = it["name"].lower() + " " + it.get("repo", "").lower()
    cmds = " ".join(it["installs"]).lower()
    desc = (it.get("desc") or "").lower()
    if "mcp" in name or "claude mcp add" in cmds or it["key"].startswith("mcp:"):
        return "MCP"
    if "plugin install" in cmds or "plugin" in name or "플러그인" in desc or it["key"].startswith("plugin:"):
        return "플러그인"
    if "skill" in name or "npx skills" in cmds or "스킬" in desc:
        return "스킬"
    return "오픈소스"


def _scan(text: str) -> tuple[dict, list[tuple[str, str, str]]]:
    """요약 한 편 → ({gh키: {name, repo, desc, line, installs}}, [(플러그인·MCP 키, 이름 후보들, 명령)])."""
    found: dict[str, dict] = {}
    loose: list[tuple[str, tuple[str, ...], str]] = []
    in_code = False
    for raw in text.splitlines():
        if raw.lstrip().startswith("```"):
            in_code = not in_code
            continue
        line = raw.strip()
        repos = []
        for m in _GH.finditer(line):
            k = _repo_key(m.group(1), m.group(2))
            if k and k[0] not in [r[0] for r in repos]:
                repos.append((*k, m))
        for key, repo, m in repos:
            it = found.setdefault(key, {"name": repo.split("/")[1], "repo": repo, "desc": "", "line": "", "installs": []})
            sub = (m.group(3) or "").strip("/")
            if not in_code and not it["line"] and len(repos) <= 2:
                it["line"] = _clean(line)
            if len(repos) == 1 and not sub and not it["desc"]:
                url = r"(?:https?://)?(?:www\.)?github\.com/" + re.escape(repo) + r"(?:\.git)?"
                lm = re.search(_LINKED.replace("{url}", url), line, re.I) or re.search(_TICKED.replace("{url}", url), line, re.I)
                if lm:
                    label = _LABEL_TAIL.sub("", lm.group(1).strip()).strip()
                    if label and label.lower() != repo.lower():
                        it["name"] = label
                    if lm.lastindex >= 2:
                        it["desc"] = _clean(_TS_TAIL.sub("", lm.group(2)))
        ask = _ASK.search(line)
        if ask and len(repos) == 1:
            found[repos[0][0]]["installs"].append("Claude에게: " + ask.group(0).replace("`", "").strip())
        for cm in _CMD.finditer(line):
            cmd = cm.group(0).split(" #")[0].strip().rstrip(".,;:")
            if cmd.startswith(("/plugin", "claude plugin")):
                pm = _PLUGIN.search(cmd)
                if pm:
                    loose.append((f"plugin:{pm.group(1).lower()}@{pm.group(2).lower()}", (pm.group(1), pm.group(2)), cmd))
                continue
            if cmd.startswith("claude mcp add"):
                mm = _MCP_NAME.search(cmd)
                if mm:
                    loose.append((f"mcp:{mm.group(1).lower()}", (mm.group(1),), cmd))
                continue
            target = cmd.split()[3] if cmd.startswith("npx skills add") and len(cmd.split()) > 3 else ""
            gm = _GH.search(cmd)
            if gm:
                k = _repo_key(gm.group(1), gm.group(2))
            elif re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+", target):
                k = _repo_key(*target.split("/"))
            else:
                k = None
            if k:
                it = found.setdefault(k[0], {"name": k[1].split("/")[1], "repo": k[1], "desc": "", "line": "", "installs": []})
                it["installs"].append(cmd)
    return found, loose


def collect() -> list[dict]:
    """모든 완료 노트(묶음·리포트 제외)의 요약에서 도구를 모은다. 많이 나온 순 → 최근 순."""
    items: dict[str, dict] = {}
    loose_all: list[tuple[str, tuple[str, ...], str, dict]] = []
    for m in P.list_notes():
        if m.get("kind") == "bundle" or m.get("status") != "done":
            continue
        text = P._read_cached(config.NOTES_DIR / m["id"] / "summary.md")
        if not text:
            continue
        found, loose = _scan(text)
        src = {"id": m["id"], "title": m.get("title") or m["id"], "date": (m.get("created_at") or "")[:10]}
        for key, f in found.items():
            it = items.setdefault(key, {"key": key, "name": f["name"], "repo": f["repo"],
                                        "url": f"https://github.com/{f['repo']}", "desc": "", "installs": [],
                                        "sources": [], "_tags": {}})
            if f["name"] != f["repo"].split("/")[1] and it["name"] == it["repo"].split("/")[1]:
                it["name"] = f["name"]   # 노트가 붙인 이름(예: Everything Claude Code)이 있으면 그걸로
            it["desc"] = it["desc"] or f["desc"]
            it["installs"] += f["installs"]
            it["sources"].append({**src, "line": f["line"]})
            for t in m.get("tags") or []:
                it["_tags"][t] = it["_tags"].get(t, 0) + 1
        for key, names, cmd in loose:
            loose_all.append((key, names, cmd, m))

    by_name: dict[str, list[str]] = {}
    for key, it in items.items():
        by_name.setdefault(it["repo"].split("/")[1].lower(), []).append(key)
    for key, names, cmd, m in loose_all:
        hits = {k for n in names for k in by_name.get(n.lower(), [])}
        target = next(iter(hits)) if len(hits) == 1 else key   # 이름이 같은 저장소가 딱 하나면 거기에 붙인다
        if target not in items:
            items[target] = {"key": target, "name": names[0], "repo": "", "url": "", "desc": "", "installs": [],
                             "sources": [], "_tags": {}}
        it = items[target]
        it["installs"].append(cmd)
        if m["id"] not in {s["id"] for s in it["sources"]}:
            it["sources"].append({"id": m["id"], "title": m.get("title") or m["id"],
                                  "date": (m.get("created_at") or "")[:10], "line": ""})
            for t in m.get("tags") or []:
                it["_tags"][t] = it["_tags"].get(t, 0) + 1

    user = load_user()
    short = {}
    for it in items.values():
        if it["repo"]:
            r = it["repo"].split("/")[1].lower()
            short[r] = short.get(r, 0) + 1
    out = []
    for it in items.values():
        if it["repo"] and it["name"] == it["repo"].split("/")[1] and short[it["name"].lower()] > 1:
            it["name"] = it["repo"]   # skills처럼 이름이 겹치면 주인까지 보여 준다
        it["installs"] = list(dict.fromkeys(it["installs"]))[:6]
        it["sources"].sort(key=lambda s: s["date"], reverse=True)
        tags = it.pop("_tags")
        it["tags"] = [t for t, _ in sorted(tags.items(), key=lambda x: -x[1])][:5]
        it["auto_type"] = _type(it)
        it["latest"] = it["sources"][0]["date"] if it["sources"] else ""
        u = user.get(it["key"]) or {}
        it.update(star=bool(u.get("star")), status=u.get("status") or "", memo=u.get("memo") or "",
                  type=u.get("type") if u.get("type") in TYPES else it["auto_type"])
        out.append(it)
    out.sort(key=lambda x: (len(x["sources"]), x["latest"]), reverse=True)
    return out


# ---------- 사용자 표시(⭐·상태·메모) ----------

def load_user() -> dict:
    try:
        data = json.loads((config.NOTES_DIR / USER_FILE).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_user(key: str, star: bool | None = None, status: str | None = None, memo: str | None = None,
              type: str | None = None) -> dict:
    """type은 자동 분류를 고칠 때만 ("": 자동으로 되돌리기)."""
    if not re.fullmatch(r"(?:gh|plugin|mcp):[\w./@-]{1,200}", key or ""):
        raise P.UserError("잘못된 항목입니다")
    if status is not None and status not in STATUSES:
        raise P.UserError("알 수 없는 상태입니다")
    if type is not None and type and type not in TYPES:
        raise P.UserError("알 수 없는 종류입니다")
    if memo is not None and len(memo) > MEMO_MAX:
        raise P.UserError(f"메모는 {MEMO_MAX}자까지 쓸 수 있습니다")
    with _lock:
        data = load_user()
        cur = dict(data.get(key) or {})
        for k, v in (("star", star), ("status", status), ("memo", memo), ("type", type)):
            if v is not None:
                cur[k] = v
        cur = {k: v for k, v in cur.items() if v}   # 빈 값은 적지 않는다
        if cur:
            data[key] = cur
        else:
            data.pop(key, None)
        config.NOTES_DIR.mkdir(parents=True, exist_ok=True)
        P._write_atomic(config.NOTES_DIR / USER_FILE, json.dumps(data, ensure_ascii=False, indent=2))
    return {"star": bool(cur.get("star")), "status": cur.get("status") or "", "memo": cur.get("memo") or "",
            "type": cur.get("type") or ""}


# ---------- Obsidian 내보내기용 ----------

def markdown(names: dict[str, str], items: list[dict] | None = None) -> str | None:
    """도구 창고 문서 (Obsidian). names: 노트 ID → 내보낸 파일 이름. 항목이 없으면 None."""
    items = collect() if items is None else items
    if not items:
        return None
    stars = sum(1 for x in items if x["star"])
    out = ['---\ndeepdive_id: "toolbox"\n---', "# 🧰 도구 창고", "",
           f"노트 요약에 나온 스킬·플러그인·MCP·GitHub 저장소 {len(items)}개" + (f" (⭐ {stars}개)" if stars else "")
           + ". 앱의 🧰 도구 창고에서 ⭐·상태·메모를 붙이면 다음 내보내기에 반영됩니다.", ""]
    for typ in TYPES:
        group = sorted((x for x in items if x["type"] == typ), key=lambda x: (not x["star"], -len(x["sources"])))
        if not group:
            continue
        out += [f"## {typ} ({len(group)})", ""]
        for it in group:
            out.append(f"### {'⭐ ' if it['star'] else ''}{it['name']}")
            head = [f"[{it['repo']}]({it['url']})" if it["url"] else "", it["status"] and f"상태: {it['status']}",
                    f"나온 노트 {len(it['sources'])}개"]
            out.append("- " + " · ".join(x for x in head if x))
            if it["desc"]:
                out.append(f"- {it['desc']}")
            if it["memo"]:
                out.append("- 내 메모: " + it["memo"].strip().replace("\n", "\n  "))
            srcs = [f"[[{names[s['id']]}]]" for s in it["sources"] if s["id"] in names]
            if srcs:
                out.append("- 나온 노트: " + " · ".join(srcs))
            if it["installs"]:
                out += ["", "```bash", *it["installs"], "```"]
            out.append("")
    return "\n".join(out).rstrip() + "\n"
