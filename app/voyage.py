"""탐험선: 고른 분야에서 요즘 빠르게 뜨는 새 도구를 GitHub에서 찾아 도구 창고에 하나 넣는다.

후보는 GitHub 공개 검색(API 키 없음)으로 모은다. 만든 날과 별 수가 실제 값이라 '요즘 뜨는 것'을 숫자로 가릴 수 있다.
밖으로 나가는 것은 WORDS의 정해진 낱말뿐이다. 이미 창고에 있거나 전에 가져온 저장소는 빼고, 남은 것의 README를 Claude가
읽어 창고에 없는 일을 하는 것 하나를 고른다. 값을 내고 돌려받는 일은 village.py가 한다.
"""
import json
import re
import threading
import traceback
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from . import config, pipeline as P, toolbox as T, village
from .clis import kill_tree, run_claude

SEARCH = "https://api.github.com/search/repositories"
WORDS = {   # 분야마다 GitHub에 묻는 말 (이름·설명·주제에서 찾는다)
    "프론트엔드·디자인": "frontend OR ui OR design", "백엔드·개발": "backend OR database OR api", "AI 모델": "llm OR inference OR diffusion",
    "코딩 에이전트": "codex OR claude-code OR coding-agent", "작업 방식·스킬 모음": "skills OR workflow OR prompts",
    "기억·토큰 절약": "memory OR context OR tokens", "웹 자료·브라우저": "browser OR scraper OR crawler",
    "업무 자동화·앱 연결": "automation OR mcp OR office", "영상·음악": "video OR music OR audio", "게임·3D": "game OR 3d OR blender",
    "보안·원격": "security OR privacy OR ssh", "PC·생활 도구": "desktop OR productivity OR files",
}
FRESH = ((180, 1000), (45, 500))  # (며칠 안에 만들어졌나, 별이 몇 개 넘나): 자리 잡은 새 도구와 막 뜨는 도구
SETTLED, FORKS = 7, 0.02          # 별을 사서 부풀린 가짜 저장소는 만든 지 며칠 안 됐고 포크가 거의 없다
ACTIVE = 30                       # 최근 며칠 안에 고친 것만
CANDIDATES, README_CHARS = 12, 1800
_SKIP = re.compile(r"nsfw|hentai|porn|adult content|成人|awesome[- ]", re.I)   # 성인물과 링크 모음. 나머지는 Claude가 거른다

_lock = threading.Lock()
_job = {"step": "", "error": ""}
_stop = threading.Event()
_proc = None


class Empty(RuntimeError):
    """고장은 아니고, 가져올 만한 것이 없었다"""


def _get(url: str, limit: int) -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=20) as r:
        return r.read(limit)


def _search(words: str) -> list[dict]:
    """요즘 만들어져 빠르게 뜨는 저장소. 하루에 별이 많이 느는 순서."""
    now = datetime.now(timezone.utc)
    day = lambda n: (now - timedelta(days=n)).strftime("%Y-%m-%d")   # noqa: E731
    found: dict[str, dict] = {}
    try:
        for age, stars in FRESH:
            q = f"{words} in:name,description,topics created:{day(age)}..{day(SETTLED)} pushed:>{day(ACTIVE)} stars:>{stars} archived:false"
            page = json.loads(_get(f"{SEARCH}?{urllib.parse.urlencode({'q': q, 'sort': 'stars', 'per_page': 60})}", 4_000_000))
            for r in page["items"]:
                if r["forks_count"] < r["stargazers_count"] * FORKS:
                    continue
                made = datetime.fromisoformat(r["created_at"].replace("Z", "+00:00"))
                found[r["full_name"].lower()] = {
                    "repo": r["full_name"], "about": r["description"] or "", "topics": r.get("topics") or [], "stars": r["stargazers_count"],
                    "made": r["created_at"][:10], "per_day": round(r["stargazers_count"] / max((now - made).days, 1))}
    except urllib.error.HTTPError as e:
        raise RuntimeError("GitHub 검색이 잠시 막혔습니다. 1분쯤 뒤에 다시 보내 주세요" if e.code in (403, 429) else f"GitHub 검색 실패 ({e.code})") from None
    except (OSError, ValueError, KeyError, TypeError):
        raise RuntimeError("GitHub에 연결하지 못했습니다. 인터넷 연결을 확인해 주세요") from None
    return sorted(found.values(), key=lambda r: -r["per_day"])


def _plain(name: str) -> str:
    return re.sub(r"[^a-z0-9가-힣]", "", name.lower())


def _fresh_only(repos: list[dict], items: list[dict]) -> list[dict]:
    """창고에 있거나 전에 가져온 저장소, 이름이 같은 것, 성인물·링크 모음을 뺀다."""
    keys = {k for it in items for k in T._keys(it)} | set(T.load_user()) | {t.get("key") for t in village.trips()}
    names = {_plain(n) for it in items for n in (it["name"], it["repo"].split("/")[-1], it["key"].split(":", 1)[1].split("@")[0])} - {""}
    names -= {_plain(w) for w in T._COMMON}
    return [r for r in repos if f"gh:{r['repo'].lower()}" not in keys and _plain(r["repo"].split("/")[1]) not in names
            and r["about"] and not _SKIP.search(" ".join((r["repo"], r["about"], *r["topics"])))]


def _readme(repo: str) -> str:
    try:
        return _get(f"https://raw.githubusercontent.com/{repo}/HEAD/README.md", 300_000).decode("utf-8", "replace")
    except OSError:
        return ""


def _ask(zone: str, repos: list[dict], items: list[dict]) -> dict | None:
    """Claude가 하나를 고른다. 고를 것이 없으면 None."""
    def started(proc) -> None:
        global _proc
        _proc = proc
        if _stop.is_set():
            kill_tree(proc)

    def block(i: int, r: dict) -> str:
        text = re.sub(r"<[^>]+>|!\[[^\]]*\]\([^)]*\)|\[!\[.*?\]\(.*?\)\]\(.*?\)", " ", r["readme"])
        return (f"### 후보 {i}: {r['repo']}\n별 {r['stars']}개, 하루 평균 {r['per_day']}개, {r['made']} 시작\n{r['about']}\n\n"
                f"{re.sub(r'[ \t]*\n\s*', chr(10), text).strip()[:README_CHARS]}")

    have = "\n".join(f"- {it['name']} ({it['theme']}): {it['desc'][:70]}" for it in items)
    prompt = (config.PROMPTS_DIR / "voyage.md").read_text(encoding="utf-8").replace("{zone}", zone)
    answer = run_claude(f"{prompt}\n\n{P._inside('warehouse', have)}\n\n{P._inside('candidates', chr(10).join(block(i, r) for i, r in enumerate(repos, 1)))}\n",
                        cwd=config.NOTES_DIR, timeout=config.CLAUDE_TIMEOUT, on_start=started)
    try:
        got = json.loads(answer[answer.index("{"):answer.rindex("}") + 1])
        n = got["n"]
    except (ValueError, KeyError, TypeError):
        raise RuntimeError("AI 답을 읽지 못했습니다. 다시 보내 주세요") from None
    if type(n) is not int or not 1 <= n <= len(repos):
        return None
    return {**got, "repo": repos[n - 1]}


def _install(text, readme: str) -> str:
    """AI가 적은 설치 명령 중 README에 그대로 있고 창고가 아는 꼴인 것만. 없으면 빈 글 (화면이 '주소 설치해 줘'를 대신 보여 준다)."""
    lines = [line.strip().strip("`") for line in text.splitlines()] if isinstance(text, str) else []
    return "\n".join(line for line in lines if line and line in readme and T._CMD.fullmatch(line))


def _run(zone: str) -> None:
    trip = None
    try:
        reset = P._limit_reset_at("", {})   # 노트 분석과 같은 기준으로 한도를 남겨 둔다
        if reset:
            t = datetime.fromtimestamp(P._ts(reset))
            raise RuntimeError(f"Claude 사용량이 거의 다 찼습니다. {t.month}월 {t.day}일 {t:%H:%M}에 다시 채워지면 보내 주세요")
        _job["step"] = "GitHub에서 요즘 뜨는 도구를 찾는 중"
        items = T.collect()
        repos = _fresh_only(_search(WORDS[zone]), items)[:CANDIDATES]
        if not repos:
            raise Empty
        with ThreadPoolExecutor(6) as pool:
            for r, text in zip(repos, pool.map(lambda r: _readme(r["repo"]), repos)):
                r["readme"] = text
        if _stop.is_set():
            return
        _job["step"] = f"후보 {len(repos)}개를 창고와 비교해 하나 고르는 중"
        pick = _ask(zone, repos, items)
        if _stop.is_set():
            return
        if not pick:
            raise Empty
        r, today = pick["repo"], datetime.now().strftime("%Y-%m-%d")
        kind = pick.get("type") if pick.get("type") in T.TYPES else "오픈소스"
        why = f"{str(pick.get('why') or '').strip()} (탐험선이 찾음: 별 {r['stars']:,}개, 하루 평균 {r['per_day']:,}개, {r['made'][:7]} 시작)".strip()
        saved = T.save_found(str(pick.get("name") or r["repo"].split("/")[1])[:80], kind, zone, f"https://github.com/{r['repo']}",
                             str(pick.get("desc") or r["about"]), _install(pick.get("install"), r["readme"]), why)
        trip = {"key": saved["key"], "name": saved["name"], "zone": zone, "date": today, "stars": r["stars"], "per_day": r["per_day"],
                "made": r["made"], "why": T._clean(str(pick.get("why") or ""))}
    except Empty:
        _job["error"] = f"{zone} 쪽에는 창고에 없으면서 새로 뜨는 도구가 지금은 없습니다. 다른 분야로 보내 보세요"
    except Exception as e:   # noqa: BLE001 — 창고는 그대로 두고, 화면에 이유를 보여 준다
        if not _stop.is_set():
            if not isinstance(e, RuntimeError):
                traceback.print_exc()
            _job["error"] = P._brief_error(e)
    finally:
        try:
            village.dock(trip)
        except Exception as e:   # noqa: BLE001 — 저장을 못 했으면 앱을 다시 켤 때 값을 돌려준다
            _job["error"] = P._brief_error(e)
        _job["step"] = ""


def start(zone: str) -> dict:
    """값을 내고 배를 띄운다. 마을(game)을 돌려준다."""
    with _lock:
        if _job["step"]:
            raise P.UserError("탐험선이 이미 나가 있습니다")
        game = village.sail(zone)
        _stop.clear()
        _job.update(step="떠나는 중", error="")
        threading.Thread(target=_run, args=(zone,), daemon=True).start()
    return {"game": game}


def stop() -> None:
    _stop.set()
    if _job["step"] and _proc is not None:
        kill_tree(_proc)


def state() -> dict:
    return dict(_job)


def recover() -> None:
    """앱이 꺼질 때 나가 있던 배: 값을 돌려준다 (앱을 켤 때 한 번 부른다)."""
    try:
        village.dock()
    except (P.UserError, OSError):
        pass   # 마을 저장을 못 읽는 것은 마을 화면이 알린다
