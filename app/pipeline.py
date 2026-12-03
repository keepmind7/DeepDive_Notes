"""노트 저장소 + 순차 작업 큐(수집 → 추출 → 정리) + 채팅·검색·묶음 노트."""
import base64
import binascii
import ipaddress
import json
import math
import os
import queue
import re
import shutil
import socket
import threading
import time
import traceback
import urllib.request
import uuid
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, urlencode, urljoin, urlparse

from . import config
from .clis import _run, kill_tree, run_agy, run_claude, stream_claude

NOTE_ID_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{4}$")

# 요약 관점. scope: note = 일반 노트용, bundle = 묶음 노트용 (묶음 노트는 모든 관점 사용 가능)
PRESETS = {
    "default": {"label": "기본 요약", "file": "summarize.md", "scope": "note"},
    "planning": {"label": "기획 리뷰", "file": "summarize_planning.md", "scope": "note"},
    "dev": {"label": "개발·구현", "file": "summarize_dev.md", "scope": "note"},
    "share": {"label": "팀 공유 브리핑", "file": "summarize_share.md", "scope": "note"},
    "compare": {"label": "비교·정리", "file": "summarize_compare.md", "scope": "bundle",
                "min_notes": 2, "use_summaries": False},
    "weekly": {"label": "트렌드 리포트", "file": "summarize_weekly.md", "scope": "bundle",
               "min_notes": 1, "use_summaries": True},
}
TAG_INSTRUCTION = (
    "\n\n## 태그\n출력의 맨 마지막 줄에 이 콘텐츠의 주제 태그 3~5개를 `TAGS: 태그1, 태그2, 태그3` 형식으로 "
    "한 줄만 덧붙여라. 태그는 짧은 고유명사·기술 키워드 위주로(예: RAG, MCP, NotebookLM, 에이전트, 기획)."
)

# 단계 이름 (화면은 meta.steps / meta.stage를 그대로 그린다)
WAIT, DONE, FAILED, LIMIT = "대기 중", "완료", "실패", "사용량 한도 대기"
DOWNLOAD, VIDEO = "영상 다운로드 중", "영상 분석 중 (Gemini)"
ARTICLE, IMAGE = "본문 추출 중", "이미지 분석 중 (Gemini)"
PDF_TEXT, PDF_OCR = "PDF 텍스트 추출 중", "PDF 분석 중 (Gemini)"
SUMMARIZE = "요약·정리 중 (Claude)"
_EXTRACT_STEPS = {"video": [DOWNLOAD, VIDEO], "article": [ARTICLE], "pdf": [PDF_TEXT],
                  "image": [IMAGE], "text": [], "bundle": []}
_TEMP_GLOBS = ("video.*", "part*.mp4", "image.*", "captions*.txt", "*.part", "*.ytdl")
# 쓰는 중인 임시 파일(*.tmp)은 다른 스레드가 곧 교체할 수 있으므로 서버 시작 때만 지운다

_jobs: "queue.Queue[str]" = queue.Queue()
_pending: list[str] = []          # 큐 순서 표시용 (여기 없는 항목은 워커가 건너뜀)
_lock = threading.Lock()
_running: dict = {"nid": None, "proc": None}
_abort: set[str] = set()
_shutting_down = threading.Event()


class UserError(ValueError):
    """사용자에게 그대로 보여줄 입력 오류 (HTTP 400)."""


class NotCancellable(Exception):
    """지금 상태에서는 할 수 없는 작업 (HTTP 409)."""


class Duplicate(Exception):
    def __init__(self, meta: dict):
        super().__init__("이미 등록된 콘텐츠입니다")
        self.meta = meta


class Aborted(Exception):
    pass


# ---------- 저장소 ----------

def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def note_dir(nid: str) -> Path:
    if not NOTE_ID_RE.match(nid):
        raise KeyError(nid)
    d = config.NOTES_DIR / nid
    if not d.is_dir():
        raise KeyError(nid)
    return d


def _write_atomic(path: Path, text: str) -> None:
    """임시 파일에 쓴 뒤 교체 → 쓰는 도중 서버가 꺼져도 원래 파일이 깨지지 않는다.
    (그래서 읽기는 잠금 없이 해도 반쯤 쓴 파일을 읽지 않는다)
    임시 파일 이름은 매번 달라서, 같은 파일을 동시에 써도 서로의 임시 파일을 덮어쓰지 않는다."""
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(text, encoding="utf-8")
    try:
        for _ in range(5):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:  # Windows: 다른 쪽이 잠깐 열고 있는 경우
                time.sleep(0.05)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def read_meta(nid: str) -> dict:
    return _load(note_dir(nid) / "meta.json")


def update_meta(nid: str, **fields) -> dict:
    """읽고-고치고-쓰기는 _lock 안에서 한다 (동시 수정이 서로 덮어쓰지 않도록)."""
    path = note_dir(nid) / "meta.json"
    with _lock:
        meta = _load(path)
        if meta.get("title_locked") and "title_locked" not in fields:
            fields.pop("title", None)  # 사용자가 바꾼 제목은 처리 과정에서 덮어쓰지 않음
        meta.update(fields, updated_at=_now())
        _write_atomic(path, json.dumps(meta, ensure_ascii=False, indent=2))
        return meta


def read_text(nid: str, name: str) -> str | None:
    p = note_dir(nid) / name
    return p.read_text(encoding="utf-8") if p.exists() else None


def list_notes() -> list[dict]:
    if not config.NOTES_DIR.exists():
        return []
    out = []
    for d in sorted(config.NOTES_DIR.iterdir(), reverse=True):
        path = d / "meta.json"
        if NOTE_ID_RE.match(d.name) and path.exists():
            try:
                out.append(_load(path))
            except (json.JSONDecodeError, OSError):
                continue  # 손상되었거나 방금 삭제된 노트는 건너뜀
    return out


def queue_position(nid: str) -> int | None:
    with _lock:
        return _pending.index(nid) + 1 if nid in _pending else None


# ---------- URL 정규화·중복 확인 ----------

_TRACKING = re.compile(r"^(utm_\w+|si|fbclid|gclid|igshid|xmt|ref_src|ref_url|mc_cid|mc_eid|feature)$", re.I)


def youtube_id(url: str) -> str | None:
    u = urlparse(url)
    host = u.netloc.lower()
    for prefix in ("www.", "m.", "music."):
        host = host.removeprefix(prefix)
    if host == "youtu.be":
        return u.path.strip("/").split("/")[0] or None
    if host.endswith("youtube.com"):
        if u.path == "/watch":
            return (parse_qs(u.query).get("v") or [None])[0]
        m = re.match(r"^/(shorts|live|embed|v)/([\w-]{6,})", u.path)
        if m:
            return m.group(2)
    return None


def canonical_key(url: str) -> str:
    vid = youtube_id(url)
    if vid:
        return f"yt:{vid}"
    u = urlparse(url)
    q = sorted((k, v) for k, v in parse_qsl(u.query, keep_blank_values=True) if not _TRACKING.match(k))
    host = u.netloc.lower().removeprefix("www.")
    return f"{host}{u.path.rstrip('/') or '/'}" + (f"?{urlencode(q)}" if q else "")


def find_duplicate(url: str) -> dict | None:
    """실패한 노트는 중복으로 치지 않는다 (다시 넣는 것 = 다시 해 보겠다는 뜻)."""
    key = canonical_key(url)
    return next((m for m in list_notes()
                 if m.get("url") and m.get("status") != "error" and canonical_key(m["url"]) == key), None)


# ---------- 노트 생성 ----------

def _plan_steps(kind: str, has_extract: bool) -> list[str]:
    return [WAIT] + ([] if has_extract else _EXTRACT_STEPS[kind]) + [SUMMARIZE, DONE]


def _new_note(kind: str, **fields) -> dict:
    nid = f"{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:4]}"
    d = config.NOTES_DIR / nid
    d.mkdir(parents=True)
    meta = {
        "id": nid, "kind": kind, "title": "",
        "status": "queued",      # queued | running | waiting | done | error
        "stage": WAIT, "steps": _plan_steps(kind, False), "error": None, "tags": [],
        "created_at": _now(), "updated_at": _now(),
        **fields,
    }
    _write_atomic(d / "meta.json", json.dumps(meta, ensure_ascii=False, indent=2))
    invalidate_graph()   # 새 노트가 그래프에 바로 보이도록
    return meta


def create_url_note(url: str, *, video_height: int | None = None, force: bool = False) -> dict:
    if not force:
        dup = find_duplicate(url)
        if dup:
            raise Duplicate(dup)
    is_video = youtube_id(url) is not None
    extra = {"video_height": video_height} if is_video and video_height else {}
    meta = _new_note("video" if is_video else "article", url=url, title=url, **extra)
    enqueue(meta["id"])
    return meta


def _new_source_note(kind: str, title: str, source: str, filename: str, data: bytes) -> dict:
    """입력 원문을 source.*로 저장한 노트. extract.md는 처리 과정에서 만든다."""
    meta = _new_note(kind, title=title, source=source, source_file=filename)
    (note_dir(meta["id"]) / filename).write_bytes(data)
    enqueue(meta["id"])
    return meta


def create_text_note(title: str, text: str) -> dict:
    text = text.strip()
    if len(text) < 20:
        raise UserError("내용이 너무 짧습니다")
    title = title.strip() or _first_line(text, 60) or "붙여 넣은 텍스트"
    return _new_source_note("text", title, "직접 입력한 텍스트", "source.md", text.encode("utf-8"))


_FILE_KINDS = {".pdf": "pdf", ".png": "image", ".jpg": "image", ".jpeg": "image",
               ".webp": "image", ".gif": "image", ".txt": "text", ".md": "text"}


def create_file_note(filename: str, data_b64: str, title: str = "") -> dict:
    ext = Path(filename).suffix.lower()
    kind = _FILE_KINDS.get(ext)
    if not kind:
        raise UserError(f"지원하지 않는 파일 형식입니다 ({ext or '확장자 없음'}). PDF, 이미지, TXT, MD만 가능합니다")
    limit = config.UPLOAD_MAX_MB * 1024 * 1024
    if len(data_b64) > limit * 4 // 3 + 4:   # 디코딩 전에 크기부터 확인 (base64는 원본의 4/3배)
        raise UserError(f"파일이 {config.UPLOAD_MAX_MB}MB를 넘습니다")
    try:
        data = base64.b64decode(data_b64, validate=True)
    except (binascii.Error, ValueError):
        raise UserError("파일 데이터가 올바르지 않습니다 (base64 해석 실패)")
    if len(data) > limit:
        raise UserError(f"파일이 {config.UPLOAD_MAX_MB}MB를 넘습니다")
    if kind == "text":
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            text = data.decode("cp949", errors="replace")
        return create_text_note(title or Path(filename).stem, text)
    return _new_source_note(kind, title.strip() or Path(filename).stem, filename, f"source{ext}", data)


def create_bundle(note_ids: list[str], preset: str = "compare", title: str = "") -> dict:
    """여러 노트를 묶은 노트. 원문은 만들 때 스냅숏으로 저장하고, 채팅도 이 묶음 원문을 근거로 한다."""
    p = PRESETS.get(preset)
    if not p or p["scope"] != "bundle":
        raise UserError("묶음 노트에 쓸 수 없는 요약 관점입니다")
    notes = []  # (meta, extract, summary) — 각 파일은 한 번만 읽는다
    for nid in note_ids:
        try:
            m = read_meta(nid)
            extract = read_text(nid, "extract.md")
        except (KeyError, FileNotFoundError):
            continue  # 그사이 삭제된 노트
        if m.get("kind") != "bundle" and extract:
            notes.append((m, extract, read_text(nid, "summary.md")))
    if len(notes) < p["min_notes"]:
        raise UserError(f"묶을 수 있는 완료된 노트가 부족합니다 (최소 {p['min_notes']}개)")
    use_extract = not p["use_summaries"] and sum(len(e) for _, e, _ in notes) <= config.BUNDLE_MAX_CHARS
    parts = []
    for i, (m, extract, summary) in enumerate(notes, 1):
        body = re.sub(r"^# .*\n", "", extract if use_extract else (summary or extract), count=1).strip()
        parts.append(f"## [{i}] {m['title']}\n\n- 출처: {m.get('url') or m.get('source') or ''}\n"
                     f"- 등록: {m['created_at'][:10]}\n\n{body}")
    first = notes[0][0]["title"]
    title = title or f"{p['label']}: {first[:30]}" + (f" 외 {len(notes) - 1}개" if len(notes) > 1 else "")
    doc = (f"# {title}\n\n- 묶은 노트: {len(notes)}개 ({'각 노트의 원문 추출본' if use_extract else '각 노트의 요약본'})"
           "\n\n---\n\n" + "\n\n---\n\n".join(parts) + "\n")
    meta = _new_note("bundle", title=title, preset=preset, note_ids=[m["id"] for m, _, _ in notes],
                     source=f"노트 {len(notes)}개 묶음", source_file="source.md")
    _write_atomic(note_dir(meta["id"]) / "source.md", doc)
    enqueue(meta["id"])
    return meta


def create_weekly_report(days: int = 7) -> dict:
    since = datetime.now() - timedelta(days=days)
    metas = [m for m in list_notes()
             if m.get("status") == "done" and m.get("kind") != "bundle"
             and datetime.fromisoformat(m["created_at"]) >= since]
    if not metas:
        raise UserError(f"최근 {days}일 동안 완료된 노트가 없습니다")
    metas.reverse()  # 오래된 것부터
    title = f"트렌드 리포트 ({since:%m/%d}~{datetime.now():%m/%d}, {len(metas)}개)"
    return create_bundle([m["id"] for m in metas], preset="weekly", title=title)


def _first_line(text: str, n: int) -> str:
    line = next((l.strip().lstrip("#").strip() for l in text.splitlines() if l.strip()), "")
    return line[:n] + ("…" if len(line) > n else "")


# ---------- 큐 조작 ----------

def enqueue(nid: str) -> bool:
    """이미 대기 중이거나 처리 중이면 다시 넣지 않는다 (더블클릭·스케줄러와 수동 재시도가 겹쳐도 한 번만 실행)."""
    with _lock:
        if nid in _pending or _running["nid"] == nid:
            return False
        _pending.append(nid)
    _jobs.put(nid)
    return True


def retry(nid: str, **fields) -> dict:
    """다시 시도·다시 요약. 추출본이 있으면 요약 단계만 다시 한다."""
    meta = read_meta(nid)
    has_extract = (note_dir(nid) / "extract.md").exists()
    meta = update_meta(nid, status="queued", stage=WAIT, error=None, retry_at=None, progress=None,
                       steps=_plan_steps(meta["kind"], has_extract), **fields)
    enqueue(nid)
    return meta


def resummarize(nid: str, preset: str) -> dict:
    p = PRESETS.get(preset)
    if not p:
        raise UserError("알 수 없는 요약 관점입니다")
    if p["scope"] == "bundle" and read_meta(nid).get("kind") != "bundle":
        raise UserError("이 요약 관점은 묶음 노트에서만 쓸 수 있습니다")
    if not read_text(nid, "extract.md"):
        raise UserError("추출본이 없어 다시 요약할 수 없습니다")
    return retry(nid, preset=preset)


def reextract(nid: str, video_height: int | None = None) -> dict:
    """추출부터 다시: 추출본·요약을 지우고 처음부터 처리한다 (메모·채팅은 유지).
    추출이 잘못된 노트(예: Gemini가 파일을 못 읽은 채 저장된 경우, 저화질이라 화면 글자를 잘못 읽은 경우)를
    고칠 때 쓴다. video_height를 주면 영상을 그 화질로 다시 내려받는다."""
    meta = read_meta(nid)
    if meta.get("kind") == "bundle":
        raise UserError("묶음 노트는 추출 단계가 없습니다. '다시 요약'을 쓰세요")
    extra = {"video_height": video_height} if video_height and meta.get("kind") == "video" else {}
    d = note_dir(nid)
    for f in [d / "extract.md", d / "summary.md", *d.glob("chunk-*.md")]:
        f.unlink(missing_ok=True)
    return retry(nid, tags=[], reextracted_at=_now(), **extra)


def _unlink_quietly(path: Path) -> None:
    """Windows에서 다른 프로세스가 잠깐 파일을 잡고 있으면 지우기가 실패한다. 몇 번 다시 해 보고, 그래도 안 되면 넘어간다
    (남은 임시 파일은 다음 작업 끝이나 서버 시작 때 다시 지운다)."""
    for _ in range(5):
        try:
            path.unlink(missing_ok=True)
            return
        except PermissionError:
            time.sleep(0.5)
        except OSError:
            return


def _cleanup_temp(d: Path, include_tmp: bool = False, wait: bool = True) -> None:
    """wait=False면 잠긴 파일을 기다리지 않고 넘어간다 (다음 정리 때 다시 시도)."""
    for pattern in _TEMP_GLOBS + (("*.tmp",) if include_tmp else ()):
        for f in d.glob(pattern):
            if config.KEEP_VIDEO and f.name.startswith("video.") and not f.name.endswith((".part", ".ytdl")):
                continue
            if wait:
                _unlink_quietly(f)
            else:
                try:
                    f.unlink(missing_ok=True)
                except OSError:
                    pass


def _sweep_stale_temp() -> None:
    """앞선 작업에서 파일이 잠겨 있어 못 지운 영상 등을 정리한다. 작업이 끝날 때마다 부른다.
    (분석이 끝난 뒤에도 몇 분간 영상 파일이 잠겨 있어 그 작업 안에서는 못 지운 사례가 있었다.)
    대기·처리 중인 노트는 건드리지 않으려고 완료·실패 상태만 본다."""
    with _lock:
        busy = set(_pending) | {_running["nid"]}
    for meta in list_notes():
        if meta["id"] not in busy and meta.get("status") in ("done", "error"):
            _cleanup_temp(note_dir(meta["id"]), wait=False)


def _ever_processed(nid: str, d: Path) -> bool:
    """사용자가 남긴 것(메모·채팅)이나 중간 결과(구간 추출본)가 있거나 한 번이라도 완료된 노트는
    취소·중단해도 지우지 않는다."""
    return any((d / n).exists() for n in ("extract.md", "memo.md", "chat.jsonl")) \
        or any(d.glob("chunk-*.md")) or bool(read_meta(nid).get("summarized_at"))


def _remove_or_restore(nid: str, reason: str) -> dict:
    """취소·중단 후 정리: 요약이 있으면 완료로, 처리된 적이 있으면 실패로 되돌리고, 아무 결과가 없으면 삭제."""
    d = note_dir(nid)
    _cleanup_temp(d)
    if (d / "summary.md").exists():
        return {**update_meta(nid, status="done", stage=DONE, error=None, retry_at=None, progress=None),
                "deleted": False}
    if _ever_processed(nid, d):
        return {**update_meta(nid, status="error", stage=FAILED, error=reason, retry_at=None, progress=None),
                "deleted": False}
    with _lock:
        shutil.rmtree(d, ignore_errors=True)
    invalidate_graph()
    return {"id": nid, "deleted": True}


def cancel(nid: str) -> dict:
    """대기(queued·waiting) 중인 작업 취소. queue.Queue에서는 항목을 뺄 수 없으므로
    _pending에서만 지우고, 워커는 _pending에 없는 항목을 건너뛴다."""
    running, proc = False, None
    with _lock:
        # 상태 판정은 모두 잠금 안에서: 밖에서 읽으면 '한도 대기'였던 노트가 막 실행되는 순간
        # 옛 상태를 믿고 실행 중인 노트 폴더를 지울 수 있다.
        if _running["nid"] == nid:
            # 워커가 막 꺼내서 사용량을 확인하는 중 (화면에는 아직 '대기'로 보임) → 중단으로 처리
            _abort.add(nid)
            running, proc = True, _running["proc"]
        elif nid in _pending:
            _pending.remove(nid)
        elif read_meta(nid).get("status") != "waiting":
            raise NotCancellable("대기 중인 작업만 취소할 수 있습니다 (처리 중이면 '중단'을 쓰세요)")
    if running:
        if proc is not None:
            kill_tree(proc)
        return {"id": nid, "aborting": True, "deleted": False}
    return _remove_or_restore(nid, "다시 시도를 취소했습니다.")


def is_busy(nid: str) -> bool:
    """대기열에 있거나 처리 중인지 (meta 상태보다 정확함: 상태를 쓰기 직전·직후의 틈이 없다)."""
    with _lock:
        return nid in _pending or _running["nid"] == nid


def abort(nid: str) -> dict:
    """실행 중인 작업 중단: 플래그를 세우고 실행 중인 CLI 프로세스를 종료한다."""
    with _lock:
        if _running["nid"] != nid:
            raise NotCancellable("처리 중인 작업이 아닙니다")
        _abort.add(nid)
        proc = _running["proc"]
    if proc:
        kill_tree(proc)
    return {"id": nid, "aborting": True}


def delete_note(nid: str) -> dict:
    d = note_dir(nid)
    with _lock:
        if _running["nid"] == nid:
            raise NotCancellable("처리 중인 노트는 먼저 중단한 뒤 삭제하세요")
        if nid in _pending:
            _pending.remove(nid)
        shutil.rmtree(d, ignore_errors=True)
    invalidate_graph()
    return {"id": nid, "deleted": True}


def rename_note(nid: str, title: str) -> dict:
    title = title.strip()
    if not title:
        raise UserError("제목을 입력하세요")
    meta = update_meta(nid, title=title[:200], title_locked=True)
    invalidate_graph()
    return meta


KEEP_ORIGINAL_FILE = "_keep_original.md"   # 명령어·코드 등을 번역하지 않게 하는 공통 규칙
# 다른 프롬프트 뒤에 붙는 추가분이라 공통 규칙을 또 붙이지 않음
_ADDON_PROMPTS = {"chat_bundle.md", "chat_mode_source.md", "chat_mode_general.md", "_verify.md"}
CHAT_SCOPES = {"source": "chat_mode_source.md", "general": "chat_mode_general.md"}   # 채팅 답변 범위


def _prompt(name: str) -> str:
    text = (config.PROMPTS_DIR / name).read_text(encoding="utf-8")
    if name in _ADDON_PROMPTS:
        return text
    rule = config.PROMPTS_DIR / KEEP_ORIGINAL_FILE
    return f"{text.rstrip()}\n\n{rule.read_text(encoding='utf-8')}" if rule.exists() else text


def _inside(tag: str, text: str) -> str:
    """외부에서 온 글(원문·게시물·질문)을 <tag>…</tag> 안에 넣는다. 글 속의 </tag>는 무력화해서
    외부 글이 경계를 닫고 지시문처럼 보이게 만드는 것을 막는다."""
    safe = re.sub(rf"<\s*/\s*{tag}\s*>", f"</ {tag}>", text, flags=re.I)
    return f"<{tag}>\n{safe}\n</{tag}>"


# ---------- 단계·중단·진행률 ----------
# CLI는 진행률을 알려주지 않으므로, 과거 실제 소요 시간으로 예상 시간을 잡는다.
# size: analyze = 영상 길이(초), summarize = 원문 글자 수, pdf = 쪽수, image = 1

def _check_abort(nid: str) -> None:
    if nid in _abort:
        raise Aborted()


def _set_proc(nid: str):
    def on_start(proc) -> None:
        with _lock:
            _running["proc"] = proc
        if proc is not None and nid in _abort:
            kill_tree(proc)
    return on_start


def _set_stage(nid: str, stage: str, **fields) -> dict:
    """단계 전환 = 중단 확인 지점. 이전 단계의 진행 정보는 지운다."""
    _check_abort(nid)
    reset = {"stage_detail": None, "progress": None, "stage_started_at": None, "stage_expected_sec": None}
    return update_meta(nid, stage=stage, **{**reset, **fields})


def _add_step(nid: str, step: str, after: str) -> None:
    """처리 중에 단계가 늘어날 때(대표 이미지 분석, 스캔 PDF) 화면의 단계 목록에 추가."""
    steps = list(read_meta(nid).get("steps") or [])
    if step not in steps:
        steps.insert(steps.index(after) + 1 if after in steps else len(steps) - 2, step)
        update_meta(nid, steps=steps)


def _stats_path() -> Path:
    return config.NOTES_DIR / "_stats.json"


def _default_expected(kind: str, size: float) -> float:
    if kind == "analyze":
        return 30 + 0.25 * size
    if kind == "image":
        return 60
    if kind == "pdf":
        return 60 + 10 * size
    return 30 + 1.5 * size / 1000


def _expected_sec(kind: str, size: float) -> int:
    base = _default_expected(kind, size)
    try:
        hist = json.loads(_stats_path().read_text(encoding="utf-8")).get(kind, [])
    except (OSError, json.JSONDecodeError):
        hist = []
    # 최근 5건의 (실제 / 기본 추정) 비율의 중앙값으로 보정
    ratios = sorted(h["elapsed"] / _default_expected(kind, h["size"]) for h in hist[-5:])
    if ratios:
        base *= ratios[len(ratios) // 2]
    return max(10, round(base))


def _record_elapsed(kind: str, size: float, elapsed: float) -> None:
    with _lock:
        path = _stats_path()
        try:
            stats = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            stats = {}
        stats[kind] = (stats.get(kind, []) + [{"size": size, "elapsed": round(elapsed, 1)}])[-20:]
        _write_atomic(path, json.dumps(stats, indent=2))


def _timed(nid: str, stage: str, kind: str, size: float, fn, detail: str | None = None):
    """시간을 재는 CLI 단계: 예상 시간 표시 → fn(on_start=…) 실행(중단 가능) → 실제 시간 기록."""
    _set_stage(nid, stage, stage_detail=detail, progress="timed", stage_started_at=_now(),
               stage_expected_sec=_expected_sec(kind, size))
    t0 = time.monotonic()
    result = fn(on_start=_set_proc(nid))
    _check_abort(nid)
    _record_elapsed(kind, size, time.monotonic() - t0)
    return result


# ---------- 영상 ----------

def _fmt_ts(sec: float, long: bool = False) -> str:
    sec = int(max(0, sec))
    if long or sec >= 3600:
        return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}"
    return f"{sec // 60:02d}:{sec % 60:02d}"


def _download_hooks(nid: str):
    """yt-dlp 진행 콜백 → meta.download에 기록 (1초에 한 번).
    영상+음성을 따로 받는 경우 두 파일을 합친 전체 진행률을 계산한다."""
    state = {"done_parts": 0, "last": 0.0}

    def progress(d: dict) -> None:
        if nid in _abort:
            from yt_dlp.utils import DownloadCancelled
            raise DownloadCancelled("사용자가 중단함")
        info = d.get("info_dict") or {}
        parts = info.get("requested_formats") or [info]
        if d["status"] == "finished":
            state["done_parts"] += d.get("total_bytes") or d.get("downloaded_bytes") or 0
            return
        if d["status"] != "downloading" or time.monotonic() - state["last"] < 1:
            return
        state["last"] = time.monotonic()
        cur = d.get("downloaded_bytes") or 0
        cur_total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
        all_total = sum(f.get("filesize") or f.get("filesize_approx") or 0 for f in parts)
        if len(parts) > 1 and all_total:
            done = state["done_parts"] + cur
            total = max(all_total, done)
        else:
            done, total = cur, cur_total
        speed = d.get("speed")
        eta = (total - done) / speed if speed and total else d.get("eta")
        update_meta(nid, download={
            "pct": round(100 * done / total, 1) if total else None,
            "done": done, "total": total or None,
            "speed": speed, "eta": round(eta) if eta else None,
        })

    def postprocess(d: dict) -> None:
        if d["status"] == "started" and "Merger" in (d.get("postprocessor") or ""):
            update_meta(nid, download={"pct": 100, "phase": "merge"})

    return progress, postprocess


def _download_video(url: str, d: Path, nid: str, height: int) -> tuple[dict, Path, Path | None]:
    import imageio_ffmpeg
    import yt_dlp

    progress_hook, pp_hook = _download_hooks(nid)
    _cleanup_temp(d)   # 이전에 실패한 시도의 중간 파일(video.f137.mp4, *.part 등)이 결과로 잘못 집히지 않도록
    opts = {
        # mp4(H.264)+m4a 우선, 없으면 해상도 상한 내 아무거나
        "format": (
            f"bv*[height<={height}][vcodec^=avc1]+ba[ext=m4a]"
            f"/bv*[height<={height}][ext=mp4]+ba[ext=m4a]"
            f"/b[height<={height}][ext=mp4]/bv*[height<={height}]+ba/b"
        ),
        "merge_output_format": "mp4",
        "outtmpl": str(d / "video.%(ext)s"),
        "ffmpeg_location": imageio_ffmpeg.get_ffmpeg_exe(),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "progress_hooks": [progress_hook],
        "postprocessor_hooks": [pp_hook],
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
        # 진행 중·예정인 라이브는 받기 시작하면 끝나지 않는다 (디스크가 찰 때까지 받고 워커가 멈춤)
        if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming", "post_live"):
            raise RuntimeError("라이브 방송(진행 중·예정·방금 끝나 처리 중)은 분석할 수 없습니다. "
                               "다시보기가 올라온 뒤에 다시 넣어 주세요")
        info = ydl.process_ie_result(info, download=True)
        captions = _save_captions(ydl, info, d)
    return info, _downloaded_video(d, info), captions


def _downloaded_video(d: Path, info: dict) -> Path:
    """yt-dlp가 알려 준 최종 파일을 쓴다. 없으면 합쳐진 결과(video.mp4 등)를 고르고,
    포맷별 중간 파일(video.f137.mp4)·받다 만 파일(.part/.ytdl)은 고르지 않는다."""
    for r in info.get("requested_downloads") or []:
        p = Path(r.get("filepath") or "")
        if p.name and p.parent == d and p.exists():
            return p
    files = [f for f in sorted(d.glob("video.*"))
             if not re.search(r"\.f\d+\.|\.part$|\.ytdl$|\.temp\.", f.name)]
    if not files:
        raise RuntimeError("영상 다운로드 결과 파일이 없음")
    return next((f for f in files if f.suffix == ".mp4"), files[0])


def _save_captions(ydl, info: dict, d: Path) -> Path | None:
    """유튜브 자막(수동 우선, 없으면 자동 생성)을 captions.txt로 저장. 실패해도 무시."""
    try:
        lang = (info.get("language") or "").split("-")[0]
        manual, auto = info.get("subtitles") or {}, info.get("automatic_captions") or {}
        candidates = [(manual, c) for c in (lang, "ko", "en") if c] + \
                     [(auto, c) for c in (f"{lang}-orig", lang, "ko-orig", "ko", "en-orig", "en") if c]
        track = next((src[c] for src, c in candidates if c in src), None)
        fmt = next((f for f in track or [] if f.get("ext") == "vtt"), None)
        if not fmt:
            return None
        text = _vtt_to_text(ydl.urlopen(fmt["url"]).read().decode("utf-8", errors="replace"))
        if len(text) < 50:
            return None
        path = d / "captions.txt"
        path.write_text(text, encoding="utf-8")
        return path
    except Exception:
        return None


def _vtt_to_text(vtt: str, window: int = 30) -> str:
    """VTT → '[mm:ss] 문장…' (30초 단위로 묶음, 자동 자막의 반복 줄 제거)."""
    cues, ts, last = [], 0, ""
    for line in vtt.splitlines():
        m = re.match(r"^(?:(\d+):)?(\d{2}):(\d{2})\.\d{3}\s+-->", line)
        if m:
            ts = int(m.group(1) or 0) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
            continue
        if not line.strip() or line.startswith(("WEBVTT", "Kind:", "Language:", "NOTE")):
            continue
        text = re.sub(r"<[^>]+>", "", line).strip()
        if text and text != last:
            cues.append((ts, text))
            last = text
    out, cur_start, buf = [], None, []
    for ts, text in cues:
        if cur_start is None or ts - cur_start >= window:
            if buf:
                out.append(f"[{_fmt_ts(cur_start)}] " + " ".join(buf))
            cur_start, buf = ts, []
        buf.append(text)
    if buf:
        out.append(f"[{_fmt_ts(cur_start)}] " + " ".join(buf))
    return "\n".join(out)


def _video_hints(info: dict, captions: Path | None, segment: tuple[float, float] | None) -> str:
    """참고 자료 안내. 분할 구간이면 챕터·자막 시각을 그 구간 기준(00:00부터)으로 바꿔서 준다
    — 출력은 구간 기준으로 쓰라면서 참고 자료는 전체 기준으로 주면, 모델이 전체 시각을 섞어 써서
    서버 보정 때 시각이 두 번 밀린다."""
    off, end = segment if segment else (0.0, float("inf"))
    basis = "이 영상 파일 기준 시각" if segment else "영상 기준 시각"
    lines = []
    chapters = [(c.get("start_time", 0) - off, c.get("title", "")) for c in info.get("chapters") or []
                if c.get("end_time", c.get("start_time", 0) + 1) > off and c.get("start_time", 0) < end]
    if chapters:
        ch = " / ".join(f"{_fmt_ts(max(0, t))} {title}" for t, title in chapters[:40])
        lines.append(f"- 유튜브 챕터(섹션 구분 참고용, {basis}): {ch}")
    if captions:
        lines.append(
            f"- 같은 폴더의 `{captions.name}`는 유튜브 자막(자동 생성일 수 있음, {basis})이다. "
            "이 파일도 읽어서 고유명사·전문용어 철자 확인과 잘 안 들리는 발언 보완에만 참고하라. "
            "영상에서 확인되지 않는 내용을 자막만 보고 추가하지는 마라."
        )
    if segment:
        lines.append(
            f"- 이 영상 파일은 전체 영상의 {_fmt_ts(segment[0])}~{_fmt_ts(segment[1])} 구간을 잘라낸 조각이다. "
            "**타임스탬프는 이 조각 파일 기준(00:00부터)으로** 적어라 (서버가 전체 기준으로 바꾼다). "
            "위 챕터·자막 시각도 이미 이 조각 기준으로 맞춰 두었다."
        )
        if segment[0] > 0:
            lines.append("- 중간 구간이므로 `## 개요`는 생략하고 시간순 섹션부터 출력하라.")
    return ("\n## 참고 자료\n" + "\n".join(lines) + "\n") if lines else ""


_CAPTION_LINE_RE = re.compile(r"^\[((?:\d+:)?\d{1,2}:\d{2})\]\s?(.*)$")


def _segment_captions(captions: Path | None, d: Path, idx: int, start: float, end: float) -> Path | None:
    """전체 자막에서 [start, end] 구간만 골라 시각을 구간 기준으로 바꾼 captions_partN.txt."""
    if not captions or not captions.exists():
        return None
    out = []
    for line in captions.read_text(encoding="utf-8").splitlines():
        m = _CAPTION_LINE_RE.match(line)
        if not m:
            continue
        sec = sum(int(x) * 60 ** i for i, x in enumerate(reversed(m.group(1).split(":"))))
        if start - 30 <= sec <= end:   # 자막은 30초 단위로 묶여 있어서 앞쪽 30초를 더 본다
            out.append(f"[{_fmt_ts(max(0, sec - start))}] {m.group(2)}")
    if not out:
        return None
    path = d / f"captions_part{idx}.txt"
    path.write_text("\n".join(out), encoding="utf-8")
    return path


_EXTRACT_FAILED_RE = re.compile(r"^\s*`?EXTRACT_FAILED\s*:?\s*(.*)", re.S)
# 지시를 어기고 실패를 설명문으로 돌려준 경우를 잡기 위한 알려진 오류 문구.
# 오탐을 막으려고 '짧은 응답' + '읽으려던 파일 이름을 언급' + '오류 문구'가 모두 맞을 때만 실패로 본다.
_READ_ERROR_RE = re.compile(r"exceeds the \d+\s*MB limit|파일 크기 제한|읽기에 실패|could not (?:read|open) the file", re.I)


def _checked(text: str, what: str, filename: str = "") -> str:
    """agy가 파일을 읽지 못하고 돌려준 응답이면 실패로 처리한다 (오류 설명이 추출본·요약이 되지 않도록)."""
    m = _EXTRACT_FAILED_RE.match(text)
    if m:
        raise RuntimeError(f"Gemini가 {what} 파일을 읽지 못함: {m.group(1).strip().strip('`').strip()[:300] or '사유 없음'}")
    if filename and len(text) < 3000 and filename in text and _READ_ERROR_RE.search(text):
        brief = " ".join(text.split())[:300]
        raise RuntimeError(f"Gemini가 {what} 파일을 읽지 못함: {brief}")
    return text


def _agy_video(nid: str, d: Path, video: Path, info: dict, captions: Path | None,
               segment: tuple[float, float] | None = None, detail: str | None = None) -> str:
    prompt = (_prompt("extract_video.md").replace("{video_file}", video.name)
              .replace("{hints}", _video_hints(info, captions, segment)))
    size = (segment[1] - segment[0]) if segment else (info.get("duration") or 300)
    return _checked(_timed(nid, VIDEO, "analyze", size,
                           partial(run_agy, prompt, cwd=d, timeout=config.EXTRACT_TIMEOUT), detail=detail),
                    "영상", video.name)


_TS = r"(?:\d{1,2}:)?\d{1,2}:\d{2}"
# 대괄호 안의 시각([12:30], [1:02:03], [12:30~13:10])만 영상 타임스탬프로 본다.
# 본문 속 "오후 12:30", "09:00~18:00" 같은 일반 시각은 건드리지 않는다 (프롬프트도 시각을 대괄호로 쓰게 한다).
_BRACKET_TS_RE = re.compile(rf"\[\s*({_TS})(\s*[~–\-]\s*)?({_TS})?\s*\]")


def _shift_timestamps(text: str, offset: float, long: bool) -> str:
    """코드 블록 밖, 대괄호 안의 mm:ss / h:mm:ss 를 offset초만큼 뒤로 민다 (분할 추출 결과를 전체 기준으로)."""
    def one(ts: str) -> str | None:
        parts = [int(x) for x in ts.split(":")]
        if parts[-1] >= 60 or (len(parts) == 3 and parts[1] >= 60):
            return None
        return _fmt_ts(sum(p * 60 ** i for i, p in enumerate(reversed(parts))) + offset, long)

    def shift(m: re.Match) -> str:
        a = one(m.group(1))
        b = one(m.group(3)) if m.group(3) else None
        if a is None or (m.group(3) and b is None):
            return m.group(0)
        return f"[{a}{m.group(2) or ''}{b or ''}]" if m.group(3) else f"[{a}]"

    out, in_code = [], False
    for line in text.split("\n"):
        if line.lstrip().startswith("```"):
            in_code = not in_code
        out.append(line if in_code else _BRACKET_TS_RE.sub(shift, line))
    return "\n".join(out)


def _plan_parts(duration: float, size_mb: float) -> int:
    """나눌 구간 수 = max(길이 기준, 파일 크기 기준).
    길이: SPLIT_MIN분을 넘으면 CHUNK_MIN분 안팎으로. 크기: agy 읽기 한도의 80% 안팎으로
    (-c copy로 자르면 키프레임 위치에 따라 구간 크기가 조금씩 달라지므로 여유를 둔다)."""
    by_len = math.ceil(duration / (config.CHUNK_MIN * 60)) if duration > config.SPLIT_MIN * 60 else 1
    by_size = math.ceil(size_mb / (config.AGY_FILE_MAX_MB * 0.8))
    return max(1, by_len, by_size)


def _extract_chunked(nid: str, d: Path, video: Path, info: dict, captions: Path | None, parts: int) -> str:
    import imageio_ffmpeg

    ff = imageio_ffmpeg.get_ffmpeg_exe()
    duration = float(info.get("duration") or 0)
    if not duration:
        raise RuntimeError("영상 길이를 알 수 없어 구간으로 나누지 못함 — 화질을 기본(480p)으로 바꿔 다시 넣어 보세요")
    step = duration / parts
    starts = [round(i * step) for i in range(parts)]
    long = duration >= 3600
    bodies = []
    for i, s in enumerate(starts):
        e = min(duration, starts[i + 1] + 10) if i + 1 < len(starts) else duration  # 10초 겹침
        label = f"구간 {i + 1}/{len(starts)} ({_fmt_ts(s, long)}~{_fmt_ts(e, long)})"
        # 구간별 결과를 디스크에 남겨 두고, 다시 시도할 때 끝난 구간은 건너뛴다
        # (마지막 구간에서 실패해도 앞 구간에 쓴 시간·Gemini 사용량이 날아가지 않도록).
        # 파일 이름에 구간 수를 넣어서, 나누는 방식이 바뀌면 예전 결과를 쓰지 않게 한다.
        checkpoint = d / f"chunk-{parts}-{i + 1}.md"
        if checkpoint.exists():
            bodies.append(checkpoint.read_text(encoding="utf-8"))
            continue
        part = d / f"part{i + 1}.mp4"
        p = _run([ff, "-y", "-loglevel", "error", "-ss", str(s), "-i", str(video), "-t", str(e - s),
                  "-c", "copy", "-avoid_negative_ts", "make_zero", str(part)],
                 cwd=d, timeout=600, on_start=_set_proc(nid))
        _check_abort(nid)
        if p.returncode != 0 or not part.exists():
            raise RuntimeError(f"영상 분할 실패: {(p.stderr or '').strip()[-300:]}")
        part_mb = part.stat().st_size / 1024 / 1024
        if part_mb > config.AGY_FILE_MAX_MB:
            part.unlink(missing_ok=True)
            raise RuntimeError(f"구간 파일이 너무 큼 ({part_mb:.0f}MB > {config.AGY_FILE_MAX_MB:g}MB) — "
                               "화질을 기본(480p)으로 바꿔 다시 넣어 보세요")
        part_captions = _segment_captions(captions, d, i + 1, s, e)
        try:
            body = _agy_video(nid, d, part, info, part_captions, (s, e), detail=label)
        finally:
            _unlink_quietly(part)
            if part_captions:
                _unlink_quietly(part_captions)
        text = f"> 🎞 {label}\n\n" + _shift_timestamps(body, s, long)
        _write_atomic(checkpoint, text)
        bodies.append(text)
    return "\n\n".join(bodies)


def _process_video(nid: str, d: Path, meta: dict) -> str:
    _set_stage(nid, DOWNLOAD, progress="download", download=None)
    height = int(meta.get("video_height") or config.VIDEO_MAX_HEIGHT)
    info, video, captions = _download_video(meta["url"], d, nid, height)
    title = info.get("title") or meta["url"]
    duration = info.get("duration") or 0
    channel = info.get("channel") or info.get("uploader")
    update_meta(nid, title=title, channel=channel, duration=duration)
    size_mb = video.stat().st_size / 1024 / 1024
    parts = _plan_parts(duration, size_mb)
    try:
        body = _extract_chunked(nid, d, video, info, captions, parts) if parts > 1 \
            else _agy_video(nid, d, video, info, captions)
    finally:
        if not config.KEEP_VIDEO:
            _unlink_quietly(video)
        if captions:
            _unlink_quietly(captions)
    extras = (["유튜브 자막을 용어 확인용으로 참고"] if captions else []) + \
             ([f"{parts}개 구간(약 {duration / parts / 60:.0f}분씩)으로 나눠 추출 — 영상 {size_mb:.0f}MB"] if parts > 1 else [])
    return (f"# {title}\n\n- 출처: {meta['url']}\n- 채널: {channel or '-'}\n"
            f"- 길이: {_fmt_ts(duration) if duration else '알 수 없음'}\n"
            + (f"- 추출 방식: {', '.join(extras)}\n" if extras else "")
            + f"\n---\n\n{body}")


# ---------- 기사·SNS ----------

def _process_article(nid: str, d: Path, meta: dict) -> str:
    import trafilatura

    _set_stage(nid, ARTICLE)
    html = _fetch_page(meta["url"])
    text = trafilatura.extract(html, output_format="markdown", include_tables=True, include_links=False)
    md = trafilatura.extract_metadata(html)
    title = (md.title if md and md.title else None) or meta["url"]
    source_lines = [f"- 출처: {meta['url']}"]

    if not text or len(text) < 200:
        # SNS(Threads·X 등)·JS 렌더링 페이지: 본문 대신 미리보기(og) 정보를 쓴다
        desc = _meta_tag(html, "og:description") or _meta_tag(html, "description") or ""
        if len(desc) < 30:
            raise RuntimeError("본문을 추출하지 못함 (로그인이 필요하거나 JS로만 그려지는 페이지일 수 있음)")
        source_lines.append(f"- 작성자/페이지: {title}")
        image = _meta_tag(html, "og:image")
        if image:
            source_lines.append(f"- 대표 이미지: {image}")
        source_lines.append(
            "- 참고: 본문 추출이 안 되는 페이지라 미리보기 정보(og:description)로 대신했습니다. "
            "로그인해야 보이는 이어진 글·댓글은 포함되지 않습니다."
            + (" 첨부 대표 이미지는 Gemini로 분석해 아래에 덧붙였습니다." if image else "")
        )
        title = _first_line(desc, 80) or title
        text = desc
        if image:
            update_meta(nid, title=title)
            _add_step(nid, IMAGE, after=ARTICLE)
            text += "\n\n" + _analyze_image_url(nid, d, urljoin(meta["url"], image), desc)

    update_meta(nid, title=title)
    return f"# {title}\n\n" + "\n".join(source_lines) + f"\n\n---\n\n{text}\n"


_DIRECT_HINT = " 본문을 복사해 '직접 넣기'로 넣으면 분석할 수 있습니다."
_HTTP_REASONS = {
    401: "로그인이 필요한 페이지입니다 (HTTP 401).",
    403: "사이트가 자동 수집을 막고 있습니다 (HTTP 403, 봇 차단).",
    404: "페이지가 없습니다 (HTTP 404). 주소를 확인하세요.",
    410: "삭제된 페이지입니다 (HTTP 410).",
    429: "요청이 너무 많다고 사이트가 거부했습니다 (HTTP 429). 잠시 뒤 다시 시도하세요.",
}


def _fetch_page(url: str) -> str:
    """페이지 HTML을 가져온다. 실패하면 원인(주소 없음·차단·404·연결 실패 등)을 구분해 알려 준다."""
    from trafilatura.downloads import fetch_response

    r = fetch_response(url, decode=True)
    if r is None:
        host = urlparse(url).hostname or ""
        try:
            socket.getaddrinfo(host, None)
        except (socket.gaierror, UnicodeError):
            raise RuntimeError(f"페이지를 가져오지 못함: 도메인 '{host}'을(를) 찾을 수 없습니다 (DNS 조회 실패). "
                               "주소가 맞는지, 사이트가 없어졌거나 회사·학교 네트워크에서 막힌 사이트가 아닌지 확인하세요.")
        raise RuntimeError("페이지를 가져오지 못함: 서버에 연결하지 못했습니다 (시간 초과·연결 거부·보안 연결 오류 등). "
                           "브라우저에서 열리는지 확인한 뒤 다시 시도하세요.")
    if r.status >= 400:
        reason = _HTTP_REASONS.get(r.status) or (
            f"사이트 서버 오류입니다 (HTTP {r.status}). 잠시 뒤 다시 시도하세요." if r.status >= 500
            else f"사이트가 요청을 거부했습니다 (HTTP {r.status}).")
        raise RuntimeError(f"페이지를 가져오지 못함: {reason}"
                           + (_DIRECT_HINT if r.status in (401, 403, 429) else ""))
    html = r.html if isinstance(getattr(r, "html", None), str) else None
    if not html:
        raise RuntimeError("페이지를 가져오지 못함: 내용이 비어 있거나 HTML이 아닙니다 (파일 다운로드 주소일 수 있음)."
                           + _DIRECT_HINT)
    return html


_IMAGE_EXT = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif"}


def _check_public_http(url: str) -> None:
    """외부 페이지가 정한 주소(og:image)를 서버가 대신 가져오므로, 로컬 파일(file://)이나
    이 PC·사내망 주소를 가리키면 거부한다 (로컬 파일·내부 서비스 내용이 추출본으로 새는 것 방지)."""
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise RuntimeError(f"http(s) 주소가 아님 ({u.scheme or '형식 오류'})")
    try:
        addrs = {info[4][0] for info in socket.getaddrinfo(u.hostname, u.port or None)}
    except socket.gaierror:
        raise RuntimeError(f"주소를 찾을 수 없음 ({u.hostname})")
    for a in addrs:
        ip = ipaddress.ip_address(a.split("%")[0])
        if not ip.is_global:
            raise RuntimeError(f"내부망·로컬 주소는 가져오지 않음 ({u.hostname} → {ip})")


class _PublicOnlyRedirect(urllib.request.HTTPRedirectHandler):
    """리다이렉트로 내부망 주소로 넘어가는 것도 막는다."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_public_http(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _download_image(url: str, d: Path) -> Path:
    _check_public_http(url)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    opener = urllib.request.build_opener(_PublicOnlyRedirect())
    with opener.open(req, timeout=30) as r:
        ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype not in _IMAGE_EXT:
            raise RuntimeError(f"이미지가 아님 ({ctype or '형식 알 수 없음'})")
        data = r.read(20 * 1024 * 1024 + 1)
    if len(data) > 20 * 1024 * 1024:
        raise RuntimeError("이미지가 20MB를 넘음")
    path = d / f"image{_IMAGE_EXT[ctype]}"
    path.write_bytes(data)
    return path


def _agy_image(nid: str, d: Path, image: Path, post_text: str) -> str:
    safe_post = re.sub(r"<\s*/\s*post\s*>", "</ post>", post_text[:1500], flags=re.I)
    prompt = (_prompt("extract_image.md").replace("{image_file}", image.name)
              .replace("{post_text}", safe_post))
    return _checked(_timed(nid, IMAGE, "image", 1, partial(run_agy, prompt, cwd=d, timeout=600)),
                    "이미지", image.name)


def _analyze_image_url(nid: str, d: Path, url: str, post_text: str) -> str:
    """SNS 대표 이미지 분석. 실패해도 노트 전체를 실패시키지 않고 사유만 남긴다 (중단은 예외)."""
    path = None
    try:
        path = _download_image(url, d)
        return f"## 첨부 이미지 분석 (Gemini)\n\n{_agy_image(nid, d, path, post_text)}"
    except Exception as e:  # 네트워크·형식·agy 오류 모두 비치명적
        _check_abort(nid)
        return f"## 첨부 이미지 분석\n\n> 이미지 분석 실패: {e}"
    finally:
        if path:
            path.unlink(missing_ok=True)


def _meta_tag(html: str, name: str) -> str | None:
    """<meta property|name="name" content="..."> 값을 줄바꿈을 살려서 읽는다.
    속성 순서와 따옴표 종류("·'·없음)에 상관없이 읽는다."""
    from html import unescape

    want = name.lower()
    for tag in _META_RE.finditer(html):
        attrs = {a.group(1).lower(): next(v for v in a.groups()[1:] if v is not None)
                 for a in _ATTR_RE.finditer(tag.group(1))}
        if want in ((attrs.get("property") or "").lower(), (attrs.get("name") or "").lower()):
            return unescape(attrs.get("content") or "").strip() or None
    return None


_META_RE = re.compile(r"<meta\b([^>]*)>", re.I)
_ATTR_RE = re.compile(r"""([\w:.-]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))""")


# ---------- 직접 넣은 원문 ----------

def _process_text(nid: str, d: Path, meta: dict) -> str:
    text = (d / meta["source_file"]).read_text(encoding="utf-8")
    return f"# {meta['title']}\n\n- 출처: {meta['source']}\n\n---\n\n{text}\n"


def _process_bundle(nid: str, d: Path, meta: dict) -> str:
    return (d / meta["source_file"]).read_text(encoding="utf-8")


def _process_image_file(nid: str, d: Path, meta: dict) -> str:
    body = _agy_image(nid, d, d / meta["source_file"], "(사용자가 직접 올린 이미지. 게시물 본문 없음)")
    return f"# {meta['title']}\n\n- 출처: 직접 올린 이미지 ({meta['source']})\n\n---\n\n{body}\n"


def _process_pdf(nid: str, d: Path, meta: dict) -> str:
    from pypdf import PdfReader

    _set_stage(nid, PDF_TEXT)
    src = d / meta["source_file"]
    reader = PdfReader(src)
    pages = [(i + 1, (p.extract_text() or "").strip()) for i, p in enumerate(reader.pages)]
    text = "\n\n".join(f"## [p.{i}]\n\n{t}" for i, t in pages if t)
    title = meta["title"]
    pdf_title = reader.metadata.title if reader.metadata and reader.metadata.title else ""
    if pdf_title and title == Path(meta["source"]).stem:  # 파일 이름 대신 문서 제목 사용
        title = update_meta(nid, title=pdf_title)["title"]
    method = "PDF 텍스트 추출"
    # 글자가 거의 없는 쪽(80자 미만)이 30% 이상이면 Gemini로 다시 읽는다.
    # 평균만 보면 글 많은 1쪽 + 그림 슬라이드 20쪽 같은 문서에서 그림 쪽 내용을 통째로 놓친다.
    sparse = sum(1 for _, t in pages if len(t) < 80)
    if len(text) < 80 * max(1, len(pages)) or sparse >= max(1, 0.3 * len(pages)):
        _add_step(nid, PDF_OCR, after=PDF_TEXT)
        text = _checked(_timed(nid, PDF_OCR, "pdf", len(pages),
                               partial(run_agy, _prompt("extract_pdf.md").replace("{pdf_file}", src.name),
                                       cwd=d, timeout=config.EXTRACT_TIMEOUT)), "PDF", src.name)
        method = "Gemini 문서 분석 (텍스트 층이 없거나 그림 위주인 쪽이 많은 PDF)"
    return (f"# {title}\n\n- 출처: 직접 올린 PDF ({meta['source']}, {len(pages)}쪽)\n"
            f"- 추출 방식: {method}\n\n---\n\n{text}\n")


# ---------- 정리 ----------

def _split_tags(text: str) -> tuple[str, list[str]]:
    # `TAGS: a, b` · **TAGS:** a, b · **TAGS**: a, b · _TAGS:_ a 처럼 강조 기호가 붙어도 인식
    matches = list(re.finditer(r"^\s*[*_`]*TAGS?[*_`]*\s*:\s*[*_`]*\s*(.+?)[*_`]*\s*$", text, re.M | re.I))
    if not matches:
        return text.strip(), []
    m = matches[-1]
    tags = []
    for t in re.split(r"[,，]", m.group(1)):
        t = t.strip().strip("#`*").strip()
        if t and t.lower() not in {x.lower() for x in tags}:
            tags.append(t[:30])
    body = (text[:m.start()] + text[m.end():]).rstrip()
    body = re.sub(r"\n#{1,3}\s*태그\s*$", "", body).rstrip()
    return body, tags[:6]


_PROCESSORS = {
    "video": _process_video,
    "article": _process_article,
    "pdf": _process_pdf,
    "image": _process_image_file,
    "text": _process_text,
    "bundle": _process_bundle,
}


def process(nid: str) -> None:
    d = note_dir(nid)
    meta = update_meta(nid, status="running", error=None, retry_at=None)
    extract_path = d / "extract.md"
    # 재시도·다시 요약 시 이미 추출본이 있으면 추출을 건너뛴다
    if extract_path.exists():
        extract = extract_path.read_text(encoding="utf-8")
    else:
        extract = _PROCESSORS[meta["kind"]](nid, d, meta)
        _check_abort(nid)
        _write_atomic(extract_path, extract)
        for f in d.glob("chunk-*.md"):   # 구간별 중간 결과는 합친 추출본이 저장되면 필요 없음
            _unlink_quietly(f)
    preset = meta.get("preset") or ("compare" if meta["kind"] == "bundle" else "default")
    # 요약 관점 지시 + 확인 필요(원문 안 모순·판독 의심 값) + 태그
    prompt = (f"{_prompt(PRESETS[preset]['file'])}\n\n{_prompt('_verify.md')}{TAG_INSTRUCTION}"
              f"\n\n{_inside('source', extract)}\n")
    summary, tags = _split_tags(_timed(nid, SUMMARIZE, "summarize", len(extract),
                                       partial(run_claude, prompt, cwd=d, timeout=config.CLAUDE_TIMEOUT)))
    _write_atomic(d / "summary.md", summary)
    _set_stage(nid, DONE, status="done", tags=tags, preset=preset, summarized_at=_now())
    invalidate_graph()
    _cleanup_temp(d)   # 추출 중에 못 지운 영상·이미지 임시 파일 정리


# ---------- 사용량 연동 ----------

_LIMIT_HINT = re.compile(r"429|rate.?limit|usage|quota|limit|exhaust|한도|사용량", re.I)


def _ts(iso: str) -> float:
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


def _needed_services(nid: str, meta: dict) -> set[str]:
    has_extract = (config.NOTES_DIR / nid / "extract.md").exists()
    if not has_extract and meta.get("kind") in ("video", "image", "pdf"):
        return {"claude", "gemini"}
    return {"claude"}


def _limit_reset_at(nid: str, meta: dict, fresh: bool = False) -> str | None:
    """필요한 서비스의 남은 사용량이 LIMIT_PAUSE_PCT 이하이면 가장 늦은 초기화 시각을 돌려준다.
    작업 전 확인은 10분 캐시를 써서 사용량 CLI를 매번 띄우지 않는다."""
    from . import usage

    try:
        u = usage.get_usage(force=fresh, max_age=600)
    except Exception:
        return None
    resets = []
    for svc in _needed_services(nid, meta):
        for b in (u.get(svc) or {}).get("buckets") or []:
            name = b.get("name", "")
            if svc == "claude" and not (name.startswith("현재 세션") or "전체 모델" in name):
                continue  # 모델별 주간 한도는 이 앱이 쓰는 모델과 다를 수 있어 제외
            if b.get("remaining_pct", 100) <= config.LIMIT_PAUSE_PCT and b.get("resets_at"):
                resets.append(b["resets_at"])
    return max(resets, key=_ts) if resets else None


def _wait_for_reset(nid: str, reset_at: str, error: str | None = None) -> None:
    retry_at = datetime.fromtimestamp(_ts(reset_at) + 60).isoformat(timespec="seconds")
    update_meta(nid, status="waiting", stage=LIMIT, progress=None, retry_at=retry_at, error=error)


def _scheduler() -> None:
    """한도 대기 중인 작업을 초기화 시각이 지나면 다시 큐에 넣는다."""
    while True:
        time.sleep(30)
        try:
            for meta in list_notes():
                if meta.get("status") == "waiting" and meta.get("retry_at") \
                        and _ts(meta["retry_at"]) <= time.time():
                    retry(meta["id"])
        except Exception:
            traceback.print_exc()


# ---------- 워커 ----------

def _worker() -> None:
    while True:
        nid = _jobs.get()
        with _lock:
            # 취소됐거나(=_pending에 없음) 재시도로 중복 등록된 항목은 건너뛴다
            if nid not in _pending:
                _jobs.task_done()
                continue
            # 대기 목록에서 빼는 것과 '처리 중' 표시를 한 번에 한다. 사이에 틈이 있으면
            # 사용량 확인(최대 90초) 동안 취소·중단이 거부되고 삭제는 허용되는 공백이 생긴다.
            _pending.remove(nid)
            _running.update(nid=nid, proc=None)
        try:
            reset_at = _limit_reset_at(nid, read_meta(nid))
            _check_abort(nid)   # 사용량을 확인하는 동안 취소·중단했으면 여기서 멈춘다
            if reset_at:
                _wait_for_reset(nid, reset_at)
                continue
            process(nid)
        except KeyError:
            pass  # 처리 전·중에 삭제된 노트
        except Exception as e:
            if _shutting_down.is_set():
                pass  # 서버 종료로 끊긴 작업: running 상태 그대로 두면 다음 시작 때 이어서 처리
            elif nid in _abort:
                try:
                    _remove_or_restore(nid, "사용자가 중단했습니다.")
                except KeyError:
                    pass
            elif isinstance(e, RuntimeError):  # CliError 포함: 사유를 그대로 보여준다
                _fail(nid, str(e))
            else:
                traceback.print_exc()
                _fail(nid, f"{type(e).__name__}: {e}")
        finally:
            with _lock:
                _running.update(nid=None, proc=None)
                _abort.discard(nid)
            try:
                _sweep_stale_temp()
            except Exception:   # noqa: BLE001 — 정리 실패가 워커를 멈추면 안 됨
                traceback.print_exc()
            _jobs.task_done()


def _fail(nid: str, msg: str) -> None:
    try:
        meta = read_meta(nid)
        # 오류 내용이 사용량 한도로 보일 때만 '한도 대기'로 돌린다. (내용과 상관없이 남은 사용량만 보면,
        # 죽은 URL·파일 크기 초과 같은 일반 오류도 사용량이 적을 때 몇 시간 뒤 헛되이 다시 시도된다)
        reset_at = _limit_reset_at(nid, meta, fresh=True) if _LIMIT_HINT.search(msg) else None
        if reset_at:
            _wait_for_reset(nid, reset_at, error=msg[:2000])
            return
        # 다시 요약하다 실패한 경우 기존 요약이 있으면 완료 상태로 두고 오류만 알린다
        done = (note_dir(nid) / "summary.md").exists()
        update_meta(nid, status="done" if done else "error", stage=DONE if done else FAILED,
                    error=msg[:2000], progress=None, stage_detail=None)
    except KeyError:
        pass


def start_worker() -> None:
    config.NOTES_DIR.mkdir(parents=True, exist_ok=True)
    for d in config.NOTES_DIR.iterdir():
        if not NOTE_ID_RE.match(d.name):
            continue
        try:
            meta = _load(d / "meta.json")
        except (OSError, json.JSONDecodeError):
            continue
        if meta.get("status") == "cancelled":  # 이전 버전의 '취소됨' 노트 정리
            shutil.rmtree(d, ignore_errors=True)
            continue
        _cleanup_temp(d, include_tmp=True)
    # 서버가 꺼졌을 때 끝나지 않은 작업은 다시 큐에 넣는다 (한도 대기는 스케줄러가 처리)
    for meta in reversed(list_notes()):
        if meta.get("status") in ("queued", "running"):
            retry(meta["id"])
    threading.Thread(target=_worker, daemon=True, name="deepdive-worker").start()
    threading.Thread(target=_scheduler, daemon=True, name="deepdive-scheduler").start()


# ---------- 검색 ----------

def _snippet(text: str, term: str, width: int = 50) -> str | None:
    i = text.lower().find(term)
    if i < 0:
        return None
    s, e = max(0, i - width), min(len(text), i + len(term) + width)
    snip = re.sub(r"\s+", " ", text[s:e]).strip()
    return ("…" if s > 0 else "") + snip + ("…" if e < len(text) else "")


def search_notes(q: str = "", tag: str = "") -> list[dict]:
    terms = [t for t in q.lower().split() if t]
    out = []
    for meta in list_notes():
        if tag and tag.lower() not in [t.lower() for t in meta.get("tags") or []]:
            continue
        if terms:
            texts = [read_text(meta["id"], n) or "" for n in ("memo.md", "summary.md", "extract.md")]
            hay = "\n".join([meta.get("title") or "", " ".join(meta.get("tags") or []), *texts]).lower()
            if not all(t in hay for t in terms):
                continue
            meta = {**meta, "snippet": next(filter(None, (_snippet(t, terms[0]) for t in texts)), None)}
        out.append(meta)
    return out


# ---------- 내 메모·링크 (지식 베이스) ----------
# 메모의 [[노트 id 또는 제목|보여줄 글자]]가 노트 사이의 링크가 된다 (Obsidian 위키링크 형식).
# 묶음 노트 → 원래 노트도 링크로 친다. 모두 notes/ 폴더를 그때그때 읽어 계산한다.

WIKILINK_RE = re.compile(r"\[\[([^\[\]|\n]+?)(?:\|[^\[\]\n]*)?\]\]")


_memo_rev: dict[str, float] = {}   # 노트별 마지막으로 저장한 메모 판 번호 (서버 실행 중에만 유지)


def save_memo(nid: str, text: str, rev: float | None = None) -> dict:
    """rev: 화면이 매기는 판 번호(커지기만 함). 늦게 도착한 옛 판이 최신 메모를 덮어쓰지 않도록,
    이미 저장한 판보다 작은 번호는 무시한다. 쓰기는 잠금 안에서 한다."""
    path = note_dir(nid) / "memo.md"
    text = text.rstrip()
    with _lock:
        if rev is not None:
            if rev < _memo_rev.get(nid, float("-inf")):
                return {"id": nid, "stale": True, "saved_at": _now()}
            _memo_rev[nid] = rev
        if text:
            _write_atomic(path, text + "\n")
        else:
            path.unlink(missing_ok=True)
    invalidate_graph()
    return {"id": nid, "memo": text or None, "saved_at": _now()}


# 링크 그래프는 모든 노트의 meta.json·memo.md를 읽어 만든다. 진행 중인 노트 화면은 1.5~3초마다
# 상세를 다시 읽으므로, 계산 결과를 잠깐 재사용하고 메모·제목·노트가 바뀌면 바로 버린다.
# (다른 편집기로 memo.md를 고친 경우도 GRAPH_TTL초 안에 반영된다)
GRAPH_TTL = 10.0
_graph_cache: dict = {"at": 0.0, "data": None}


def invalidate_graph() -> None:
    _graph_cache["data"] = None


def link_graph() -> dict:
    """캐시를 거치는 link_graph (돌려받은 값은 고치지 말 것)."""
    data, at = _graph_cache["data"], _graph_cache["at"]
    if data is not None and time.monotonic() - at < GRAPH_TTL:
        return data
    data = _build_link_graph()
    _graph_cache.update(data=data, at=time.monotonic())
    return data


def _build_link_graph() -> dict:
    """노드 = 노트, 링크 = 메모의 위키링크(memo) + 묶음 노트의 원래 노트(bundle)."""
    metas = list_notes()
    ids = {m["id"] for m in metas}
    by_title: dict[str, str] = {}
    for m in reversed(metas):  # 제목이 같으면 최신 노트로
        by_title[(m.get("title") or "").strip().lower()] = m["id"]

    def resolve(target: str) -> str | None:
        target = target.strip()
        return target if target in ids else by_title.get(target.lower())

    links, seen = [], set()

    def add(src: str, dst: str | None, kind: str) -> None:
        if dst and dst != src and (src, dst, kind) not in seen:
            seen.add((src, dst, kind))
            links.append({"source": src, "target": dst, "type": kind})

    for m in metas:
        for nid in m.get("note_ids") or []:
            add(m["id"], nid if nid in ids else None, "bundle")
        memo = read_text(m["id"], "memo.md") or ""
        for target in WIKILINK_RE.findall(memo):
            add(m["id"], resolve(target), "memo")
    nodes = [{k: m.get(k) for k in ("id", "title", "kind", "status", "tags", "preset", "created_at")}
             for m in metas]
    return {"nodes": nodes, "links": links}


def note_links(nid: str, graph: dict | None = None) -> dict:
    """한 노트의 나가는 링크·백링크·관련 노트(같은 태그, 드문 태그일수록 높은 점수)."""
    g = graph or link_graph()
    nodes = {n["id"]: n for n in g["nodes"]}
    me = nodes.get(nid)
    if not me:
        return {"out": [], "back": [], "related": []}
    brief = lambda n, **kw: {"id": n["id"], "title": n["title"], "kind": n["kind"],  # noqa: E731
                             "preset": n.get("preset"), **kw}
    out = [brief(nodes[l["target"]], via=l["type"]) for l in g["links"] if l["source"] == nid]
    back = [brief(nodes[l["source"]], via=l["type"]) for l in g["links"] if l["target"] == nid]
    linked = {x["id"] for x in out + back} | {nid}

    df: dict[str, int] = {}
    for n in g["nodes"]:
        for t in {t.lower() for t in n.get("tags") or []}:
            df[t] = df.get(t, 0) + 1
    my_tags = {t.lower(): t for t in me.get("tags") or []}
    total = max(len(g["nodes"]), 2)
    related = []
    for n in g["nodes"]:
        if n["id"] in linked or n.get("status") != "done":
            continue
        shared = [t for t in n.get("tags") or [] if t.lower() in my_tags]
        if shared:
            score = sum(math.log(1 + total / df[t.lower()]) for t in shared)
            related.append((score, brief(n, tags=shared)))
    related.sort(key=lambda x: (-x[0], x[1]["id"]))
    return {"out": out, "back": back, "related": [r for _, r in related[:6]]}


# ---------- 채팅 ----------

def read_chat(nid: str) -> list[dict]:
    return _read_chat_file(note_dir(nid) / "chat.jsonl")


def _read_chat_file(p: Path) -> list[dict]:
    """한 줄이 깨져 있어도(저장 중 서버가 꺼진 경우 등) 그 줄만 건너뛴다 — 노트 전체가 열리지 않는 일이 없도록."""
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            m = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(m, dict) and m.get("role") in ("user", "assistant") and isinstance(m.get("content"), str):
            out.append(m)
    return out


_chats: dict[str, object] = {}   # 노트별 답변 중인 claude 프로세스 (채팅 중단용, 뜨기 전에는 None)
_chat_stop: set[str] = set()


def stop_chat(nid: str) -> dict:
    with _lock:
        if nid not in _chats:
            return {"id": nid, "stopped": False}
        _chat_stop.add(nid)
        proc = _chats.get(nid)
    if proc is not None:
        kill_tree(proc)
    return {"id": nid, "stopped": True}


def shutdown() -> None:
    """서버 종료 시: 처리 중인 작업과 답변 중인 채팅의 CLI 프로세스를 함께 끝낸다
    (남겨 두면 서버가 꺼진 뒤에도 백그라운드에서 돌며 구독 사용량을 쓴다).
    처리 중이던 작업은 meta에 running으로 남겨 두어 다음 시작 때 다시 처리된다."""
    _shutting_down.set()   # 프로세스를 끊어서 생긴 오류를 '실패'로 기록하지 않도록
    with _lock:
        procs = [_running["proc"], *_chats.values()]
    for proc in procs:
        if proc is not None:
            kill_tree(proc)


def chat_stream(nid: str, message: str, scope: str = "general"):
    """추출본을 근거로 답한다. scope: "source"=원문만, "general"=원문에 없으면 일반 지식으로 구분해 보충.
    {"delta": 조각} … {"done": True, "content": 전체 답변}을 내보낸다."""
    if scope not in CHAT_SCOPES:
        raise UserError(f"알 수 없는 답변 범위: {scope}")
    d = note_dir(nid)
    extract = read_text(nid, "extract.md")
    if not extract:
        raise RuntimeError("아직 추출본이 없습니다. 분석이 끝난 뒤 질문해 주세요.")
    prompt = (
        _inside("source", extract) + "\n\n"
        + _history_block(read_chat(nid))
        + _inside("question", message) + "\n"
    )
    system = _prompt("chat_system.md") + "\n\n" + _prompt(CHAT_SCOPES[scope])
    if read_meta(nid).get("kind") == "bundle":
        system += "\n\n" + _prompt("chat_bundle.md")
    answer = yield from _stream_answer(nid, d, prompt, system, "이 노트에서 이미 답변을 작성하고 있습니다.")
    _append_chat(d / "chat.jsonl", message, answer)
    yield {"done": True, "content": answer}


def _history_block(chat: list[dict]) -> str:
    history = chat[-config.CHAT_HISTORY_TURNS * 2:]
    hist_txt = "\n\n".join(
        f"[{'사용자' if m['role'] == 'user' else '어시스턴트'}]\n{m['content']}" for m in history
    )
    return _inside("history", hist_txt) + "\n\n" if hist_txt else ""


def _append_chat(path: Path, message: str, answer: str, **extra) -> None:
    with _lock, path.open("a", encoding="utf-8") as f:
        for role, content, more in (("user", message, {}), ("assistant", answer, extra)):
            f.write(json.dumps({"role": role, "content": content, "at": _now(), **more}, ensure_ascii=False) + "\n")


def _stream_answer(key: str, cwd: Path, prompt: str, system: str, busy_msg: str):
    """claude 답변 조각({"delta"})을 흘려보내고, 다 받은 전체 답변을 return 한다 (yield from으로 받음).
    key 하나에 답변은 한 번에 하나만 — stop_chat(key)로 중단한다."""
    with _lock:   # 같은 대화에서 답변을 두 개 동시에 만들지 않는다 (자리만 먼저 잡아 둠)
        if key in _chats:
            raise RuntimeError(busy_msg)
        _chats[key] = None
    answer = None

    def on_start(proc) -> None:
        if proc is None:
            return
        with _lock:
            _chats[key] = proc
            stop = key in _chat_stop   # 프로세스가 뜨기 전에 중단을 눌렀으면 바로 종료
        if stop:
            kill_tree(proc)

    try:
        for ev in stream_claude(prompt, cwd=cwd, system=system, timeout=config.CLAUDE_TIMEOUT, on_start=on_start):
            if "delta" in ev:
                yield ev
            else:
                answer = ev["result"]
    finally:
        with _lock:
            _chats.pop(key, None)
            _chat_stop.discard(key)
    return answer


# ---------- 그래프 채팅 (노트 전체에 대한 질문) ----------
# 질문과 관련 있어 보이는 노트를 골라(검색 + 그래프 연결) 그 요약·메모·추출본을 근거로 답한다.
# 한국어는 조사가 붙어 단어가 달라지므로("영상을"/"영상에서") 한글은 두 글자씩 잘라 비교한다.

GRAPH_CHAT = "graph"   # _chats 키 (노트 id 형식과 겹치지 않음)
_WORD_RE = re.compile(r"[0-9a-z]+|[가-힣]+")


def _graph_chat_path() -> Path:
    return config.NOTES_DIR / "_graph_chat.jsonl"


def read_graph_chat() -> list[dict]:
    return _read_chat_file(_graph_chat_path())


def clear_graph_chat() -> dict:
    for _ in range(30):
        with _lock:
            if GRAPH_CHAT not in _chats:
                _graph_chat_path().unlink(missing_ok=True)
                return {"cleared": True}
            stopping = GRAPH_CHAT in _chat_stop
        if not stopping:
            break
        time.sleep(0.1)   # 방금 중단한 답변이 정리되는 동안 잠깐 기다린다
    raise NotCancellable("답변을 작성하는 중에는 대화를 지울 수 없습니다")


def _terms(text: str) -> list[str]:
    """영문·숫자는 단어 그대로, 한글은 두 글자씩. 한 글자짜리는 버린다 ('팁'·'돈'은 '팁을'과도 안 맞아 잡음만 됨)."""
    out = []
    for w in _WORD_RE.findall(text.lower()):
        if len(w) < 2:
            continue
        if "가" <= w[0] <= "힣":
            out += [w[i:i + 2] for i in range(len(w) - 1)]
        else:
            out.append(w)
    return out


def _bm25(q: set[str], texts: list[str]) -> list[float]:
    """BM25. 모든 노트에 나오는 말(예: AI 노트만 모았을 때의 'AI')도 조금은 점수가 되도록 idf 하한을 둔다."""
    tfs, lens = [], []
    for text in texts:
        terms = _terms(text)
        tf: dict[str, int] = {}
        for t in terms:
            if t in q:
                tf[t] = tf.get(t, 0) + 1
        tfs.append(tf)
        lens.append(len(terms))
    n, avg = len(texts), (sum(lens) / len(lens)) or 1.0
    df = {t: sum(1 for tf in tfs if t in tf) for t in q}
    k1, b = 1.2, 0.75
    return [sum(max(0.2, math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))) * f * (k1 + 1)
                / (f + k1 * (1 - b + b * length / avg)) for t, f in tf.items())
            for tf, length in zip(tfs, lens)]


def _rank_notes(query: str, docs: list[dict], graph: dict) -> list[tuple[float, dict]]:
    """(제목·태그·내 메모 점수 × 2) + 본문(요약·추출본) 점수 + 그래프 보너스.
    둘을 따로 세는 이유: 긴 영상 추출본은 흔한 말이 수백 번 나와 제목에 담긴 주제를 묻어 버린다.
    그래프 보너스: 메모 링크·묶음으로 이어진 노트가 높은 점수를 받으면 조금 따라 올라간다.
    docs: {"meta", "summary", "memo", "extract"}. 점수가 0인 노트는 빼고 높은 순으로."""
    q = set(_terms(query))
    if not q or not docs:
        return []
    head = _bm25(q, [f"{d['meta'].get('title') or ''}\n{' '.join(d['meta'].get('tags') or [])}\n{d['memo']}"
                     for d in docs])
    body = _bm25(q, [f"{d['summary']}\n{d['extract']}" for d in docs])
    scores = {d["meta"]["id"]: 2 * h + c for d, h, c in zip(docs, head, body)}
    bonus: dict[str, float] = {}
    for link in graph["links"]:
        a, c = link["source"], link["target"]
        if a in scores and c in scores:
            bonus[c] = max(bonus.get(c, 0.0), 0.3 * scores[a])
            bonus[a] = max(bonus.get(a, 0.0), 0.3 * scores[c])
    ranked = [(scores[d["meta"]["id"]] + bonus.get(d["meta"]["id"], 0.0), d) for d in docs]
    ranked = [r for r in ranked if r[0] > 0]
    ranked.sort(key=lambda r: -r[0])
    return ranked


def _graph_docs() -> list[dict]:
    """질문에 쓸 수 있는 노트 (요약이나 추출본이 있는 것)."""
    docs = []
    for m in list_notes():
        summary, extract = read_text(m["id"], "summary.md") or "", read_text(m["id"], "extract.md") or ""
        if summary or extract:
            docs.append({"meta": m, "summary": summary, "extract": extract,
                         "memo": read_text(m["id"], "memo.md") or ""})
    return docs


def _graph_context(query: str) -> tuple[str, list[dict]]:
    """(Claude에게 보낼 노트 묶음 글, 고른 노트 [{id, title}])"""
    docs, graph = _graph_docs(), link_graph()
    if not docs:
        raise UserError("아직 분석이 끝난 노트가 없습니다.")
    ranked = _rank_notes(query, docs, graph)
    chosen = [d for s, d in ranked if s >= ranked[0][0] * 0.3][:config.GRAPH_CHAT_NOTES] if ranked else []
    titles = {n["id"]: n["title"] for n in graph["nodes"]}
    budget = config.GRAPH_CHAT_MAX_CHARS - sum(len(d["summary"]) + len(d["memo"]) for d in chosen)
    sections = []
    for d in chosen:
        m = d["meta"]
        links = note_links(m["id"], graph)
        linked = ", ".join(f"[[{x['id']}|{titles.get(x['id'], '')}]]" for x in links["out"] + links["back"])
        tags = " ".join("#" + t for t in m.get("tags") or [])
        origin = m.get("url") or m.get("source")
        head = [f"## [[{m['id']}|{m['title']}]]",
                f"- 종류: {m.get('kind')} · 등록: {m['created_at'][:10]}" + (f" · 출처: {origin}" if origin else ""),
                *([f"- 태그: {tags}"] if tags else []),
                *([f"- 연결된 노트: {linked}"] if linked else [])]
        body = [f"### 요약\n{d['summary'].strip()}" if d["summary"] else "",
                f"### 내 메모\n{d['memo'].strip()}" if d["memo"].strip() else ""]
        # 남는 글자 수만큼 순위 높은 노트부터 원문 추출본도 넣는다 (1위 노트는 잘라서라도 넣음)
        extract = d["extract"].strip()
        if extract and (len(extract) <= budget or (d is chosen[0] and budget > 3000)):
            cut = extract[:max(budget, 0)]
            budget -= len(cut)
            body.append(f"### 원문 추출본\n{cut}" + ("\n…(이하 생략)" if len(cut) < len(extract) else ""))
        sections.append("\n".join(head) + "\n\n" + "\n\n".join(p for p in body if p))
    catalog = "\n".join(
        f"- [[{d['meta']['id']}|{d['meta']['title']}]]"
        + "".join(f" #{t}" for t in d["meta"].get("tags") or []) for d in docs[:300])
    notes = "\n\n---\n\n".join(sections) or "(질문과 관련된 노트를 찾지 못했다)"
    text = _inside("catalog", catalog) + "\n\n" + _inside("notes", notes)
    return text, [{"id": d["meta"]["id"], "title": d["meta"]["title"]} for d in chosen]


def graph_chat_stream(message: str, scope: str = "general"):
    """노트 전체를 대상으로 답한다. {"sources": [...]} → {"delta"} … → {"done", "content", "sources"}"""
    if scope not in CHAT_SCOPES:
        raise UserError(f"알 수 없는 답변 범위: {scope}")
    chat = read_graph_chat()
    # 이어지는 질문("그거 더 자세히")도 찾을 수 있게 바로 앞 질문을 함께 검색한다
    prev = next((m["content"] for m in reversed(chat) if m["role"] == "user"), "")
    context, sources = _graph_context(f"{message}\n{prev}")
    yield {"sources": sources}
    prompt = context + "\n\n" + _history_block(chat) + _inside("question", message) + "\n"
    system = _prompt("graph_chat.md") + "\n\n" + _prompt(CHAT_SCOPES[scope])
    config.NOTES_DIR.mkdir(parents=True, exist_ok=True)
    answer = yield from _stream_answer(GRAPH_CHAT, config.NOTES_DIR, prompt, system,
                                       "이미 노트 전체에 대한 답변을 작성하고 있습니다.")
    _append_chat(_graph_chat_path(), message, answer, sources=sources)
    yield {"done": True, "content": answer, "sources": sources}
