"""노트 동기화: notes 폴더를 내 비공개 GitHub 저장소와 맞춘다. 다른 PC에서 더한 노트는 받고, 여기서 더한 노트는 올린다. AI를 쓰지 않는다.

- notes 폴더가 그 저장소에 연결되어 있어야 한다 (README '노트 보관'). 공개 저장소면 올리지 않는다.
- 먼저 이 PC의 것을 커밋하고 합치므로, 어느 쪽 내용이든 저장소 기록에 남는다.
- 양쪽에서 고쳤으면 임시 폴더에서 다 합친 뒤 한 번에 옮긴다 (합치는 도중의 파일을 앱이 읽지 않게).
  메모·채팅은 둘 다 남기고, 요약·원문은 나중에 요약한 쪽을, 노트 정보와 도구 표시는 칸마다 고친 쪽을 쓴다.
- 다른 PC에서 지운 노트는 휴지통으로 옮긴다. 한쪽에서 지우고 한쪽에서 고쳤으면 고친 노트를 살린다.
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

from . import config, pipeline as P, toolbox, village
from .clis import NO_WINDOW

_READY = ("done", "error", "cancelled")   # 대기·처리 중인 노트는 끝난 뒤에 올린다
_ATTRS = "* -merge\n*.jsonl merge=union\nmemo.md merge=union\n"   # 채팅과 메모만 git이 이어 붙이고, 나머지는 아래에서 고른다
_KEEP_BOTH = ("memo.md", "chat.jsonl", "meta.json")
_GITHUB = re.compile(r"github\.com[/:]([\w.-]+)/([\w.-]+?)(?:\.git)?/?$")
_WHO = ("-c", "user.name=DeepDive Notes", "-c", "user.email=notes@localhost")
_GONE = object()
_one = threading.Lock()


class _GitError(Exception):
    pass


def _git(*args: str, cwd: Path | None = None, ok: tuple = (0,)) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(LC_ALL="C", GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never", GIT_SSH_COMMAND="ssh -o BatchMode=yes")   # 로그인 창을 띄우고 멈춰 있지 않게
    try:
        r = subprocess.run(["git", *args], cwd=cwd or config.NOTES_DIR, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=600, creationflags=NO_WINDOW)
    except FileNotFoundError:
        raise P.UserError("git이 없어 동기화할 수 없습니다. https://git-scm.com/downloads 에서 설치한 뒤 앱을 다시 켜 주세요") from None
    except subprocess.TimeoutExpired:
        raise P.UserError("GitHub의 응답이 너무 늦어 멈췄습니다. 노트는 그대로입니다. 잠시 뒤 다시 눌러 주세요") from None
    if r.returncode not in ok:
        raise _GitError(r.stderr.decode("utf-8", "replace").strip() or r.stdout.decode("utf-8", "replace").strip())
    return r


def _out(*args: str, cwd: Path | None = None) -> str:
    return _git(*args, cwd=cwd).stdout.decode("utf-8", "replace").strip()


def _paths(*args: str, cwd: Path | None = None) -> list[str]:
    return [p for p in _git(*args, cwd=cwd).stdout.decode("utf-8", "replace").split("\0") if p]


def _rev(name: str) -> str | None:
    return _git("rev-parse", "-q", "--verify", f"{name}^{{commit}}", ok=(0, 1, 128)).stdout.decode().strip() or None


def _explain(text: str) -> str:
    if re.search(r"Authentication failed|could not read (?:Username|Password)|terminal prompts disabled|Permission denied|Repository not found|interactivity", text, re.I):
        return ("GitHub에 로그인되어 있지 않아 동기화하지 못했습니다. 터미널에서 notes 폴더로 가 git pull을 한 번 실행해 로그인하거나, "
                "GitHub CLI를 설치하고 gh auth login을 실행한 뒤 다시 눌러 주세요")
    if re.search(r"Could not resolve host|unable to access|Failed to connect|Connection (?:timed out|refused|reset)", text, re.I):
        return "GitHub에 연결하지 못했습니다. 인터넷 연결을 확인하고 다시 눌러 주세요. 노트는 그대로입니다"
    if re.search(r"would be overwritten|rejected|fetch first|non-fast-forward", text, re.I):
        return "동기화하는 사이에 노트가 바뀌었습니다. 다시 한 번 눌러 주세요"
    return f"노트를 동기화하지 못했습니다. 노트는 그대로입니다 (git: {text.splitlines()[-1][:200] if text else '까닭을 알 수 없음'})"


def _url() -> str | None:
    if not (config.NOTES_DIR / ".git").exists():   # 앱 폴더의 저장소를 노트 저장소로 잘못 보지 않게
        return None
    return _git("remote", "get-url", "origin", ok=(0, 2, 128)).stdout.decode("utf-8", "replace").strip() or None


def status() -> dict:
    """연결되어 있는지와 마지막으로 동기화한 때 (화면 표시용). 저장소 주소에는 로그인 정보가 들어 있을 수 있어 이름만 준다."""
    try:
        url = _url()
    except (P.UserError, _GitError):
        url = None
    if not url:
        return {"linked": False}
    m, last = _GITHUB.search(url), config.NOTES_DIR / ".git" / "FETCH_HEAD"
    return {"linked": True, "repo": f"{m[1]}/{m[2]}" if m else "", "at": datetime.fromtimestamp(last.stat().st_mtime).isoformat(timespec="seconds") if last.exists() else None}


def _must_be_private(url: str) -> None:
    """노트에는 원문이 거의 그대로 있다: 로그인하지 않고도 보이는 저장소에는 올리지 않는다."""
    m = _GITHUB.search(url)
    if not m:
        return
    try:
        req = urllib.request.Request(f"https://github.com/{m[1]}/{m[2]}", method="HEAD", headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15):
            raise P.UserError(f"{m[1]}/{m[2]}은(는) 누구나 볼 수 있는 공개 저장소라 올리지 않았습니다. GitHub에서 비공개(Private)로 바꾼 뒤 다시 눌러 주세요")
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise P.UserError("저장소가 비공개인지 확인하지 못해 올리지 않았습니다. 잠시 뒤 다시 눌러 주세요") from None
    except OSError:
        raise P.UserError(_explain("Could not resolve host")) from None


def _notes(a: str, b: str, *extra: str) -> set[str]:
    """두 판 사이에 달라진 노트 id"""
    return {p.split("/")[0] for p in _paths("diff", "--no-renames", "--name-only", "-z", *extra, a, b, "--") if P.NOTE_ID_RE.match(p.split("/")[0])}


def _merge3(base, mine, other, key: str = ""):
    """칸마다 고친 쪽을 쓴다. 둘 다 고쳤으면 메모와 찾은 기록은 둘 다, 나머지는 mine."""
    if mine == other or other == base:
        return mine
    if mine == base or mine is _GONE:
        return other
    if other is _GONE:
        return mine
    if isinstance(mine, dict) and isinstance(other, dict):
        base = base if isinstance(base, dict) else {}
        both = {k: _merge3(base.get(k, _GONE), mine.get(k, _GONE), other.get(k, _GONE), k) for k in [*mine, *(k for k in other if k not in mine)]}
        return {k: v for k, v in both.items() if v is not _GONE}
    if key == "memo" and isinstance(mine, str) and isinstance(other, str):
        return mine if other in mine else other if mine in other else f"{mine}\n{other}"
    if key == "found" and isinstance(mine, list) and isinstance(other, list):
        return mine + [x for x in other if x not in mine]
    return mine


def _merge_village(mine: dict, other: dict) -> dict:
    """마을은 한쪽 것을 통째로 쓴다 (섞으면 산 것과 코인이 어긋난다): 더 많이 지은 쪽. 실제 기록에서 센 수는 큰 쪽."""
    done = lambda v: (sum((v.get("levels") or {}).values()) + len(v.get("decos") or []) + len(v.get("done") or []), v.get("got", 0))
    win, lose = (mine, other) if done(mine) >= done(other) else (other, mine)
    a, b = win.get("peak") or {}, lose.get("peak") or {}
    return {**win, "peak": {k: max(a.get(k, 0), b.get(k, 0)) for k in {**a, **b}}}


def _json(rev: str, path: str) -> dict | None:
    try:
        d = json.loads(_git("show", f"{rev}:{path}").stdout.decode("utf-8"))
        return d if isinstance(d, dict) else None
    except (_GitError, ValueError):
        return None


def _merge(base: str, mine: str, other: str) -> tuple[str, list[str]]:
    """양쪽에서 고친 것을 임시 폴더에서 합친다. (합친 판, 요약·원문을 한쪽 것으로 고른 노트 id)"""
    tmp = Path(tempfile.mkdtemp(prefix="deepdive-"))
    tree, picked = tmp / "w", []
    (tmp / "attributes").write_text(_ATTRS, encoding="utf-8")
    try:
        _git("worktree", "add", "-q", "--detach", str(tree), mine)
        r = _git(*_WHO, "-c", f"core.attributesFile={(tmp / 'attributes').as_posix()}", "merge", "-q", "--no-commit", "--no-ff", "-X", "no-renames", other, cwd=tree, ok=(0, 1))
        clash: dict[str, set[int]] = {}
        for line in _paths("ls-files", "-u", "-z", cwd=tree):
            info, path = line.split("\t", 1)
            clash.setdefault(path, set()).add(int(info.split()[2]))
        if r.returncode and not clash:
            raise _GitError(r.stderr.decode("utf-8", "replace").strip())
        notes: dict[str, list[str]] = {}
        for path, stages in clash.items():
            nid, _, name = path.partition("/")
            if name and P.NOTE_ID_RE.match(nid):
                notes.setdefault(nid, []).append(name)
                continue
            if {2, 3} <= stages and path in (toolbox.USER_FILE, village.FILE):
                a, b = _json(mine, path), _json(other, path)
                if a and b:
                    got = _merge_village(a, b) if path == village.FILE else _merge3(_json(base, path) or {}, a, b)
                    (tree / path).write_text(json.dumps(got, ensure_ascii=False, indent=2), encoding="utf-8")
                    continue
                _git("checkout", "-q", mine if a else other, "--", path, cwd=tree)
            else:
                _git("checkout", "-q", mine if 2 in stages else other, "--", path, cwd=tree)
        for nid, names in notes.items():
            a, b = _json(mine, f"{nid}/meta.json"), _json(other, f"{nid}/meta.json")
            if not a or not b:   # 한쪽에서 지웠거나 정보가 깨졌다: 온전한 쪽을 통째로 살린다
                _git("checkout", "-q", mine if a or not b else other, "--", nid, cwd=tree)
                continue
            body = [n for n in names if n not in _KEEP_BOTH]
            edited = lambda m: str(m.get("updated_at") or "")
            made = lambda m: (str(m.get("summarized_at") or ""), edited(m))   # updated_at은 제목만 고쳐도 바뀌어 어느 요약이 새것인지 모른다
            when = made if body else edited
            new, old, side = (b, a, other) if when(b) > when(a) else (a, b, mine)
            if body:   # 요약과 원문은 짝이 맞아야 하므로 같은 쪽에서 가져온다
                picked.append(nid)
                body = [p for p in _paths("ls-tree", "-r", "--name-only", "-z", side, "--", f"{nid}/", cwd=tree) if p.split("/", 1)[1] not in _KEEP_BOTH]
                _git("checkout", "-q", side, "--", *body, cwd=tree)
                for n in names:   # 그쪽에는 없는 파일이면 짝이 맞지 않는 것이라 뺀다
                    if n not in _KEEP_BOTH and f"{nid}/{n}" not in body:
                        (tree / nid / n).unlink(missing_ok=True)
            was = _json(base, f"{nid}/meta.json") or {}
            meta = _merge3(was, new, old)
            for k in ("title", "tags"):   # 손으로 고친 제목·태그는 다시 요약하며 붙은 것보다 먼저다
                hand = [m for m in (a, b) if m.get(f"{k}_locked") and k in m]
                if hand and a.get(k) != was.get(k) != b.get(k):
                    meta[k] = max(hand, key=edited)[k]
            (tree / nid / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        _git("add", "-A", cwd=tree)
        files = _paths("ls-files", "-z", cwd=tree)   # 한쪽에서 지운 노트에 다른 쪽의 새 파일(메모 등)만 남았으면 노트를 통째로 살린다
        whole = {p.split("/")[0] for p in files if p.endswith("/meta.json")}
        for nid in {p.split("/")[0] for p in files if P.NOTE_ID_RE.match(p.split("/")[0])} - whole:
            for rev in (mine, other):
                if _json(rev, f"{nid}/meta.json"):
                    _git("checkout", "-q", rev, "--", nid, cwd=tree)
        _git(*_WHO, "commit", "-q", "--allow-empty", "-m", "두 컴퓨터의 노트 합침", cwd=tree)
        return _out("rev-parse", "HEAD", cwd=tree), picked
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        _git("worktree", "prune", ok=(0, 1, 128))


def _take(mine: str, final: str) -> set[str]:
    """합친 판을 노트 폴더에 옮긴다. 다른 PC에서 지운 노트는 휴지통으로 (돌려준 값: 그 노트 id)."""
    gone = _notes(mine, final, "--diff-filter=D")
    gone = {nid for nid in gone if _git("cat-file", "-e", f"{final}:{nid}/meta.json", ok=(0, 1, 128)).returncode}
    for nid in gone:
        if (config.NOTES_DIR / nid / "meta.json").exists():
            P.delete_note(nid)
    # 앱이 같은 파일을 읽고-고치고-쓰는 사이에 바꾸지 않는다 (마을 → 창고 → 노트: 앱이 잠그는 차례와 같다)
    with village._lock, toolbox._lock, P.swap_lock, P._lock:
        _git("merge", "-q", "--ff-only", final)
    P.invalidate_graph()
    return gone


def _run() -> dict:
    url = _url()
    if not url:
        raise P.UserError("노트 폴더가 아직 GitHub 저장소에 연결되어 있지 않습니다. README의 '노트 보관'대로 한 번 연결해 주세요")
    if (village._read()[0] or {}).get("ship"):   # 다른 PC에는 없는 배가 떠 있게 된다
        raise P.UserError("탐험선이 나가 있습니다. 돌아온 뒤에 다시 눌러 주세요")
    _must_be_private(url)
    branch = _out("symbolic-ref", "--short", "HEAD")
    if not (config.NOTES_DIR / ".gitignore").exists():   # 없으면 휴지통과 받은 영상까지 올라간다
        shutil.copyfile(config.ROOT / "docs" / "notes-repo" / ".gitignore", config.NOTES_DIR / ".gitignore")
    busy = [m["id"] for m in P.list_notes() if m["status"] not in _READY or P.swap_state(m["id"])]
    _git("add", "-A", "--", ".", *(f":(exclude){nid}" for nid in busy))
    if _git("diff", "--cached", "--quiet", ok=(0, 1)).returncode:
        _git(*_WHO, "commit", "-q", "-m", "노트 동기화")
    _git("fetch", "-q", "origin")
    mine, other = _rev("HEAD"), _rev(f"refs/remotes/origin/{branch}")
    if not mine and not other:
        raise P.UserError("아직 올릴 노트가 없습니다")
    final, picked, gone, got = mine, [], set(), set()
    if other and other != mine:
        base = _git("merge-base", mine, other, ok=(0, 1)).stdout.decode().strip()
        if not base:
            raise P.UserError("이 노트 폴더와 GitHub 저장소는 서로 다른 곳에서 시작한 기록이라 합칠 수 없습니다. README의 '다른 컴퓨터에서 이어 쓰기'대로 받아 주세요")
        if base == mine:
            final = other
        elif base != other:
            final, picked = _merge(base, mine, other)
        if final != mine:
            got = _notes(mine, final)
            if got & set(busy):
                raise P.UserError("여기서 처리 중인 노트를 다른 PC에서도 고쳤습니다. 처리가 끝난 뒤 다시 눌러 주세요")
            gone = _take(mine, final)
    sent = _notes(other, final) if other else {p.split("/")[0] for p in _paths("ls-files", "-z") if P.NOTE_ID_RE.match(p.split("/")[0])}
    if final != other:
        _git("push", "-q", "-u", "origin", f"HEAD:{branch}")
    titles = {m["id"]: m["title"] for m in P.list_notes()}
    return {"got": len(got - gone), "gone": len(gone), "sent": len(sent), "picked": [titles.get(n, n) for n in picked], "busy": len(busy), "same": final == mine == other}


def run() -> dict:
    """got: 받은 노트 · gone: 다른 PC에서 지워 휴지통으로 옮긴 노트 · sent: 올린 노트 · picked: 양쪽에서 고쳐 최근 것을 쓴 노트 · busy: 처리 중이라 뺀 노트."""
    if not _one.acquire(blocking=False):
        raise P.UserError("이미 동기화하고 있습니다")
    try:
        return _run()
    except _GitError as e:
        raise P.UserError(_explain(str(e))) from None
    finally:
        _one.release()
