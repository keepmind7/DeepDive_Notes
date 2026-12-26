"""사용법 모음: 노트 요약에서 Claude·GPT·Gemini의 명령과 요령만 카드로 뽑아 AI별로 나누어 본다.

카드는 노트마다 notes/<id>/guide.json에 둔다 (노트를 옮기거나 지우면 함께 움직인다). 뽑는 일은 Claude가 여러 노트의
요약을 한 번에 읽고 한다. 처음에는 화면의 단추로 시작하고, 한 번 모은 뒤로는 새로 끝난 노트만 저절로 더한다.
"""
import json
import re
import threading
import traceback
from datetime import datetime

from . import config, pipeline as P
from .clis import kill_tree, run_claude

FILE = "guide.json"
VERSION = 2   # 카드에 적는 칸이 바뀌면 올린다. 옛 카드는 그대로 보이고, 화면에서 다시 모을 수 있다
COMMAND, TIP = "명령", "요령"
APPS = ("Claude Code", "Claude 앱", "Codex", "ChatGPT", "Gemini", "Antigravity", "공통")   # Claude·GPT·Gemini로 묶는 일은 guide.js가 한다
WHERE = ("대화창", "터미널", "화면", "단축키", "설정 파일")   # 명령을 치거나 누르는 곳
TOPICS = {COMMAND: ("시작·로그인", "대화·기억", "일 맡기기", "권한·안전", "모델·사용량", "스킬·플러그인·MCP", "단축키·메뉴", "설정값", "그 밖에"),
          TIP: ("부탁하는 말", "CLAUDE.md·설정", "한도·토큰 아끼기", "스킬·플러그인·MCP", "여러 AI 함께 쓰기", "확인·검토 시키기",
                "자동화·반복 작업", "결과물 만들기", "그 밖에")}
BATCH_CHARS = 60_000   # 한 번에 보낼 요약 글자 수 (노트 15개 안팎)

_lock = threading.Lock()
_job = {"running": False, "done": 0, "total": 0, "error": None}
_stop = threading.Event()
_proc = None


def _saved(nid: str) -> dict | None:
    try:
        data = json.loads(P._read_cached(config.NOTES_DIR / nid / FILE) or "null")
    except ValueError:
        return None   # 깨졌으면 없는 것으로 보고 다음에 다시 모은다
    return data if isinstance(data, dict) and isinstance(data.get("cards"), list) else None


def _notes() -> list[tuple[dict, str, dict | None]]:
    """(노트 정보, 요약, 모아 둔 카드). 묶음·리포트는 다른 노트를 다시 정리한 글이라 뺀다."""
    held = {d.name for d in P.unfinished_swaps()}
    out = []
    for m in P.list_notes():
        if m.get("kind") != "bundle" and m.get("status") == "done" and m["id"] not in held:
            text = P._read_cached(config.NOTES_DIR / m["id"] / "summary.md")
            if text.strip():
                out.append((m, text, _saved(m["id"])))
    return out


def _pending(notes, since: str | None = None) -> list[tuple[dict, str]]:
    """아직 읽지 않았거나, 읽은 뒤 다시 요약했거나, 옛 방식으로 읽은 노트. 최근에 요약한 것부터. since가 있으면 그 뒤에 요약한 것만."""
    at = lambda m: m.get("summarized_at") or ""   # noqa: E731
    todo = [(m, text) for m, text, saved in notes if not saved or saved.get("from") != m.get("summarized_at") or saved.get("v") != VERSION]
    return sorted((x for x in todo if since is None or at(x[0]) > since), key=lambda x: at(x[0]), reverse=True)


def _card(c) -> dict | None:
    """AI가 쓴 카드에서 쓸 칸만 골라 다듬는다. 이름이나 설명이 없으면 버린다."""
    if not isinstance(c, dict) or c.get("kind") not in TOPICS:
        return None
    text = lambda k, n: c[k].strip()[:n] if isinstance(c.get(k), str) else ""   # noqa: E731
    card = {"kind": c["kind"], "app": text("app", 20), "name": text("name", 120).replace("`", ""), "what": text("what", 400),
            "where": text("where", 10), "say": re.sub(r"^(`+)([^`]+)\1$", r"\2", text("say", 1200)).strip(), "need": text("need", 80), "topic": text("topic", 30), "at": text("at", 8)}
    if card["app"] not in APPS:
        card["app"] = "공통"
    if card["kind"] == TIP:
        card["where"] = ""
    elif re.match(r"(claude|codex|agy|gemini)( |$)|-", card["name"]):   # 이름만 봐도 아는 것은 AI가 적은 것보다 먼저 믿는다
        card["where"] = "터미널"
    elif card["name"][:1] in ("/", "!"):
        card["where"] = "대화창"
    elif card["where"] not in WHERE:
        card["where"] = ""
    if card["topic"] not in TOPICS[card["kind"]]:
        card["topic"] = "그 밖에"
    if not re.fullmatch(r"(\d{1,2}:)?\d{1,2}:\d{2}", card["at"]):
        card["at"] = ""
    if card["say"] == card["name"]:
        card["say"] = ""
    return card if card["name"] and card["what"] else None


def _read_batch(batch: list[tuple[dict, str]]) -> None:
    def started(proc) -> None:
        global _proc
        _proc = proc
        if _stop.is_set():
            kill_tree(proc)

    source = "\n\n".join(f"### 노트 {i}: {m.get('title') or ''}\n\n{text[:BATCH_CHARS]}" for i, (m, text) in enumerate(batch, 1))
    answer = run_claude(f"{P._prompt('guide.md')}\n\n{P._inside('notes', source)}\n", cwd=config.NOTES_DIR,
                        timeout=config.CLAUDE_TIMEOUT, on_start=started)
    try:
        found = json.loads(answer[answer.index("["):answer.rindex("]") + 1])
    except ValueError:
        raise RuntimeError("AI 답을 카드로 읽지 못했습니다. 다시 눌러 주세요") from None
    cards: dict[int, list[dict]] = {}
    for c in found:
        card = _card(c)
        if card and type(c.get("n")) is int:
            cards.setdefault(c["n"], []).append(card)
    for i, (m, _) in enumerate(batch, 1):
        d = config.NOTES_DIR / m["id"]
        if d.exists():   # 읽는 사이에 지운 노트
            P._write_atomic(d / FILE, json.dumps({"from": m.get("summarized_at"), "v": VERSION, "cards": cards.get(i, [])}, ensure_ascii=False))


def _run(since: str | None = None) -> None:
    try:
        while not _stop.is_set():
            todo = _pending(_notes(), since)
            _job["total"] = _job["done"] + len(todo)
            if not todo:
                break
            batch, size = [], 0
            for m, text in todo:
                if batch and size + len(text) > BATCH_CHARS:
                    break
                batch.append((m, text))
                size += len(text)
            reset = P._limit_reset_at("", {})   # 노트 분석과 같은 기준으로 한도를 남겨 둔다 (Claude만 본다)
            if reset:
                t = datetime.fromtimestamp(P._ts(reset))
                raise RuntimeError(f"Claude 사용량이 거의 다 찼습니다. {t.month}월 {t.day}일 {t:%H:%M}에 다시 채워지면 이어서 모아 주세요")
            if _stop.is_set():   # 한도를 확인하는 사이에 그만두었다
                break
            _read_batch(batch)
            _job["done"] += len(batch)
    except Exception as e:   # noqa: BLE001 — 모아 둔 카드는 그대로 두고, 화면에 이유를 보여 준다
        if not _stop.is_set():   # 그만하기·서버 종료로 끊은 것은 실패가 아니다
            if not isinstance(e, RuntimeError):
                traceback.print_exc()
            _job["error"] = P._brief_error(e)
    finally:
        _job["running"] = False


def start(since: str | None = None) -> dict:
    with _lock:
        if not _job["running"]:
            _stop.clear()
            _job.update(running=True, done=0, total=len(_pending(_notes(), since)), error=None)
            threading.Thread(target=_run, args=(since,), daemon=True).start()
    return dict(_job)


def stop() -> None:
    _stop.set()
    if _job["running"] and _proc is not None:
        kill_tree(_proc)


def on_idle() -> None:
    """노트 처리가 모두 끝났을 때: 사용법을 모아 본 적이 있으면 그 뒤에 요약한 노트만 더한다.
    그만하기로 남겨 둔 노트까지 읽으면 구독 사용량을 말없이 쓰게 되므로, 남은 것은 '이어서 모으기'로만 읽는다."""
    notes = _notes()
    read = [saved.get("from") or "" for _, _, saved in notes if saved]
    if read and _pending(notes, max(read)):
        start(max(read))


def guide() -> dict:
    """모은 카드. 같은 명령은 하나로 합치고 나온 노트를 함께 적는다 (많이 나온 것부터). 요령은 최근 노트부터."""
    notes = _notes()
    todo = _pending(notes)
    commands: dict[tuple, dict] = {}
    tips = []
    for m, _, saved in notes:
        for c in filter(None, map(_card, (saved or {}).get("cards", []))):
            c = {**c, "notes": [{"id": m["id"], "title": P._title_of(m), "at": c.get("at")}]}
            if c["kind"] == TIP:
                tips.append(c)
                continue
            same = commands.setdefault((c["app"], re.sub(r'"[^"]*"|<[^>]*>|\s+', "", c["name"]).lower() or c["name"]), c)   # codex exec와 codex exec "지시"는 같은 명령
            if same is not c:
                same["say"] = same["say"] or c["say"]
                same["notes"] += [n for n in c["notes"] if n["id"] not in {x["id"] for x in same["notes"]}]
    return {"cards": sorted(commands.values(), key=lambda c: -len(c["notes"])) + tips, "topics": TOPICS,
            "notes": len(notes), "pending": len(todo), "old": sum(bool(saved) and saved.get("v") != VERSION for _, _, saved in notes), "calls": sum(len(text) for _, text in todo) // BATCH_CHARS + 1, "job": dict(_job)}
