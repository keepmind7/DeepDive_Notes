"""이 PC의 Claude Code·Codex에 설치한 스킬·플러그인·MCP 이름과 사용 횟수를 읽는다 (픽셀 마을과 도구 창고에서 쓴다).

읽기만 하고, 설정 파일에서 이름과 횟수 말고는 꺼내지 않는다 (주소·토큰·프로젝트 경로는 화면으로 보내지 않는다).
사용 횟수는 Claude Code가 ~/.claude.json에 세어 둔 스킬·플러그인 기록이다. MCP와 Codex는 기록이 없어 '모름'(None)이다.
계정에 딸려 오는 기본 스킬(pdf, docx 등)은 직접 고른 도구가 아니므로 뺀다.
"""
import json
import os
import tomllib
from datetime import datetime
from pathlib import Path

from . import pipeline as P, toolbox as T

SELF = {"deepdive", "find-my-skills"}   # 이 앱 자신 (마을 회관)


def _json(path: Path) -> dict:
    try:
        d = json.loads(path.read_text("utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _dict(v) -> dict:
    return v if isinstance(v, dict) else {}


def _skills(folder: Path) -> list[str]:
    try:
        return [p.name for p in folder.iterdir() if not p.name.startswith(".") and (p / "SKILL.md").is_file()]
    except OSError:
        return []


def _claude() -> tuple[bool, list[tuple[str, str]], dict]:
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    home = Path(env) if env else Path.home() / ".claude"
    state = _json((home if env else Path.home()) / ".claude.json")
    found = [(n, "스킬") for n in _skills(home / "skills")]
    found += [(k.split("@")[0], "플러그인") for k in _dict(_json(home / "plugins" / "installed_plugins.json").get("plugins"))]
    found += [(p.parents[1].name, "플러그인") for p in (home / "plugins" / "synced").glob("*/*/.claude-plugin/plugin.json")]
    servers = [state, *_dict(state.get("projects")).values()]
    found += [(n, "MCP") for s in servers for n in _dict(_dict(s).get("mcpServers"))]
    uses: dict[str, tuple[int, int]] = {}
    # 스킬은 '플러그인:스킬', 플러그인은 '이름@마켓'으로 적혀 있다. 같은 이름의 기록이 여럿이면(설치 경로가 바뀐 스킬) 더하고,
    # 스킬과 플러그인 이름이 같으면 큰 쪽만 쓴다 (같은 사용이 양쪽에 적힐 수 있다)
    for group, name_of in (("skillUsage", lambda k: k.split(":")[-1]), ("pluginUsage", lambda k: k.split("@")[0])):
        here: dict[str, tuple[int, int]] = {}
        for k, v in _dict(state.get(group)).items():
            n, at, name = _dict(v).get("usageCount"), _dict(v).get("lastUsedAt"), name_of(k).lower()
            if isinstance(n, int) and n > 0 and isinstance(at, (int, float)):
                total, last = here.get(name, (0, 0))
                here[name] = (total + n, max(last, int(at)))
        for name, (n, at) in here.items():
            total, last = uses.get(name, (0, 0))
            uses[name] = (max(total, n), max(last, at))
    return home.is_dir(), found, uses


def _codex() -> tuple[bool, list[tuple[str, str]]]:
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    try:
        conf = tomllib.loads((home / "config.toml").read_text("utf-8"))
    except (OSError, ValueError):
        conf = {}
    found = [(n, "스킬") for n in _skills(home / "skills") + _skills(Path.home() / ".agents" / "skills")]
    found += [(k.split("@")[0], "플러그인") for k, v in _dict(conf.get("plugins")).items() if _dict(v).get("enabled") is not False]
    found += [(n, "MCP") for n in _dict(conf.get("mcp_servers"))]
    return home.is_dir(), found


def scan() -> dict:
    """{"apps": {"claude": 폴더가 있나, "codex": …}, "tools": [{name, type, where, uses, last_used}]}"""
    has_claude, claude, uses = _claude()
    has_codex, codex = _codex()
    tools: dict[str, dict] = {}
    for where, found in (("claude", claude), ("codex", codex)):
        for name, kind in found:
            t = tools.setdefault(name.lower(), {"name": name, "type": kind, "where": [], "uses": None, "last_used": ""})
            if where not in t["where"]:
                t["where"].append(where)
    for key, t in tools.items():
        if "claude" in t["where"] and t["type"] != "MCP":
            n, at = uses.get(key, (0, 0))
            t["uses"], t["last_used"] = n, datetime.fromtimestamp(at / 1000).strftime("%Y-%m-%d") if at else ""
    return {"apps": {"claude": has_claude, "codex": has_codex}, "tools": list(tools.values())}


def _names(it: dict) -> tuple[set[str], set[str]]:
    """창고 항목이 불릴 만한 이름: (항목·저장소 이름, 설치 명령에 나온 이름)"""
    repo = (it.get("repo") or "").split("/")[-1].lower()
    own = {it["name"].lower(), it["key"].split(":", 1)[1].split("@")[0].lower(), repo, repo.removesuffix("-mcp")} - {""}
    cmds = " \n".join(it["installs"])
    named = {m[1] for m in T._PLUGIN.finditer(cmds)} | {m[2] for m in T._MARKET_FIRST.finditer(cmds)} \
        | {m[1] for m in T._MCP_NAME.finditer(cmds)}
    return own, {n.lower() for n in named}


def _attach(items: list[dict], tools: list[dict]) -> list[dict]:
    """창고 항목마다 installed(설치한 곳)·uses·last_used를 붙이고, 창고에 없는 설치 도구를 돌려준다."""
    names = [(it, *_names(it)) for it in items]
    for it in items:
        it.update(installed=[], uses=None, last_used="")
    extra = []
    for t in tools:
        key = t["name"].lower()
        if key in SELF:
            continue
        hit = next((it for it, own, _ in names if key in own), None) or next((it for it, _, cmd in names if key in cmd), None)
        if not hit:
            extra.append(t)
            continue
        hit.setdefault("installed_as", key)
        hit["installed"] = sorted({*hit["installed"], *t["where"]})
        if t["uses"] is not None:
            hit["uses"] = (hit["uses"] or 0) + t["uses"]
            hit["last_used"] = max(hit["last_used"], t["last_used"])
    return extra


def mark(items: list[dict]) -> list[dict]:
    """도구 창고 목록에 이 PC에 설치한 것인지 표시한다."""
    _attach(items, scan()["tools"])
    return items


def village() -> dict:
    """창고 항목(_attach), 창고에 없는 설치 도구 extra, 도구가 없는 노트 knowledge."""
    items, found, marks = T.collect(), scan(), T.load_user()   # 창고에 없는 도구에도 '써 봄'을 표시할 수 있다 (extra:이름)
    extra = [{**t, "status": _dict(marks.get(f"extra:{t['name'].lower()}")).get("status") or ""} for t in _attach(items, found["tools"])]
    # 도구가 나오지 않은 노트 = 지식 노트 ('기타' 구역의 책)
    used = {s["id"] for it in items for s in it["sources"]}
    knowledge = [{"id": m["id"], "title": m.get("title") or m["id"], "date": (m.get("created_at") or "")[:10], "kind": m.get("kind")}
                 for m in P.list_notes() if m.get("status") == "done" and m.get("kind") != "bundle" and m["id"] not in used]
    return {"tools": items, "extra": extra, "knowledge": knowledge, "apps": found["apps"], "themes": T.THEMES, "theme_icons": T.THEME_ICONS}
