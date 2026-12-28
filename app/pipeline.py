"""노트 저장소 + 순차 작업 큐(수집 → 추출 → 정리) + 채팅·검색·묶음 노트."""
import base64
import binascii
import hashlib
import ipaddress
import json
import logging
import math
import os
import queue
import re
import shutil
import socket
import sys
import threading
import time
import traceback
import unicodedata
import urllib.request
import uuid
from collections import Counter
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, urlencode, urljoin, urlparse

from . import config
from .clis import _run, kill_tree, run_agy, run_claude, stream_claude
from .redact import redact_text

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
TAG_REUSE_MAX = 120   # 요약할 때 함께 보낼 기존 태그 수 (많이 쓰인 것부터)
TAG_REUSE_INSTRUCTION = (
    "\n\n<existing_tags>는 다른 노트에 이미 붙어 있는 태그다(많이 쓰인 순). 이 콘텐츠의 주제에 맞는 태그가 있으면 "
    "표기(대소문자·띄어쓰기)를 그대로 재사용하고, 맞는 것이 없을 때만 새 태그를 만든다. 뜻이 같은데 표기만 다른 태그"
    "(예: `AI 에이전트`와 `에이전트`, `프롬프트 엔지니어링`과 `프롬프트`)를 새로 만들지 않는다. "
    "맞추려고 내용과 관계없는 태그를 고르지는 않는다."
)

# 단계 이름 (화면은 meta.steps / meta.stage를 그대로 그린다)
WAIT, DONE, FAILED, LIMIT = "대기 중", "완료", "실패", "사용량 한도 대기"
YT_BLOCKED = "YouTube 차단 대기"
NET_DROPPED = "연결 끊김 대기"
DOWNLOAD, VIDEO = "영상 다운로드 중", "영상 분석 중 (Gemini)"
EXTRAS = "설명·댓글 가져오는 중"
ARTICLE, IMAGE = "본문 추출 중", "이미지 분석 중 (Gemini)"
PDF_TEXT, PDF_OCR = "PDF 텍스트 추출 중", "PDF 분석 중 (Gemini)"
SUMMARIZE = "요약·정리 중 (Claude)"
_EXTRACT_STEPS = {"video": [DOWNLOAD, EXTRAS, VIDEO], "article": [ARTICLE], "pdf": [PDF_TEXT],
                  "image": [IMAGE], "text": [], "bundle": []}
_TEMP_GLOBS = ("video.*", "part*.mp4", "image.*", "captions*.txt", "*.part", "*.ytdl", "pdfpages.pdf")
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
        self.meta, self.swap = meta, swap_state(meta["id"])
        super().__init__({"pending": "이미 등록된 콘텐츠이며, '추출부터 다시' 결과를 맞추는 중입니다.",
                          "broken": "이미 등록된 콘텐츠이며, 원문과 요약을 다시 맞춰야 합니다 (노트를 열어 '추출부터 다시')."}.get(self.swap)
                         or ("이미 분석한 콘텐츠입니다." if meta["status"] == "done" else "이미 등록된 콘텐츠입니다."))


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


def _replace(src: Path, dst: Path, tries: int = 10) -> None:
    """os.replace + 재시도. Windows에서는 다른 쪽(채팅·목록 읽기, 바이러스 검사 등)이 파일을 잠깐 열고 있으면
    교체가 PermissionError로 실패한다. 점점 길게 기다리며 다시 해 본다 (모두 합쳐 약 2초)."""
    for i in range(tries):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(0.05 * (i + 1))


_path_locks: dict[str, threading.Lock] = {}
_path_locks_guard = threading.Lock()


def _path_lock(path: Path) -> threading.Lock:
    key = os.path.normcase(os.path.abspath(path))
    with _path_locks_guard:
        return _path_locks.setdefault(key, threading.Lock())


def _write_atomic(path: Path, text: str) -> None:
    """임시 파일에 쓴 뒤 교체 → 쓰는 도중 서버가 꺼져도 원래 파일이 깨지지 않는다.
    (그래서 읽기는 잠금 없이 해도 반쯤 쓴 파일을 읽지 않는다)
    임시 파일 이름은 매번 달라서, 같은 파일을 동시에 써도 서로의 임시 파일을 덮어쓰지 않는다.
    같은 파일의 교체는 한 번에 하나씩 한다 (Windows는 같은 파일을 동시에 교체하면 서로 실패시킨다)."""
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(text, encoding="utf-8")
    try:
        with _path_lock(path):
            _replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def read_meta(nid: str) -> dict:
    return _clean_meta(_load(note_dir(nid) / "meta.json"))


def update_meta(nid: str, **fields) -> dict:
    """읽고-고치고-쓰기는 _lock 안에서 한다 (동시 수정이 서로 덮어쓰지 않도록)."""
    path = note_dir(nid) / "meta.json"
    with _lock:
        meta = _load(path)
        if meta.get("title_locked") and "title_locked" not in fields:
            fields.pop("title", None)  # 사용자가 바꾼 제목은 처리 과정에서 덮어쓰지 않음
        if meta.get("tags_locked") and "tags_locked" not in fields:
            fields.pop("tags", None)   # 사용자가 고친 태그도 다시 요약할 때 덮어쓰지 않음
        meta.update(fields, updated_at=_now())
        _write_atomic(path, json.dumps(meta, ensure_ascii=False, indent=2))
        return _clean_meta(meta)


def _read_utf8(path: Path) -> str:
    """글 파일 읽기. 글자가 깨진 파일은 UnicodeDecodeError (전원이 꺼져 NUL로 채워진 파일도 깨진 것으로 본다)."""
    text = path.read_text(encoding="utf-8")
    if "\0" in text:
        raise UnicodeDecodeError("utf-8", b"\0", 0, 1, "NUL로 채워진 파일")
    return text


_text_cache: dict[Path, tuple[int, int, str]] = {}


def _read_cached(path: Path) -> str:
    """목록·검색·노트 전체 채팅용 읽기: 파일이 바뀌지 않았으면(수정 시각·크기 같음) 전에 읽은 글을 쓴다.
    원본은 계속 Markdown 파일이라, 다른 편집기로 고쳐도 다음 읽기 때 반영된다. 없으면 빈 글."""
    try:
        st = path.stat()
    except OSError:
        _text_cache.pop(path, None)
        return ""
    hit = _text_cache.get(path)
    if hit and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
        return hit[2]
    try:
        text = _read_utf8(path)
    except (OSError, UnicodeDecodeError):   # 글자 인코딩이 깨진 파일도 '없음'으로 (서버 전체가 멈추지 않게)
        return ""
    _text_cache[path] = (st.st_mtime_ns, st.st_size, text)
    return text


def read_strict(nid: str, name: str) -> str | None:
    """노트의 글 파일. 없으면 None, 글자가 깨졌으면 UnicodeDecodeError."""
    p = note_dir(nid) / name
    return _read_utf8(p) if p.exists() else None


def read_text(nid: str, name: str) -> str | None:
    """노트의 글 파일. 없으면 None. 글자가 깨져 읽을 수 없어도 None이다: 파일 하나 때문에 화면·리포트가 멈추지 않게
    '없음'으로 다루고, 화면은 damaged_files로 알린다."""
    try:
        return read_strict(nid, name)
    except UnicodeDecodeError:
        return None


def damaged_files(nid: str) -> list[str]:
    """요약·원문·메모 파일 중 있기는 한데 글자가 깨져 읽을 수 없는 것."""
    out = []
    for name in ("summary.md", "extract.md", "memo.md"):
        try:
            read_strict(nid, name)
        except UnicodeDecodeError:
            out.append(name)
        except OSError:   # 잠깐 잠긴 파일은 깨진 것이 아니다
            pass
    return out


def list_notes() -> list[dict]:
    if not config.NOTES_DIR.exists():
        return []
    out = []
    for d in sorted(config.NOTES_DIR.iterdir(), reverse=True):
        if not NOTE_ID_RE.match(d.name):
            continue
        # 파일이 그대로면 다시 읽지 않음. 없으면 빈 글이 온다 (exists()로 따로 확인하면 노트마다 파일 확인이 한 번 더 든다)
        text = _read_cached(d / "meta.json")
        if not text:
            continue
        try:
            meta = json.loads(text)
        except ValueError:
            continue  # 손상된 노트는 건너뜀 (Obsidian 내보내기는 note_dir_ids와 견줘 그 노트의 파일을 지킨다)
        if _meta_ok(meta, d.name):
            out.append(_clean_meta(meta))
    return out


_STATUSES = ("queued", "running", "waiting", "done", "error", "cancelled")


def _meta_ok(meta, nid: str) -> bool:
    """노트 정보로 쓸 수 있는지: 내용이 깨졌거나 필수 항목(id·종류·상태)이 이상한 노트 하나 때문에 목록·검색·
    그래프가 통째로 오류가 나거나 서버가 켜지지 않는 일이 없도록, 이런 노트는 목록에서 빼 둔다
    (파일은 그대로 두니 고치면 다시 보인다. 화면은 broken_notes로 알린다)."""
    if not isinstance(meta, dict) or meta.get("id") != nid:
        return False
    kind, status = meta.get("kind"), meta.get("status")
    # [] 나 {} 처럼 글자가 아닌 값은 'in'으로 견주면 오류가 난다 (TypeError: unhashable)
    return isinstance(kind, str) and isinstance(status, str) and status in _STATUSES and kind in _PROCESSORS


_TEXT_FIELDS = ("title", "url", "source", "channel", "created_at", "updated_at", "summarized_at", "reextracted_at",
                "preset", "error", "stage", "stage_detail", "stage_started_at", "deleted_at",
                "extras_error", "comments_error", "extras_at", "original")
_DATE_FIELDS = ("created_at", "updated_at", "summarized_at", "reextracted_at", "deleted_at")


_TZ_TAIL = re.compile(r"\d(?:Z|[+-]\d\d:?\d\d)$")


def _local_time(iso) -> datetime | None:
    """시각 글자 → 이 PC 시각 (시간대 없이). 시각이 아니면 None."""
    try:
        t = datetime.fromisoformat(iso)
        return t.astimezone().replace(tzinfo=None) if t.tzinfo else t
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def _clean_meta(meta: dict) -> dict:
    """선택 항목이 깨졌으면(태그가 숫자, 주소가 숫자, 링크에 주소가 없음 등) 그 항목만 없는 것으로 본다.
    노트는 그대로 보여 주고, 파일은 고치지 않는다 (다음에 앱이 그 항목을 쓸 때 올바른 값으로 바뀐다)."""
    if not isinstance(meta, dict):
        return meta
    for k in _TEXT_FIELDS:
        if k in meta and meta[k] is not None and not isinstance(meta[k], str):
            meta[k] = None
    if meta.get("title") is None:
        meta["title"] = str(meta.get("id") or "")
    for k in _DATE_FIELDS:   # 시간대가 붙은 시각(…+09:00, …Z)은 앱이 쓰는 이 PC 시각으로 (안 그러면 서로 견줄 때 오류)
        if meta.get(k) and _TZ_TAIL.search(meta[k]):
            t = _local_time(meta[k])
            meta[k] = t.isoformat(timespec="seconds") if t else meta[k]
    for k in RETRY_COUNTERS:   # 자동 재시도 횟수가 깨졌으면 처음부터 센다
        v = meta.get(k)
        if v is not None and (type(v) is not int or v < 0):
            meta[k] = 0
    if "retry_log" in meta:
        v = meta["retry_log"]
        meta["retry_log"] = [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []
    if "next_extras" in meta and not isinstance(meta["next_extras"], dict):
        meta["next_extras"] = None
    for k in ("tags", "note_ids", "steps", "left_out"):
        v = meta.get(k)
        if k in meta and not (isinstance(v, list) and all(isinstance(x, str) for x in v)):
            meta[k] = [x for x in v if isinstance(x, str)] if isinstance(v, list) else []
    if "extra_links" in meta:
        v = meta["extra_links"]
        meta["extra_links"] = [x for x in v if isinstance(x, dict) and isinstance(x.get("url"), str)] \
            if isinstance(v, list) else []
    if meta.get("retry_at") is not None:
        try:
            _ts(meta["retry_at"])
        except (TypeError, ValueError, AttributeError, OSError, OverflowError):
            meta["retry_at"] = "2000-01-01T00:00:00"   # 깨진 재시도 시각 → 바로 다시 시도
    if "duration" in meta and not isinstance(meta["duration"], (int, float)):
        meta["duration"] = None
    return meta


def broken_notes() -> list[str]:
    """노트 폴더는 있는데 노트 정보가 깨져 목록에서 뺀 노트 (화면이 알리고 폴더 이름을 보여 준다).
    막 만들어지는 중이라 아직 노트 정보가 없는 폴더는 뺀다."""
    listed = {m["id"] for m in list_notes()}
    return sorted(nid for nid in note_dir_ids() - listed if (config.NOTES_DIR / nid / "meta.json").exists())


def note_dir_ids() -> set[str]:
    """노트 폴더가 있는 노트 id. list_notes는 노트 정보(meta.json)를 못 읽은 노트를 건너뛰므로,
    '목록에 없음'을 '지운 노트'로 보면 안 되는 곳(Obsidian 내보내기)은 이것과 목록을 견준다."""
    if not config.NOTES_DIR.exists():
        return set()
    return {d.name for d in config.NOTES_DIR.iterdir() if NOTE_ID_RE.match(d.name) and d.is_dir()}


def queue_position(nid: str) -> int | None:
    with _lock:
        return _pending.index(nid) + 1 if nid in _pending else None


# ---------- URL 정규화·중복 확인 ----------

_TRACKING = re.compile(r"^(utm_\w+|si|fbclid|gclid|igshid|xmt|ref_src|ref_url|mc_cid|mc_eid|feature)$", re.I)


def youtube_id(url) -> str | None:
    if not isinstance(url, str):   # 노트 정보의 주소가 비었거나 깨졌으면 (화면은 영상 미리보기만 뺀다)
        return None
    try:
        u = urlparse(url)
    except ValueError:             # http://[::1 처럼 해석할 수 없는 주소
        return None
    host = u.netloc.lower()
    for prefix in ("www.", "m.", "music."):
        host = host.removeprefix(prefix)
    if host == "youtu.be":
        return u.path.strip("/").split("/")[0] or None
    if host == "youtube.com" or host.endswith(".youtube.com"):
        if u.path == "/watch":
            return (parse_qs(u.query).get("v") or [None])[0]
        m = re.match(r"^/(shorts|live|embed|v)/([\w-]{6,})", u.path)
        if m:
            return m.group(2)
    return None


def is_shorts(url) -> bool:
    return youtube_id(url) is not None and urlparse(url).path.startswith("/shorts/")


def canonical_key(url: str) -> str:
    try:
        vid = youtube_id(url)
        u = urlparse(url)
    except ValueError:   # 'http://[::1'처럼 해석할 수 없는 주소 (영상 설명 속 링크 등): 그대로 비교
        return url.strip()
    if vid:
        return f"yt:{vid}"
    q = sorted((k, v) for k, v in parse_qsl(u.query, keep_blank_values=True) if not _TRACKING.match(k))
    host = u.netloc.lower().removeprefix("www.")
    return f"{host}{u.path.rstrip('/') or '/'}" + (f"?{urlencode(q)}" if q else "")


def _url_rank(meta: dict) -> int:
    """완료 2 > 대기·처리 중·한도 대기 1 > 실패 0. '추출부터 다시' 결과를 맞추지 못한 노트는 완료로 치지 않는다."""
    if meta["status"] == "error":
        return 0
    return 2 if meta["status"] == "done" and not swap_state(meta["id"]) else 1


def _notes_by_url(metas: list[dict], include_errors: bool = False) -> dict[str, dict]:
    """같은 URL이면 완료 > 대기·처리 중 > 실패 순으로 고르고, 같은 순위 안에서는 목록 순서(최신 먼저)를 따른다.
    중복 등록 확인·영상 설명 링크·그래프가 모두 이 규칙을 쓴다 (실패한 중복 노트로 연결되지 않도록)."""
    by_url = {}
    for meta in metas:
        if not meta.get("url") or (meta["status"] == "error" and not include_errors):
            continue
        key = canonical_key(meta["url"])
        existing = by_url.get(key)
        if existing is None or _url_rank(meta) > _url_rank(existing):
            by_url[key] = meta
    return by_url


def find_duplicate(url: str) -> dict | None:
    return _notes_by_url(list_notes()).get(canonical_key(url))


def completed_note_for(meta: dict, by_url: dict[str, dict] | None = None) -> dict | None:
    if meta["status"] != "error" or not meta.get("url"):
        return None
    match = find_duplicate(meta["url"]) if by_url is None else by_url.get(canonical_key(meta["url"]))
    if match and match["status"] == "done" and not swap_state(match["id"]):
        return {"id": match["id"], "title": _title_of(match)}
    return None


# ---------- 노트 생성 ----------

def _plan_steps(kind: str, has_extract: bool) -> list[str]:
    extract = [] if has_extract else [s for s in _EXTRACT_STEPS[kind] if s != EXTRAS or config.VIDEO_EXTRAS]
    return [WAIT] + extract + [SUMMARIZE, DONE]


def _new_note(kind: str, **fields) -> dict:
    config.NOTES_DIR.mkdir(parents=True, exist_ok=True)
    for _ in range(20):   # 같은 초에 여러 개를 만들면 뒤 4자리가 겹칠 수 있다 (URL 여러 개 한 번에 넣기)
        nid = f"{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:4]}"
        d = config.NOTES_DIR / nid
        try:
            d.mkdir()
            break
        except FileExistsError:
            continue
    else:
        raise RuntimeError("노트 폴더를 만들지 못했습니다 (이름 충돌)")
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


def create_url_note(url: str, *, video_height: int | None = None, force: bool = False, follow_original: bool = False) -> dict:
    """follow_original: 쇼츠면 요약이 끝난 뒤 원본·롱폼 영상도 찾아 새 노트로 넣는다 (_follow_original)."""
    is_video = youtube_id(url) is not None
    extra = {"video_height": video_height} if is_video and video_height else {}
    if follow_original and is_shorts(url):
        extra["follow_original"] = True
    with _lock:   # 두 탭에서 같은 주소를 동시에 등록해도 한 노트만 만든다.
        if not force:
            dup = find_duplicate(url)
            if dup:
                raise Duplicate(dup)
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
    filename = unicodedata.normalize("NFC", filename)   # Mac은 한글 파일 이름의 자모를 풀어 보내기도 한다 (그대로 두면 검색되지 않는다)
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
    """여러 노트를 묶은 노트. 원문은 만들 때 스냅숏으로 저장하고, 채팅도 이 묶음 원문을 근거로 한다.
    읽을 수 없는 노트가 있어도 나머지로 만들고, 뺀 노트와 이유를 left_out에 남겨 화면이 알린다.
    title의 {n}은 실제로 묶은 노트 수로 바꾼다 (고른 수가 아니라)."""
    p = PRESETS.get(preset)
    if not p or p["scope"] != "bundle":
        raise UserError("묶음 노트에 쓸 수 없는 요약 관점입니다")
    notes, left_out = [], []  # (meta, extract, summary) — 각 파일은 한 번만 읽는다
    for nid in note_ids:
        name, why = nid, None
        try:
            m = read_meta(nid)
            if not _meta_ok(m, nid):
                raise ValueError(nid)
            name = _title_of(m)
            swap, summary, extract = read_pair(nid)
            summary, extract = (summary or "").strip(), extract if (extract or "").strip() else ""
            if m["kind"] == "bundle":
                why = "묶음 노트"
            elif swap:   # 바꾸기가 덜 끝난 노트는 원문과 요약이 서로 다른 판일 수 있어 묶지 않는다
                why = "원문·요약을 맞춰야 함"
            elif not (summary or extract if p["use_summaries"] else extract):
                why = f"{'요약·원문' if p['use_summaries'] else '원문'}을 읽을 수 없음"
        except (KeyError, FileNotFoundError):
            continue  # 그사이 삭제된 노트
        except ValueError:   # JSON·글자 인코딩이 깨짐
            why = "노트 정보가 깨짐"
        except OSError:
            why = "다른 프로그램이 파일을 쓰는 중"
        if why:
            left_out.append(f"{name} ({why})")
        else:
            notes.append((m, extract, summary))
    if len(notes) < p["min_notes"]:
        raise UserError(f"묶을 수 있는 완료된 노트가 부족합니다 (최소 {p['min_notes']}개)"
                        + (f". 뺀 노트: {', '.join(left_out[:5])}" + (f" 외 {len(left_out) - 5}개" if len(left_out) > 5 else "")
                           if left_out else ""))
    use_extract = not p["use_summaries"] and sum(len(e) for _, e, _ in notes) <= config.BUNDLE_MAX_CHARS
    parts = []
    for i, (m, extract, summary) in enumerate(notes, 1):
        # 영상 설명란·댓글(강의 광고 등이 섞임)은 비교·리포트 원문에서 뺀다
        # 요약이 없는 노트는 원문으로 대신하되, 한 노트의 긴 원문이 리포트 전체를 넘치게 하지 않도록 줄인다
        body = strip_video_extras(extract) if use_extract else (summary or _fit(strip_video_extras(extract), BUNDLE_NOTE_CHARS))
        body = re.sub(r"^# .*\n", "", body, count=1).strip()
        parts.append(f"## [{i}] {_title_of(m)}\n\n- 출처: {m.get('url') or m.get('source') or ''}\n"
                     f"- 등록: {_day_of(m)}\n\n{body}")
    first = _title_of(notes[0][0])
    title = title.replace("{n}", str(len(notes))) \
        or f"{p['label']}: {first[:30]}" + (f" 외 {len(notes) - 1}개" if len(notes) > 1 else "")
    doc = (f"# {title}\n\n- 묶은 노트: {len(notes)}개 ({'각 노트의 원문 추출본' if use_extract else '각 노트의 요약본'})"
           "\n\n---\n\n" + "\n\n---\n\n".join(parts) + "\n")
    meta = _new_note("bundle", title=title, preset=preset, note_ids=[m["id"] for m, _, _ in notes],
                     source=f"노트 {len(notes)}개 묶음", source_file="source.md", left_out=left_out)
    _write_atomic(note_dir(meta["id"]) / "source.md", doc)
    enqueue(meta["id"])
    return meta


def create_weekly_report(days: int = 7) -> dict:
    since = datetime.now() - timedelta(days=days)
    # 등록일이 아니라 요약이 끝난 시각으로 고른다 (예전에 넣었다가 최근에 처리가 끝난 노트도 들어가도록).
    # summarized_at이 없는 예전 버전 노트는 등록일로 대신한다.
    metas = [m for m in list_notes()
             if m.get("status") == "done" and m.get("kind") != "bundle" and (_finished_at(m) or since) > since]
    if not metas:
        raise UserError(f"최근 {days}일 동안 완료된 노트가 없습니다")
    metas.reverse()  # 오래된 것부터
    # 읽을 수 없거나 맞추는 중인 노트는 create_bundle이 빼므로, 개수는 거기서 실제로 묶은 수로 적는다
    return create_bundle([m["id"] for m in metas], preset="weekly",
                         title=f"트렌드 리포트 ({since:%m/%d}~{datetime.now():%m/%d}, {{n}}개)")


BUNDLE_NOTE_CHARS = 20000   # 묶음에서 요약 대신 원문을 쓰는 노트 하나의 최대 글자 수


def _title_of(m: dict) -> str:
    """노트 정보의 제목이 깨져 빠진 노트(_clean_meta)는 id로 대신한다."""
    return m.get("title") or m["id"]


def _day_of(m: dict) -> str:
    return (m.get("created_at") or "")[:10] or "날짜 모름"


def _finished_at(m: dict) -> datetime | None:
    """요약이 끝난 시각 (예전 노트는 등록일). 둘 다 깨진 노트는 None."""
    return _local_time(m.get("summarized_at")) or _local_time(m.get("created_at"))


def _first_line(text: str, n: int) -> str:
    line = next((l.strip().lstrip("#").strip() for l in text.splitlines() if l.strip()), "")
    return line[:n] + ("…" if len(line) > n else "")


# ---------- 큐 조작 ----------

_worker_thread: threading.Thread | None = None


def _start_worker_thread() -> None:
    global _worker_thread
    _worker_thread = threading.Thread(target=_worker, daemon=True, name="deepdive-worker")
    _worker_thread.start()


def worker_alive() -> bool | None:
    """작업 처리기가 살아 있나 (서버 시작 전이면 None)."""
    return None if _worker_thread is None else _worker_thread.is_alive()


def enqueue(nid: str) -> bool:
    """이미 대기 중이거나 처리 중이면 다시 넣지 않는다 (더블클릭·스케줄러와 수동 재시도가 겹쳐도 한 번만 실행)."""
    with _lock:
        if nid in _pending or _running["nid"] == nid:
            return False
        _pending.append(nid)
        if worker_alive() is False:   # 혹시라도 처리기가 멈췄으면 다시 띄운다 (안 그러면 영영 대기)
            logging.getLogger(__name__).warning("작업 처리기가 멈춰 있어 다시 시작합니다")
            _start_worker_thread()
    _jobs.put(nid)
    return True


EXTRACT_NEXT = "extract.next.md"   # '추출부터 다시' 중의 새 추출본 (요약까지 성공하면 extract.md로 바뀜)
EXTRACT_PREV = "extract.prev.md"   # 새 추출본·요약으로 바꾸는 짧은 동안 이전 추출본을 두는 곳
SUMMARY_NEXT = "summary.next.md"   # 바꾸기 직전에 새 요약을 옆에 준비해 두는 곳
SWAP_MARK = "reextract.swap"       # 바꾸는 단계(바꾸는 중·되돌리는 중·정리 중)를 적어 둔다: 꺼졌다 켜지면 이어서 맞춘다
# 원문·요약을 바꾸는 동안(_swap_in_reextract 등)은 이 잠금을 잡는다. 한 노트의 요약과 원문을 함께 읽는 쪽
# (Obsidian 내보내기·노트 전체 채팅)도 이 잠금 안에서 표시 파일 확인과 두 파일 읽기를 한꺼번에 한다:
# 그렇지 않으면 요약을 읽고 원문을 읽는 사이에 바꾸기가 끝나 이전 요약과 새 원문이 짝지어진다.
swap_lock = threading.RLock()


def _holding_swap_lock(fn):
    def wrapped(*args, **kwargs):
        with swap_lock:
            return fn(*args, **kwargs)
    wrapped.__name__, wrapped.__doc__ = fn.__name__, fn.__doc__
    return wrapped


@_holding_swap_lock
def read_pair(nid: str) -> tuple[str | None, str | None, str | None]:
    """(바꾸기 상태, 요약, 원문)을 한꺼번에 읽는다: 읽는 사이에 바꾸기가 끝나 이전 원문과 새 요약이 섞이지 않게."""
    def content(name: str) -> str | None:
        text = read_text(nid, name)
        return text if text and text.strip() else None

    return swap_state(nid), content("summary.md"), content("extract.md")


def _extract_file(nid: str, meta: dict) -> Path:
    return note_dir(nid) / (EXTRACT_NEXT if meta.get("reextracting") else "extract.md")


def _usable(path: Path) -> bool:
    """읽을 수 있는 글 파일이 있는지 (글자가 깨진 파일은 없는 것과 같다)."""
    try:
        return bool(_read_utf8(path).strip())
    except (FileNotFoundError, UnicodeDecodeError):
        return False


def _drop_reextract(nid: str) -> dict:
    """끝내지 못한 '추출부터 다시'를 버린다 (이전 추출본·요약은 그대로).
    바꾸기가 덜 끝난 노트(표시 파일이 있음)는 건드리지 않는다: extract.next.md가 이미 준비된 새 추출본일 수 있고,
    _recover_reextract가 마저 맞출 때 '추출부터 다시 중'이라는 표시도 필요하다."""
    return _drop_next(note_dir(nid))


def _drop_next(d: Path) -> dict:
    if (d / SWAP_MARK).exists():
        return {}
    (d / EXTRACT_NEXT).unlink(missing_ok=True)
    return {"reextracting": None, "next_extras": None}


def retry(nid: str, **fields) -> dict:
    """다시 시도·다시 요약. 추출본이 있으면 요약 단계만 다시 한다."""
    meta = read_meta(nid)
    has_extract = _usable(_extract_file(nid, {**meta, **fields}))
    if not has_extract and not {**meta, **fields}.get("reextracting") and (note_dir(nid) / "summary.md").exists():
        # 요약은 있는데 원문이 없거나 깨짐: 새 원문을 옆에 만들어 새 요약과 함께 바꾼다 (요약이 실패해도 짝이 안 어긋나게)
        fields["reextracting"] = True
    steps = _plan_steps(meta["kind"], has_extract)
    if has_extract and fields.get("refresh_extras", meta.get("refresh_extras")):
        steps.insert(1, EXTRAS)   # 설명·댓글 가져오기가 남아 있으면 (실패 후 다시 시도 포함)
    meta = update_meta(nid, status="queued", stage=WAIT, error=None, retry_at=None, progress=None,
                       steps=steps, **fields)
    enqueue(nid)
    return meta


def resummarize(nid: str, preset: str) -> dict:
    p = PRESETS.get(preset)
    if not p:
        raise UserError("알 수 없는 요약 관점입니다")
    if p["scope"] == "bundle" and read_meta(nid).get("kind") != "bundle":
        raise UserError("이 요약 관점은 묶음 노트에서만 쓸 수 있습니다")
    if not _usable(note_dir(nid) / "extract.md"):
        raise UserError("추출본이 없거나 깨져 다시 요약할 수 없습니다. '추출부터 다시'를 눌러 주세요")
    return retry(nid, preset=preset, refresh_extras=None, **_drop_reextract(nid), **dict.fromkeys(RETRY_COUNTERS))


def refresh_video_extras(nid: str) -> dict:
    """이미 만든 영상 노트에 설명란·고정 댓글을 붙인다: 영상은 다시 받지 않고 글만 가져와
    추출본 끝의 해당 부분을 바꾼 뒤 다시 요약한다 (메모·채팅은 그대로).
    새 글을 붙인 추출본은 extract.next.md에 만들고 요약까지 성공했을 때 함께 바꾼다. 도중에 실패하면 이전 추출본·요약·
    링크가 그대로 남는다 (process 참고)."""
    meta = read_meta(nid)
    if meta.get("kind") != "video":
        raise UserError("유튜브 영상 노트에서만 쓸 수 있습니다")
    if not _usable(note_dir(nid) / "extract.md"):
        raise UserError("추출본이 아직 없거나 깨졌습니다. 처리가 끝난 뒤에 하거나, 깨졌으면 '추출부터 다시'를 눌러 주세요")
    return retry(nid, refresh_extras=True, **_drop_reextract(nid), **dict.fromkeys(RETRY_COUNTERS))


def reextract(nid: str, video_height: int | None = None) -> dict:
    """추출부터 다시: 원문 추출부터 새로 한다 (메모·채팅은 유지).
    추출이 잘못된 노트(예: Gemini가 파일을 못 읽은 채 저장된 경우, 저화질이라 화면 글자를 잘못 읽은 경우)를
    고칠 때 쓴다. video_height를 주면 영상을 그 화질로 다시 내려받는다.
    새 추출본은 extract.next.md에 만들고, 요약까지 성공했을 때 기존 추출본·요약과 바꾼다. 도중에 실패하면
    (예: 그사이 영상이 비공개로 바뀜) 기존 결과가 그대로 남는다."""
    meta = read_meta(nid)
    if meta.get("kind") == "bundle":
        raise UserError("묶음 노트는 추출 단계가 없습니다. '다시 요약'을 쓰세요")
    extra = {"video_height": video_height} if video_height and meta.get("kind") == "video" else {}
    d = note_dir(nid)
    # 표시 파일이 깨진 노트는 어느 쪽이 맞는지 모르니 아무것도 치우지 않는다: 이전 원문 백업과 깨진 표시를 그대로
    # 두고 새 원문·요약을 처음부터 만들어, 둘 다 나왔을 때만 바꾼다 (_overwrite_broken_pair). 도중에 실패하면
    # 계속 '맞추지 못했습니다'로 보인다.
    broken = swap_state(nid) == "broken"
    if not broken and (d / SWAP_MARK).exists():   # 지난번 바꾸기가 덜 끝났으면 먼저 마저 맞춘다 (새 요청과 섞이지 않게)
        try:
            _recover_reextract(d, meta)
        except OSError:
            raise UserError("지난번 '추출부터 다시'의 파일을 아직 정리하지 못했습니다. 잠시 뒤 다시 해 주세요") from None
    for f in [d / EXTRACT_NEXT, *d.glob("chunk-*.md")]:
        f.unlink(missing_ok=True)
    # 원문이 없어도 이전 요약이 남아 있으면 새 원문과 요약을 모두 준비한 뒤 교체한다.
    has_old = broken or (d / "extract.md").exists() or (d / "summary.md").exists()
    # 직접 시작한 새 추출이라 지난 작업의 자동 재시도 횟수는 처음부터 센다
    return retry(nid, reextracting=True if has_old else None, refresh_extras=None, next_extras=None, **extra,
                 **dict.fromkeys(RETRY_COUNTERS))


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
            _cleanup_temp(config.NOTES_DIR / meta["id"], wait=False)   # 그사이 휴지통으로 옮겨졌으면 할 일 없음


def _ever_processed(nid: str, d: Path) -> bool:
    """사용자가 남긴 것(메모·채팅)이나 중간 결과(구간 추출본)가 있거나 한 번이라도 완료된 노트는
    취소·중단해도 지우지 않는다."""
    return any((d / n).exists() for n in ("extract.md", "memo.md", "chat.jsonl")) \
        or any(d.glob("chunk-*.md")) or bool(read_meta(nid).get("summarized_at"))


def _remove_or_restore(nid: str, reason: str) -> dict:
    """취소·중단 후 정리: 요약이 있으면 완료로, 처리된 적이 있으면 실패로 되돌리고, 아무 결과가 없으면 삭제.
    직접 넣은 글·파일은 다시 받을 곳이 없으므로 취소하면 휴지통으로, 중단하면 실패로 남긴다."""
    d = note_dir(nid)
    _cleanup_temp(d)
    if (d / "summary.md").exists():
        return {**update_meta(nid, status="done", stage=DONE, error=None, retry_at=None, progress=None,
                              refresh_extras=None, **_drop_reextract(nid)), "deleted": False}
    if _ever_processed(nid, d):
        return {**update_meta(nid, status="error", stage=FAILED, error=reason, retry_at=None, progress=None),
                "deleted": False}
    if read_meta(nid).get("kind") in ("text", "pdf", "image"):   # 직접 넣은 글·파일은 여기에만 있을 수 있다: 휴지통에 남긴다
        with _lock:
            running = _running["nid"] == nid
        if not running:
            return delete_note(nid)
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


# ---------- 휴지통 ----------
# 삭제한 노트는 notes/_trash/<id>로 옮긴다 (목록·검색·그래프·노트 전체 채팅에서는 빠짐).
# 복구하면 그대로 돌아오고, TRASH_DAYS일이 지나면 서버를 켤 때 지운다.

def _trash_dir() -> Path:
    return config.NOTES_DIR / "_trash"


def _trashed_dir(nid: str) -> Path:
    if not NOTE_ID_RE.match(nid):
        raise KeyError(nid)
    d = _trash_dir() / nid
    if not d.is_dir():
        raise KeyError(nid)
    return d


def is_trashed(nid: str) -> bool:
    try:
        _trashed_dir(nid)
        return True
    except KeyError:
        return False


def _move_dir(src: Path, dst: Path) -> None:
    """폴더 옮기기. Windows에서는 안의 파일을 다른 프로그램이 잠깐 열고 있으면 실패하므로 몇 번 다시 해 본다."""
    for i in range(6):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if i == 5:
                raise NotCancellable("노트 파일을 다른 프로그램이 쓰고 있어 옮기지 못했습니다. 잠시 뒤 다시 해 주세요") from None
            time.sleep(0.3)


def delete_note(nid: str) -> dict:
    """노트를 휴지통으로 옮긴다 (되돌릴 수 있음)."""
    d = note_dir(nid)
    with _lock:
        if _running["nid"] == nid:
            raise NotCancellable("처리 중인 노트는 먼저 중단한 뒤 삭제하세요")
        if nid in _chats:
            raise NotCancellable("이 노트에서 답변을 작성하는 중입니다. 답변이 끝난 뒤(또는 중단한 뒤) 삭제하세요")
        # 대기열에서는 폴더를 옮긴 뒤에 뺀다. 먼저 빼면 옮기기가 실패했을 때(파일 잠금) 화면에는 '대기'로
        # 남는데 워커는 건너뛰어 영영 처리되지 않는다. _lock을 쥐고 있어 그사이 워커가 꺼내 가지도 못한다.
        _cleanup_temp(d, wait=False)   # 받아 둔 영상 같은 임시 파일은 옮기지 않고 지운다
        meta = _load(d / "meta.json")
        meta["deleted_at"] = _now()
        _write_atomic(d / "meta.json", json.dumps(meta, ensure_ascii=False, indent=2))
        _trash_dir().mkdir(parents=True, exist_ok=True)
        dst = _trash_dir() / nid
        if dst.exists():   # 같은 id가 휴지통에 남아 있을 일은 없지만, 있으면 오래된 쪽을 지운다
            shutil.rmtree(dst, ignore_errors=True)
        try:
            _move_dir(d, dst)
        except NotCancellable:
            meta.pop("deleted_at", None)
            _write_atomic(d / "meta.json", json.dumps(meta, ensure_ascii=False, indent=2))
            raise
        if nid in _pending:
            _pending.remove(nid)
    _memo_last.pop(nid, None)
    invalidate_graph()
    return {"id": nid, "deleted": True, "trashed": True}


def _trashed_meta(d: Path) -> tuple[dict, bool]:
    """(휴지통 노트의 정보, 되돌릴 수 있는지). 정보가 깨졌으면 폴더 이름으로 대신해 목록에는 보이고 지울 수 있게 한다.
    상태는 되돌릴 때 다시 정하므로 따지지 않는다."""
    try:
        meta = _load(d / "meta.json")
    except (OSError, ValueError):   # ValueError: JSON이나 글자 인코딩이 깨짐
        meta = None
    if isinstance(meta, dict) and _meta_ok({**meta, "status": "done"}, d.name):
        return meta, True
    title = meta.get("title") if isinstance(meta, dict) else None
    return {"id": d.name, "title": title if isinstance(title, str) and title else d.name, "kind": "text"}, False


def list_trash() -> list[dict]:
    out = []
    root = _trash_dir()
    if not root.is_dir():
        return out
    for d in root.iterdir():
        if not NOTE_ID_RE.match(d.name):
            continue
        meta, ok = _trashed_meta(d)
        m = _clean_meta(dict(meta))
        out.append({**{k: m.get(k) for k in ("id", "title", "kind", "preset", "tags", "url", "source",
                                            "created_at", "deleted_at", "status")}, "damaged": not ok})
    out.sort(key=lambda m: m.get("deleted_at") or "", reverse=True)
    return out


def restore_note(nid: str) -> dict:
    """휴지통에서 되돌린다. 삭제할 때 대기·처리 중이던 노트는 (다시 시도할 수 있게) 실패 상태로 돌린다.
    노트 정보를 휴지통 안에서 먼저 확인하고 고친 뒤 옮긴다. 옮긴 뒤에 하면 정보가 깨졌거나 저장에 실패했을 때
    휴지통에도 노트 목록에도 없는 노트가 된다."""
    src = _trashed_dir(nid)
    dst = config.NOTES_DIR / nid
    path = src / "meta.json"
    with _lock:
        if dst.exists():
            raise NotCancellable("같은 id의 노트가 이미 있어 되돌릴 수 없습니다")
        old, ok = _trashed_meta(src)
        if not ok:
            raise NotCancellable("노트 정보(meta.json)를 읽을 수 없어 되돌리지 않았습니다. 노트는 휴지통에 그대로 있고, "
                                 f"요약·원문·메모 파일은 notes/_trash/{nid} 폴더에서 볼 수 있습니다")
        meta = {**old, "deleted_at": None, "updated_at": _now()}
        try:
            if meta.get("status") not in ("done", "error"):
                done = (src / "summary.md").exists()
                meta.update(status="done" if done else "error", stage=DONE if done else FAILED, progress=None, retry_at=None,
                            **({} if done else {"error": "삭제되기 전에 끝나지 않은 작업입니다. '다시 시도'를 누르세요."}))
            if meta.get("reextracting"):
                meta.update(_drop_next(src))
            _write_atomic(path, json.dumps(meta, ensure_ascii=False, indent=2))
        except OSError:
            raise NotCancellable("노트 파일을 다른 프로그램이 쓰고 있어 되돌리지 못했습니다. 노트는 휴지통에 그대로 있습니다. "
                                 "잠시 뒤 다시 해 주세요") from None
        try:
            _move_dir(src, dst)
        except (NotCancellable, OSError):   # 휴지통에 남으므로 지운 시각을 되돌려 둔다 (보관 기간 계산에 쓰인다)
            meta["deleted_at"] = old.get("deleted_at")
            _write_atomic(path, json.dumps(meta, ensure_ascii=False, indent=2))
            raise
    invalidate_graph()
    return _clean_meta(meta)


def purge_note(nid: str) -> dict:
    """휴지통에서 완전히 지운다 (되돌릴 수 없음)."""
    d = _trashed_dir(nid)
    shutil.rmtree(d, ignore_errors=True)
    if d.exists():
        raise NotCancellable("파일을 다른 프로그램이 쓰고 있어 일부를 지우지 못했습니다. 잠시 뒤 다시 해 주세요")
    return {"id": nid, "purged": True}


def empty_trash(older_than_days: float | None = None) -> dict:
    """휴지통 비우기. older_than_days를 주면 그보다 오래전에 지운 노트만."""
    cutoff = datetime.now() - timedelta(days=older_than_days) if older_than_days is not None else None
    n = 0
    for m in list_trash():
        if cutoff is not None:
            at = _local_time(m.get("deleted_at"))
            if at is None or at > cutoff:   # 지운 시각을 모르면 자동으로는 지우지 않는다
                continue
        shutil.rmtree(_trash_dir() / m["id"], ignore_errors=True)
        n += 1
    return {"purged": n}


def rename_note(nid: str, title: str) -> dict:
    title = title.strip()
    if not title:
        raise UserError("제목을 입력하세요")
    meta = update_meta(nid, title=title[:200], title_locked=True)
    invalidate_graph()
    return meta



# ---------- 태그 직접 수정 ----------
TAG_MAX_LEN, TAG_MAX_COUNT = 30, 10


def _clean_tags(tags: list[str]) -> list[str]:
    """앞뒤 공백·#을 떼고, 대소문자만 다른 중복은 처음 것만 남긴다. 쉼표는 태그를 나누는 기호라 쓸 수 없다."""
    out: list[str] = []
    for t in tags:
        t = re.sub(r"\s+", " ", str(t).replace(",", " ").replace("，", " ")).strip().lstrip("#").strip()
        t = re.sub(r"\s*/\s*", "/", t).strip("/")
        if t and t.lower() not in {x.lower() for x in out}:
            out.append(t[:TAG_MAX_LEN])
    return out


def set_tags(nid: str, tags: list[str]) -> dict:
    """노트 하나의 태그를 사용자가 정한 대로 바꾼다. 이후 다시 요약해도 이 태그를 유지한다."""
    tags = _clean_tags(tags)
    if len(tags) > TAG_MAX_COUNT:
        raise UserError(f"태그는 {TAG_MAX_COUNT}개까지 붙일 수 있습니다")
    meta = update_meta(nid, tags=tags, tags_locked=True)
    invalidate_graph()
    return meta


def rename_tag(old: str, new: str) -> dict:
    """모든 노트에서 태그 이름을 바꾼다. 이미 있는 태그 이름이면 합쳐지고, new가 비면 태그를 뺀다.
    "AI"를 바꾸면 하위 태그 "AI/RAG"도 함께 바뀐다. 대소문자는 구분하지 않는다."""
    old = (_clean_tags([old]) or [""])[0]
    if not old:
        raise UserError("바꿀 태그를 고르세요")
    new_clean = _clean_tags([new])
    new = new_clean[0] if new_clean else ""
    low = old.lower()
    changed = 0
    for m in list_notes():
        tags = m.get("tags") or []
        out = []
        for t in tags:
            if t.lower() == low:
                t = new
            elif t.lower().startswith(low + "/"):
                t = f"{new}{t[len(old):]}" if new else ""
            if t:
                out.append(t)
        out = _clean_tags(out)
        if out != tags:
            try:   # 잠금 여부는 그대로 두고 태그만 바꾼다
                update_meta(m["id"], tags=out, tags_locked=bool(m.get("tags_locked")))
            except (OSError, KeyError, json.JSONDecodeError):
                continue   # 그 사이 삭제된 노트
            changed += 1
    invalidate_graph()
    return {"old": old, "new": new, "changed": changed}


def known_tags(exclude: str | None = None) -> list[str]:
    """다른 노트에 붙은 태그를 많이 쓰인 순으로. 대소문자만 다른 표기는 더 많이 쓰인 쪽 하나로 센다."""
    counts: Counter = Counter()
    spell: dict[str, Counter] = {}
    for m in list_notes():
        if m["id"] == exclude:
            continue
        for t in m.get("tags") or []:
            counts[t.lower()] += 1
            spell.setdefault(t.lower(), Counter())[t] += 1
    order = sorted(counts, key=lambda k: (-counts[k], k))
    return [spell[k].most_common(1)[0][0] for k in order]


def _tag_instruction(known: list[str]) -> str:
    if not known:
        return TAG_INSTRUCTION
    return (f"{TAG_INSTRUCTION}{TAG_REUSE_INSTRUCTION}\n"
            f"{_inside('existing_tags', ', '.join(known[:TAG_REUSE_MAX]))}")


def _match_known_tags(tags: list[str], known: list[str]) -> list[str]:
    """Claude가 기존 태그를 대소문자·띄어쓰기만 다르게 적었으면 기존 표기로 맞춘다 (mcp → MCP, 업무자동화 → 업무 자동화)."""
    norm = {re.sub(r"\s+", "", k).lower(): k for k in reversed(known)}   # 같은 키면 많이 쓰인 쪽이 남는다
    return _clean_tags([norm.get(re.sub(r"\s+", "", t).lower(), t) for t in tags])


KEEP_ORIGINAL_FILE = "_keep_original.md"   # 명령어·코드 등을 번역하지 않게 하는 공통 규칙
# 다른 프롬프트 뒤에 붙는 추가분이라 공통 규칙을 또 붙이지 않음
_ADDON_PROMPTS = {"chat_bundle.md", "chat_mode_source.md", "chat_mode_general.md", "_verify.md", "_video_extras.md", "_original.md"}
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


def _load_stats() -> dict[str, list[dict]]:
    """걸린 시간 기록. 파일이 깨졌으면 그 부분만 빼고 쓴다 (예상 시간용 기록 때문에 노트 처리가 실패하면 안 된다)."""
    try:
        stats = json.loads(_stats_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    def num(v) -> bool:
        try:
            return type(v) in (int, float) and v >= 0 and math.isfinite(v)
        except OverflowError:   # float으로 바꿀 수 없을 만큼 큰 정수
            return False

    return {k: [h for h in v if isinstance(h, dict) and num(h.get("elapsed")) and num(h.get("size"))]
            for k, v in stats.items() if isinstance(v, list)} if isinstance(stats, dict) else {}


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
    hist = _load_stats().get(kind, [])
    # 최근 5건의 (실제 / 기본 추정) 비율의 중앙값으로 보정
    ratios = sorted(h["elapsed"] / _default_expected(kind, h["size"]) for h in hist[-5:])
    if ratios:
        adjusted = base * ratios[len(ratios) // 2]
        if math.isfinite(adjusted):
            base = adjusted
    return max(10, round(base))


def _record_elapsed(kind: str, size: float, elapsed: float) -> None:
    with _lock:
        path, stats = _stats_path(), _load_stats()
        stats[kind] = (stats.get(kind, []) + [{"size": size, "elapsed": round(elapsed, 1)}])[-20:]
        _write_atomic(path, json.dumps(stats, indent=2))


def _timed(nid: str, stage: str, kind: str, size: float, fn, detail: str | None = None):
    """시간을 재는 CLI 단계: 예상 시간 표시 → fn(on_start=…) 실행(중단 가능) → 실제 시간 기록."""
    _set_stage(nid, stage, stage_detail=detail, progress="timed", stage_started_at=_now(),
               stage_expected_sec=_expected_sec(kind, size))
    t0 = time.monotonic()
    result = fn(on_start=_set_proc(nid))
    _check_abort(nid)
    try:
        _record_elapsed(kind, size, time.monotonic() - t0)
    except (OSError, ValueError, OverflowError) as exc:
        logging.getLogger(__name__).warning("소요 시간을 기록하지 못했습니다 (%s). 분석 결과는 유지합니다.", type(exc).__name__)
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


def _retry_sleep(n: int) -> float:
    """yt-dlp 다시 받기 전 대기(초): 3, 6, 9 … 최대 30 — 10번 다 해도 약 3분."""
    return min(3 * (n + 1), 30)


# YouTube는 영상 주소를 풀려면 JavaScript를 실행해야 한다 (yt-dlp 2025.11부터 외부 실행기 필요, 없으면 일부 형식이 빠지고
# 경고). 이 PC에 이미 있는 Node.js를 쓴다. 풀이 스크립트는 pip 패키지 yt-dlp-ejs(yt-dlp[default]에 포함)에서 읽고,
# GitHub에서 받아 오는 설정(remote_components)은 켜지 않는다. Node가 없으면 yt-dlp가 경고만 하고 전처럼 받는다.
_YTDLP_JS = {"js_runtimes": {"node": {}}}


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
        # 명령줄 yt-dlp는 끊기면 10번 다시 받지만, 라이브러리로 부르면 기본이 0번이라 한 번 끊기면 바로 실패한다.
        # 영상 서버 연결이 순간 끊기거나 거부되는 경우(WinError 10054·10061)가 있어 간격을 두고 다시 받는다.
        "retries": 10,
        "fragment_retries": 10,
        "retry_sleep_functions": {"http": _retry_sleep, "fragment": _retry_sleep},
        "socket_timeout": 30,
        **_YTDLP_JS,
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
        if _usable(checkpoint):   # 글자가 깨진 구간은 다시 추출한다
            bodies.append(_read_utf8(checkpoint))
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
    yt_text = ""   # 설명란·고정 댓글 (추출본 끝에 붙임)
    if config.VIDEO_EXTRAS:
        try:
            yt_text = _video_extras_part(nid, meta["url"], staged=bool(meta.get("reextracting")))
        except (Aborted, KeyError):
            raise
        except Exception as e:   # noqa: BLE001 — 설명·댓글을 못 읽어도 영상 분석은 계속한다
            yt_text, kept = _kept_extras(nid, meta) if meta.get("reextracting") else ("", None)
            update_meta(nid, extras_error=_brief_error(e), comments_error=None, next_extras=kept)
    elif meta.get("reextracting"):
        update_meta(nid, extras_error=None, comments_error=None, next_extras=None)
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
            + f"\n---\n\n{body}" + (f"\n\n{yt_text}" if yt_text else ""))


# ---------- 영상 설명란·고정 댓글 ----------
# 요즘 영상은 설명란·고정 댓글에 자료 링크·정정·프롬프트 전문 등을 많이 둔다. 영상 분석(Gemini)과 따로
# 유튜브에서 글을 그대로 가져와 추출본 끝에 붙인다 (모델을 거치지 않아 내용이 바뀌지 않고, 사용량도 들지 않는다).
# 글 속 링크는 meta.extra_links에 모아 두고, 화면에서 골라 노트로 만들 수 있게 한다.

EXTRAS_MARK = "<!-- deepdive:video-extras -->"   # 추출본에서 이 줄부터 끝까지가 설명·댓글 부분
_URL_RE = re.compile(r"https?://[A-Za-z0-9\-._~:/?#\[\]@!$&()*+,;=%]+")
_URL_TRAIL = ".,;:!?)]}*"
_LINK_LABEL_STRIP = " \t-–—:|·•>→▶►👉⬇️↓"
MAX_EXTRA_LINKS = 40


def _brief_error(e: Exception) -> str:
    return redact_text(re.sub(r"\x1b\[[0-9;]*m", "", f"{e}" or type(e).__name__).strip())[:300]


def _plain_md(text: str) -> str:
    """유튜브 글을 줄바꿈 그대로 보이게 Markdown으로 옮긴다. 줄 머리의 제목·목록·인용·구분선 기호는
    서식이 아니라 글자로 보이게 하고, 줄마다 강제 줄바꿈(끝 공백 2개)을 넣는다."""
    out = []
    for line in text.replace("\r\n", "\n").split("\n"):
        line = line.strip().replace("<", "&lt;")
        num = re.match(r"^\d{1,9}(?=[.)](\s|$))", line)
        if num:
            line = f"{num.group(0)}\\{line[num.end():]}"
        elif re.match(r"^(#|>|[-*+](\s|$)|[-=_*]{3,}|\||~~~|```)", line):
            line = "\\" + line
        out.append(f"{line}  " if line else "")
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


def _link_label(url: str, lines: list[str]) -> str:
    """주소만 나열된 링크의 이름: 글 속에서 그 주소의 경로(예: owner/repo)를 언급한 줄, 없으면 주소 자체."""
    u = urlparse(url)
    path = u.path.strip("/")
    if len(path) >= 4:
        hits = [l for l in lines if path.lower() in l.lower() and not _URL_RE.search(l)]
        # 챕터 줄(0:20 10위 android/skills)보다 설명이 붙은 줄을 먼저
        hit = next((l for l in hits if not re.match(r"^\s*(?:\d+:)?\d{1,2}:\d{2}\s", l)), hits[0] if hits else None)
        if hit:
            return " ".join(hit.split()).strip(_LINK_LABEL_STRIP)
    return (u.netloc.lower().removeprefix("www.") + ("/" + path if path else ""))


def _extract_links(blocks: list[tuple[str, str]]) -> list[dict]:
    """[(어디서, 글)] → [{url, text, src}] (같은 주소는 한 번만). text는 링크가 있는 줄에서 주소를 뺀 글.
    주소만 있는 줄이면 바로 윗줄 (설명란은 '강의 제목' 다음 줄에 주소만 두는 경우가 많다).
    단, 주소만 있는 줄이 이어지는 목록이면 윗줄은 '▶ 링크' 같은 머리글이라 쓰지 않는다."""
    links, seen = [], set()
    for src, text in blocks:
        lines = text.splitlines()
        parsed = []
        for line in lines:
            urls = [u.rstrip(_URL_TRAIL) for u in _URL_RE.findall(line)]
            parsed.append((urls, " ".join(_URL_RE.sub(" ", line).split()).strip(_LINK_LABEL_STRIP)))
        url_only = [bool(urls) and not label for urls, label in parsed]
        prev = ""
        for i, (urls, label) in enumerate(parsed):
            in_list = url_only[i] and ((i > 0 and url_only[i - 1]) or (i + 1 < len(parsed) and url_only[i + 1]))
            for u in urls:
                key = canonical_key(u)
                if len(u) > 12 and key not in seen:
                    seen.add(key)
                    name = label or (_link_label(u, lines) if in_list or not prev else prev)
                    links.append({"url": u, "text": name[:100], "src": src})
            if lines[i].strip() and not urls:
                prev = " ".join(lines[i].split()).strip(_LINK_LABEL_STRIP)
    return links[:MAX_EXTRA_LINKS]


RELATED = "관련 동영상"   # 쇼츠 화면 아래에 뜨는, 업로더가 고른 영상 하나 (설명란에는 없다)
_RELATED_RE = re.compile(r'"reelCarouselButtonViewModel":.{0,600}?"watchEndpoint":\{"videoId":"([\w-]{11})".{0,80}?'
                         r'"accessibilityText":("(?:[^"\\]|\\.)*")', re.S)


def _related_video(ydl, url: str) -> tuple[str, str] | None:
    """쇼츠의 '관련 동영상' 버튼 → (제목, 주소). 버튼이 없거나 화면을 읽지 못하면 None (설명·댓글은 그대로 쓴다)."""
    try:
        page = ydl.urlopen(f"https://www.youtube.com/shorts/{youtube_id(url)}").read().decode("utf-8", "replace")
        m = _RELATED_RE.search(page)
        return (json.loads(m.group(2)).strip(), f"https://www.youtube.com/watch?v={m.group(1)}") if m else None
    except Exception:   # noqa: BLE001
        return None


def _fetch_video_extras(url: str) -> dict:
    """{description, comments: [(구분, 작성자, 글)], comment_note, related}. 댓글은 인기순 위쪽에서
    고정 댓글과 채널 주인이 쓴 댓글(최대 3개)만 고른다. 댓글 읽기가 막혀도 설명은 가져온다."""
    import yt_dlp

    base = {"quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": True, "socket_timeout": 30, **_YTDLP_JS}
    n = str(max(1, config.VIDEO_COMMENTS))
    comment_opts = {"getcomments": True,
                    "extractor_args": {"youtube": {"comment_sort": ["top"], "max_comments": [n, n, "0", "0"]}}}
    note = None
    try:
        with yt_dlp.YoutubeDL({**base, **comment_opts}) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as e:   # noqa: BLE001
        note = _brief_error(e)
        with yt_dlp.YoutubeDL(base) as ydl:
            info = ydl.extract_info(url, download=False)
    related = None
    if is_shorts(url):
        with yt_dlp.YoutubeDL(base) as ydl:
            related = _related_video(ydl, url)
    top = [c for c in info.get("comments") or []
           if c.get("parent", "root") == "root" and (c.get("text") or "").strip()]
    picked = [("고정 댓글", c) for c in top if c.get("is_pinned")]
    picked += [("채널 주인 댓글", c) for c in top if c.get("author_is_uploader") and not c.get("is_pinned")][:3]
    return {"description": (info.get("description") or "").strip(),
            "comments": [(label, c.get("author") or "", c["text"].strip()) for label, c in picked],
            "comment_note": note, "related": related}


def _extras_section(ex: dict, fetched_at: str, old_comments: str = "") -> str:
    """추출본에 붙일 설명·댓글 부분. 댓글을 읽지 못했으면 전에 가져온 댓글(old_comments)을 그대로 이어 붙인다."""
    lines = [EXTRAS_MARK, "", "---", "", "## 📌 영상 설명·고정 댓글", "",
             "> 영상 화면·음성이 아니라 업로더가 유튜브 설명란·댓글에 적은 글을 그대로 옮긴 것이다 "
             f"({fetched_at[:16].replace('T', ' ')} 기준).", ""]
    if ex["description"]:
        lines += ["### 영상 설명", "", _plain_md(ex["description"][:8000]), ""]
    if ex.get("related"):
        lines += [f"### {RELATED} (쇼츠 화면의 버튼)", "", _plain_md("\n".join(ex["related"])), ""]
    for label, author, text in ex["comments"]:
        lines += [f"### {label} ({author.replace('<', '&lt;') or '작성자 미상'})", "", _plain_md(text[:4000]), ""]
    note = ex.get("comment_note")
    if not ex["description"] and not ex["comments"]:
        lines += ["설명란이 비어 있다." if note else "설명란이 비어 있고, 고정 댓글·채널 주인 댓글도 없다.", ""]
    if note:
        if old_comments:
            lines += [old_comments, ""]
        lines += [f"{_COMMENTS_UNREAD}{' 전에 가져온 댓글을 그대로 둔다' if old_comments else ''} ({note})", ""]
    return "\n".join(lines).rstrip() + "\n"


_COMMENTS_UNREAD = "- 참고: 댓글은 읽지 못했다."
_COMMENT_HEAD = re.compile(r"^### ((?:고정|채널 주인) 댓글) \(", re.M)   # 설명·댓글 글의 줄 머리 #은 \\#로 적히므로 헷갈리지 않는다


def _old_comments(nid: str, meta: dict) -> tuple[str, list[dict]]:
    """이전 추출본에 있는 고정·채널 주인 댓글 부분과 그 속의 링크. 어느 판인지 모르면(맞추기 중) 비운다."""
    part = "" if swap_state(nid) else (read_text(nid, "extract.md") or "").partition(EXTRAS_MARK)[2]
    head = _COMMENT_HEAD.search(part)
    if not head:
        return "", []
    text = part[head.start():].split(f"\n{_COMMENTS_UNREAD}")[0].split("\n- 참고: 댓글은 읽지 못했다 (")[0].rstrip()
    links = []
    for link in meta.get("extra_links") or []:
        at = text.find(link["url"])
        if link.get("src") not in ("설명", RELATED):
            links.append(link)
        elif at >= 0:   # 설명과 댓글에 다 있던 주소: 새 설명에서 빠졌어도 댓글에는 남아 있다
            links.append({**link, "src": [m for m in _COMMENT_HEAD.finditer(text) if m.start() < at][-1].group(1)})
    return text, links


def _video_extras_part(nid: str, url: str, staged: bool = False) -> str:
    """설명·댓글을 가져와 추출본에 붙일 부분을 만들고, 그 안의 링크를 meta에 기록한다.
    staged면 (이전 추출본이 있어 나중에 함께 바꾸는 작업) 링크를 next_extras에 두었다가 바꿀 때 옮긴다."""
    _set_stage(nid, EXTRAS)
    ex = _fetch_video_extras(url)
    _check_abort(nid)
    blocks = [("설명", ex["description"])] + ([(RELATED, "\n".join(ex["related"]))] if ex.get("related") else [])
    blocks += [(label, text) for label, _, text in ex["comments"]]
    at, links, kept = _now(), _extract_links(blocks), ""
    if ex.get("comment_note"):   # 댓글만 막힘: 설명은 새것으로, 댓글과 그 링크는 전에 가져온 것으로
        kept, old = _old_comments(nid, read_meta(nid))
        seen = {canonical_key(x["url"]) for x in links}
        links = (links + [x for x in old if canonical_key(x["url"]) not in seen])[:MAX_EXTRA_LINKS]
    found = {"extra_links": links, "extras_at": at}
    update_meta(nid, extras_error=None, comments_error=ex.get("comment_note"), **({"next_extras": found} if staged else found))
    invalidate_graph()   # 링크한 주소가 이미 노트로 있으면 그래프에 연결된다
    return _extras_section(ex, at, kept)


def _kept_extras(nid: str, meta: dict) -> tuple[str, dict | None]:
    """'추출부터 다시' 중 설명·댓글을 가져오지 못했을 때 새 추출본에 이어 붙일 (이전 추출본의 설명·댓글, 그 링크).
    유튜브가 잠깐 막은 것 때문에 전에 모아 둔 글과 링크가 사라지지 않게 한다. 이전 글이 없거나 어느 판인지 모르면 비운다."""
    _, mark, part = (read_text(nid, "extract.md") or "").partition(EXTRAS_MARK)
    if not part.strip() or swap_state(nid):
        return "", None
    return (mark + part).rstrip(), {"extra_links": meta.get("extra_links") or [], "extras_at": meta.get("extras_at")}


def strip_video_extras(extract: str) -> str:
    return extract.split(EXTRAS_MARK)[0].rstrip()


def extra_links(meta: dict, metas: list[dict] | None = None) -> list[dict]:
    """설명·댓글 속 링크 + 그 주소로 이미 만든 노트 (있으면 {id, title, status})."""
    links = meta.get("extra_links") or []
    if not links:
        return []
    by_key = _notes_by_url(metas or list_notes(), include_errors=True)
    out = []
    for l in links:
        m = by_key.get(canonical_key(l["url"]))
        out.append({**l, "note": {k: m.get(k) for k in ("id", "title", "status")} if m and m["id"] != meta["id"] else None})
    return out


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


_DIRECT_HINT = " 본문을 복사해 '글·파일'에 붙여 넣으면 분석할 수 있습니다."
_HTTP_REASONS = {
    401: "로그인이 필요한 페이지입니다 (HTTP 401).",
    403: "사이트가 자동 수집을 막고 있습니다 (HTTP 403, 봇 차단).",
    404: "페이지가 없습니다 (HTTP 404). 주소를 확인하세요.",
    410: "삭제된 페이지입니다 (HTTP 410).",
    429: "요청이 너무 많다고 사이트가 거부했습니다 (HTTP 429). 잠시 뒤 다시 시도하세요.",
}


_TRAFILATURA_CONFIG = None


def _trafilatura_config():
    """trafilatura 기본값은 HTTPS 인증서 검증에 실패하면 검증을 끄고 다시 받는다(INSECURE_SSL_FALLBACK).
    그러면 출처를 확인할 수 없는 응답이 정상 기사처럼 요약될 수 있어 끈다."""
    global _TRAFILATURA_CONFIG
    if _TRAFILATURA_CONFIG is None:
        from trafilatura.settings import use_config
        cfg = use_config()
        cfg.set("DEFAULT", "INSECURE_SSL_FALLBACK", "false")
        _TRAFILATURA_CONFIG = cfg
    return _TRAFILATURA_CONFIG


class _SSLFailure(logging.Handler):
    """trafilatura는 인증서 오류를 로그로만 남기고 None을 돌려준다. 그 로그를 보고 원인을 알아낸다."""

    def __init__(self, url: str):
        super().__init__(logging.ERROR)
        self.url, self.error = url, None

    def emit(self, record):
        if "INSECURE_SSL_FALLBACK" in str(record.msg) and record.args and record.args[0] == self.url:
            self.error = str(record.args[1]) if len(record.args) > 1 else "SSL"


def _fetch_page(url: str) -> str:
    """페이지 HTML을 가져온다. 실패하면 원인(주소 없음·차단·404·인증서 오류·연결 실패 등)을 구분해 알려 준다."""
    from trafilatura.downloads import fetch_response

    log = logging.getLogger("trafilatura.downloads")
    ssl_fail = _SSLFailure(url)
    log.addHandler(ssl_fail)
    try:
        r = fetch_response(url, decode=True, config=_trafilatura_config())
    finally:
        log.removeHandler(ssl_fail)
    if r is None and ssl_fail.error:
        raise RuntimeError("페이지를 가져오지 못함: 사이트의 보안 인증서를 확인할 수 없습니다 (HTTPS 인증서 오류). "
                           "가짜 사이트이거나 회사 네트워크가 연결을 가로채는 중일 수 있어, 확인되지 않은 내용은 요약하지 않습니다. "
                           "브라우저에서 열어 경고가 없는지 확인하고, 믿을 수 있는 내용이면 본문을 복사해 [글·파일]에 붙여 넣으세요."
                           f" ({ssl_fail.error[:160]})")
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


PDF_SPARSE_CHARS = 80   # 글자 층이 이보다 적은 쪽은 그림·스캔 위주로 보고 이미지로 다시 읽는다
_PAGE_HEAD_RE = re.compile(r"^##\s*\[p\.(\d+)\][^\n]*\n?", re.M)


def _split_pages(text: str) -> dict[int, str]:
    """Gemini 결과를 `## [p.N]` 머리글 기준으로 쪽별로 나눈다."""
    heads = list(_PAGE_HEAD_RE.finditer(text))
    return {int(m.group(1)): text[m.start():heads[i + 1].start() if i + 1 < len(heads) else len(text)].strip()
            for i, m in enumerate(heads)}


def _pages_txt(nums) -> str:
    return ", ".join(f"p.{i}" for i in nums)


def _process_pdf(nid: str, d: Path, meta: dict) -> str:
    from pypdf import PdfReader, PdfWriter

    _set_stage(nid, PDF_TEXT)
    src = d / meta["source_file"]
    reader = PdfReader(src)
    pages = [(i + 1, (p.extract_text() or "").strip()) for i, p in enumerate(reader.pages)]
    title = meta["title"]
    pdf_title = reader.metadata.title if reader.metadata and reader.metadata.title else ""
    if pdf_title and title == Path(meta["source"]).stem:  # 파일 이름 대신 문서 제목 사용
        title = update_meta(nid, title=pdf_title)["title"]
    head = f"# {title}\n\n- 출처: 직접 올린 PDF ({meta['source']}, {len(pages)}쪽)\n"
    sparse = [i for i, t in pages if len(t) < PDF_SPARSE_CHARS]

    def run_pdf(file: str, page_map: str, size: int) -> str:
        prompt = _prompt("extract_pdf.md").replace("{pdf_file}", file).replace("{page_map}", page_map)
        return _checked(_timed(nid, PDF_OCR, "pdf", size,
                               partial(run_agy, prompt, cwd=d, timeout=config.EXTRACT_TIMEOUT)), "PDF", file)

    def read_subset(nums: list[int], what: str) -> dict[int, str]:
        """원본에서 nums 쪽만 뽑아 Gemini로 읽는다. 결과는 원본 쪽 번호 기준."""
        part = d / "pdfpages.pdf"
        writer = PdfWriter()
        for i in nums:
            writer.add_page(reader.pages[i - 1])
        with open(part, "wb") as f:
            writer.write(f)
        page_map = (f"이 PDF는 원본 문서에서 {what} 쪽만 뽑은 것이다. 이 파일의 쪽과 원본 쪽 번호는 "
                    + ", ".join(f"{k}쪽 = 원본 p.{i}" for k, i in enumerate(nums, 1))
                    + "이다. 쪽 머리글은 반드시 **원본 쪽 번호**로 `## [p.원본쪽번호]`처럼 적어라. "
                    "빈 쪽이면 머리글 아래에 `(빈 쪽)`이라고만 적는다.\n")
        try:
            got = _split_pages(run_pdf(part.name, page_map, len(nums)))
        finally:
            _unlink_quietly(part)
        return {i: t for i, t in got.items() if i in nums}

    def fill_missing(got: dict[int, str], want: list[int]) -> tuple[list[int], list[int], str]:
        """결과에 없는 쪽만 한 번 더 읽는다 (문서 전체를 다시 읽지 않음). (다시 읽은 쪽, 끝내 없는 쪽, 실패 사유)."""
        missing = [i for i in want if i not in got]
        why = ""
        if missing:
            try:
                got.update(read_subset(missing, "앞선 분석 결과에서 빠진"))
            except (Aborted, KeyError):
                raise
            except Exception as e:   # noqa: BLE001 — 다시 읽기에 실패해도 읽은 쪽은 남기고 빠진 쪽을 표시한다
                why = _brief_error(e)[:120]
        return missing, [i for i in missing if i not in got], why

    def read_note(total: int, retried: list[int], still: list[int], why: str) -> str:
        """`총 30쪽 중 29쪽 판독 · p.17 다시 읽기` — 요약의 근거가 어디까지인지 알 수 있게 추출본에 남긴다."""
        out = f"총 {total}쪽 중 {total - len(still)}쪽 판독"
        if retried:
            out += f" · {_pages_txt(retried)} 다시 읽기"
        if still:
            out += f" · {_pages_txt(still)} 판독 못 함" + (f" (다시 읽기 실패: {why})" if why else "")
        return out

    def missing_page(i: int, t: str, why: str) -> str:
        return f"## [p.{i}]\n\n[판독 불가: {why}]" + (f"\n\n{t}" if t else "")

    # 글자가 거의 없는 쪽이 30% 이상(스캔본·그림 슬라이드)이면 문서 전체를 Gemini로 읽는다.
    # 결과의 쪽 머리글을 원본 쪽 번호와 대조해, 빠진 쪽은 그 쪽만 다시 읽는다 (예전에는 빠져도 성공 처리됐다)
    if sparse and len(sparse) >= max(1, 0.3 * len(pages)):
        _add_step(nid, PDF_OCR, after=PDF_TEXT)
        text = run_pdf(src.name, "", len(pages))
        heads = list(_PAGE_HEAD_RE.finditer(text))
        method = "- 추출 방식: Gemini 문서 분석 (텍스트 층이 없거나 그림 위주인 쪽이 많은 PDF)"
        if not heads:   # 쪽 머리글이 없으면 대조할 수 없다 → 그대로 두되 알린다
            return f"{head}{method} · 쪽 구분 없이 나와 빠진 쪽을 확인하지 못함\n\n---\n\n{text}\n"
        preamble = text[:heads[0].start()].strip()
        nums = [i for i, _ in pages]
        got = {i: t for i, t in _split_pages(text).items() if i in nums}
        retried, still, why = fill_missing(got, nums)
        body = [got[i] if i in got else missing_page(i, t, "문서 분석 결과에 이 쪽이 없음") for i, t in pages]
        return (f"{head}{method} · {read_note(len(pages), retried, still, why)}\n\n---\n\n"
                + (f"{preamble}\n\n" if preamble else "") + "\n\n".join(body) + "\n")

    # 그 밖에는 글자 층으로 읽고, 그림 위주인 쪽만 골라 Gemini로 읽는다.
    # (예전에는 이런 쪽이 30% 미만이면 그냥 건너뛰어, 도형·그림만 있는 쪽이 흔적 없이 빠졌다)
    ocr: dict[int, str] = {}
    note = ""
    if sparse:
        _add_step(nid, PDF_OCR, after=PDF_TEXT)
        try:
            ocr = read_subset(sparse, "글자 층이 없거나 거의 없는")
            retried, still, why = fill_missing(ocr, sparse)
            note = f", 그림 위주 {len(sparse)}쪽({_pages_txt(sparse)})은 Gemini로 분석" + \
                (f" — {read_note(len(sparse), retried, still, why)}" if retried else "")
        except (Aborted, KeyError):
            raise
        except Exception as e:   # noqa: BLE001 — 그림 쪽을 못 읽어도 글자 쪽은 남기고, 못 읽은 쪽을 표시한다
            note = f", 그림 위주 {len(sparse)}쪽({_pages_txt(sparse)})은 Gemini 분석 실패: {_brief_error(e)[:150]}"
    body = []
    for i, t in pages:
        if i in ocr:
            body.append(ocr[i])
        elif i in sparse:
            body.append(missing_page(i, t, "글자 층이 거의 없는 쪽이고 이미지 분석 결과도 없음"))
        else:
            body.append(f"## [p.{i}]\n\n{t}")
    return f"{head}- 추출 방식: PDF 텍스트 추출{note}\n\n---\n\n" + "\n\n".join(body) + "\n"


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


# ---------- 쇼츠의 원본·롱폼 따라가기 ----------

def _original_candidates(meta: dict) -> list[dict]:
    """쇼츠의 설명·댓글·관련 동영상 버튼에 있던 다른 유튜브 영상 (쇼츠는 뺀다). 넣을 때 고른 쇼츠만, 한 번만 찾는다."""
    if not meta.get("follow_original"):
        return []
    links = (meta.get("next_extras") or {}).get("extra_links") or meta.get("extra_links") or []
    own = youtube_id(meta["url"])
    return [l for l in links if youtube_id(l["url"]) not in (None, own) and not is_shorts(l["url"])]


def _split_original(text: str, links: list[dict]) -> tuple[str, dict | None]:
    """요약 끝의 `ORIGINAL: 번호` 줄을 떼어 내고 그 번호의 영상을 돌려준다 ('없음'이거나 줄이 없으면 None)."""
    if not links:   # 묻지 않았으면 요약을 건드리지 않는다
        return text, None
    line = re.compile(r"^[ \t*_`]*ORIGINAL[ \t*_`]*:(.*)$", re.M)
    found = line.findall(text)
    num = re.match(r"\W*(\d{1,3})", found[-1]) if found else None
    n = int(num.group(1)) if num else 0
    return line.sub("", text).rstrip(), links[n - 1] if 1 <= n <= len(links) else None


def _follow_original(nid: str, link: dict | None) -> None:
    """찾은 원본·롱폼을 새 노트로 넣는다 (이미 있으면 그 노트를 쓴다). 넣은 영상이 가리키는 영상은 더 따라가지 않는다."""
    meta = read_meta(nid)
    if not link and (meta.get("extras_error") or meta.get("comments_error")):
        return   # 설명이나 댓글을 읽지 못했다: '다시 가져오기'를 하면 그때 찾는다
    url = None
    if link:
        url = f"https://www.youtube.com/watch?v={youtube_id(link['url'])}"
        try:
            create_url_note(url, video_height=meta.get("video_height"))
        except Duplicate:
            pass
    update_meta(nid, follow_original=None, original=url)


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
    if swap_state(nid) == "broken":   # 깨진 표시는 '추출부터 다시'로만 새로 만든다 (다른 작업은 화면·API가 막는다)
        if not read_meta(nid).get("reextracting"):
            raise RuntimeError("'추출부터 다시' 결과를 맞추지 못한 노트입니다. '추출부터 다시'를 눌러 주세요")
    elif (d / SWAP_MARK).exists():   # 지난번 바꾸기가 덜 끝났으면 먼저 맞춘다 (마저 바꿨으면 이 작업도 끝)
        if _recover_reextract(d, read_meta(nid)):
            return
    meta = update_meta(nid, status="running", error=None, retry_at=None)
    extract_path = _extract_file(nid, meta)   # '추출부터 다시' 중이면 extract.next.md
    # 재시도·다시 요약 시 이미 추출본이 있으면 추출을 건너뛴다
    if _usable(extract_path):
        extract = _read_utf8(extract_path)
        if meta.get("refresh_extras") and meta["kind"] == "video":   # 기존 노트에 설명·댓글 붙이기
            try:
                part = _video_extras_part(nid, meta["url"], staged=True)
            except (Aborted, KeyError):
                raise
            except Exception as e:   # noqa: BLE001
                update_meta(nid, refresh_extras=None, extras_error=_brief_error(e), comments_error=None)
                raise RuntimeError(f"설명·댓글을 가져오지 못했습니다: {_brief_error(e)}") from e
            extract = f"{strip_video_extras(extract)}\n\n{part}"
            # '추출부터 다시'처럼 새 원문을 옆에 두고 요약까지 성공했을 때 함께 바꾼다. extract.md에 바로 쓰면
            # 요약이 실패했을 때 새 원문과 이전 요약이 짝지어진다. 여기서 끊기거나 기다리게 되면 요약부터 이어 한다
            extract_path = d / EXTRACT_NEXT
            _write_atomic(extract_path, extract)
            meta = update_meta(nid, refresh_extras=None, reextracting="extras")
    else:
        extract = _PROCESSORS[meta["kind"]](nid, d, meta)
        _check_abort(nid)
        _write_atomic(extract_path, extract)
        for f in d.glob("chunk-*.md"):   # 구간별 중간 결과는 합친 추출본이 저장되면 필요 없음
            _unlink_quietly(f)
    preset = meta.get("preset") or ("compare" if meta["kind"] == "bundle" else "default")
    # 요약 관점 지시 + 확인 필요(원문 안 모순·판독 의심 값) + 태그
    addon = f"{_prompt('_video_extras.md')}\n\n" if meta["kind"] == "video" and EXTRAS_MARK in extract else ""
    known = known_tags(exclude=nid)
    videos = _original_candidates(read_meta(nid))
    find = (f"\n\n{_prompt('_original.md')}\n\n" + _inside("videos", "\n".join(
        f"{i}. {l['text']} — {l['url']} ({l['src']})" for i, l in enumerate(videos, 1)))) if videos else ""
    prompt = (f"{_prompt(PRESETS[preset]['file'])}\n\n{addon}{_prompt('_verify.md')}{_tag_instruction(known)}{find}"
              f"\n\n{_inside('source', extract)}\n")
    answer, original = _split_original(_timed(nid, SUMMARIZE, "summarize", len(extract),
                                              partial(run_claude, prompt, cwd=d, timeout=config.CLAUDE_TIMEOUT)), videos)
    summary, tags = _split_tags(answer)
    if not summary.strip() or "\0" in summary:
        raise RuntimeError("AI 응답에 읽을 수 있는 요약 본문이 없습니다. 다시 시도해 주세요.")
    tags = _match_known_tags(tags, known)
    _check_abort(nid)
    done = {}
    swapped = extract_path.name == EXTRACT_NEXT
    if swapped and swap_state(nid) == "broken":
        _overwrite_broken_pair(d, extract_path, summary)
        done = _swap_fields(read_meta(nid))
    elif swapped:   # 새 추출본·요약이 모두 나왔으니 이제 함께 바꾼다
        _swap_in_reextract(d, extract_path, summary, {"tags": tags, "preset": preset})
        done = _swap_fields(read_meta(nid))
    else:
        _write_atomic(d / "summary.md", summary)
    _set_stage(nid, DONE, status="done", tags=tags, preset=preset, summarized_at=_now(), **done)
    if swapped:   # 완료를 기록한 뒤에야 이전 추출본과 표시를 지운다
        _finish_swap(d)
    if meta.get("follow_original"):
        _follow_original(nid, original)
    invalidate_graph()
    _cleanup_temp(d)   # 추출 중에 못 지운 영상·이미지 임시 파일 정리


def _swap_fields(meta: dict) -> dict:
    """새 추출본·요약으로 바꾼 뒤 노트 정보에 적을 것: 설명·댓글의 링크도 이때 새것으로 바꾼다.
    설명·댓글만 새로 가져온 작업("extras")은 추출을 다시 한 것이 아니라 reextracted_at을 적지 않는다."""
    extras = {}
    if meta.get("kind") == "video":
        # 새 영상에 설명이 없으면 이전 판의 링크·수집 시각도 이때 함께 비운다 (가져오지 못한 것이면 _kept_extras가 이전 것을 넣어 둔다).
        staged = meta.get("next_extras")
        if not isinstance(staged, dict):
            staged = {}
        links, at = staged.get("extra_links"), staged.get("extras_at")
        extras["extra_links"] = [x for x in links if isinstance(x, dict) and isinstance(x.get("url"), str)] \
            if isinstance(links, list) else []
        extras["extras_at"] = at if isinstance(at, str) else None
    return {**extras, "next_extras": None, "reextracting": None,
            **({} if meta.get("reextracting") == "extras" else {"reextracted_at": _now()})}


@_holding_swap_lock
def _swap_in_reextract(d: Path, new_extract: Path, summary: str, record: dict) -> None:
    """'추출부터 다시'의 새 추출본과 새 요약을 둘 다 바꾸거나, 하나라도 실패하면 둘 다 이전 것으로 둔다.
    한쪽만 바뀌면 화면의 요약과 채팅이 근거로 쓰는 원문이 서로 달라진다.
    실패하면 오류를 그대로 올려 보낸다: _fail이 이전 요약·추출본을 보여 주는 완료 상태로 두고 오류를 알린다.

    도중에 서버가 꺼질 때를 위해 지금 단계를 표시 파일(reextract.swap)에 적어 두고, 다시 켤 때
    _recover_reextract가 그 단계에 맞춰 이어서 맞춘다:
      표시 없음(새 요약만 준비) → '바꾸는 중'(이전 추출본을 옆에 두고 둘 다 바꿈) → 완료 기록 → '정리 중'(_finish_swap)
      실패하면 '되돌리는 중'으로 바꾼 뒤 새 요약을 치우고 이전 추출본을 되돌린다.
    record(태그·요약 관점)는 '바꾸는 중'에 꺼져 다시 켤 때 완료를 기록하는 데 쓴다.
    이전 추출본(extract.prev.md)과 표시는 완료를 기록한 뒤 _finish_swap이 지운다."""
    cur, bak, staged, mark = d / "extract.md", d / EXTRACT_PREV, d / SUMMARY_NEXT, d / SWAP_MARK
    _write_atomic(staged, summary)
    had = cur.exists()
    try:
        if had:
            _replace(cur, bak)   # 이전 추출본은 다 끝날 때까지 따로 둔다
        _write_mark(d, "forward", record)
        _replace(new_extract, cur)
        _replace(staged, d / "summary.md")
    except BaseException:
        _roll_back_swap(d, had)
        raise


@_holding_swap_lock
def _overwrite_broken_pair(d: Path, new_extract: Path, summary: str) -> None:
    """표시 파일이 깨진 노트에 새로 만든 원문·요약을 넣는다. 깨진 표시와 이전 원문 백업은 완료를 기록한 뒤
    _finish_swap이 지운다: 그 전에 실패하거나 꺼지면 표시가 깨진 채 남아 계속 '맞추지 못했습니다'로 보이고
    (원문·요약 중 한쪽만 바뀌었어도 완료로 보이지 않는다) 다시 '추출부터 다시'를 할 수 있다."""
    _write_atomic(d / SUMMARY_NEXT, summary)
    _replace(new_extract, d / "extract.md")
    _replace(d / SUMMARY_NEXT, d / "summary.md")


def _write_mark(d: Path, step: str, record: dict | None = None) -> None:
    _write_atomic(d / SWAP_MARK, json.dumps({"step": step, **(record or {})}, ensure_ascii=False))


def _restore_extract(d: Path, had: bool) -> None:
    cur, bak, new = d / "extract.md", d / EXTRACT_PREV, d / EXTRACT_NEXT
    if had and bak.exists():
        _replace(bak, cur)
    elif not had and cur.exists() and not new.exists():
        # 요약만 있던 노트에는 새 원문을 남기지 않는다. 복구 중 다시 꺼져도 반복 가능하다.
        _replace(cur, new)


@_holding_swap_lock
def _roll_back_swap(d: Path, had: bool = True) -> None:
    """새 요약·추출본을 치우고 이전 추출본으로 되돌린다. 먼저 표시를 '되돌리는 중'으로 바꾸므로, 그 뒤 어디서
    꺼지거나 실패해도 다시 켤 때 이전 것으로 마저 되돌린다. 표시조차 못 바꾸면 아무것도 건드리지 않는다
    (그때는 표시가 '바꾸는 중'이거나 없으므로, 다시 켤 때 그 단계대로 한쪽으로 맞춘다)."""
    try:
        _write_mark(d, "back", {"had_extract": had})
        (d / SUMMARY_NEXT).unlink(missing_ok=True)
        _restore_extract(d, had)
        (d / SWAP_MARK).unlink(missing_ok=True)
    except OSError:
        traceback.print_exc()   # 표시가 남아 있으니 스케줄러·다음 시작 때 다시 되돌린다


@_holding_swap_lock
def _finish_swap(d: Path) -> None:
    """완료를 기록한 뒤 이전 추출본과 표시를 지운다. 못 지우면 '정리 중' 표시가 남고 나중에 다시 지운다."""
    try:
        _write_mark(d, "clean")
        (d / EXTRACT_PREV).unlink(missing_ok=True)
        (d / SWAP_MARK).unlink(missing_ok=True)
    except OSError:
        traceback.print_exc()


class SwapUnreadable(OSError):
    """표시 파일이 깨져 어느 단계였는지 알 수 없음: 아무 파일도 건드리지 않는다 (OSError라 '나중에 다시'와 같이 다뤄진다)."""


def _read_mark(d: Path) -> dict | None:
    """표시 파일의 내용. 없으면 None. 내용이 깨졌으면 {"step": "unknown"}: 잘린 '되돌리는 중'을 '바꾸는 중'으로
    잘못 읽으면 이전 원문 백업을 지우게 되므로, 내용이 빈 예전 판 표시만 '바꾸는 중'으로 본다."""
    try:
        raw = (d / SWAP_MARK).read_bytes()
    except FileNotFoundError:
        return None
    if not raw.strip():
        return {"step": "forward"}   # 예전 판의 빈 표시 = '둘 다 준비됨, 바꾸는 중'
    try:
        mark = json.loads(raw.decode("utf-8"))
    except ValueError:   # 글자 인코딩이 깨졌거나 JSON이 잘림 (UnicodeDecodeError도 ValueError)
        return {"step": "unknown"}
    if not isinstance(mark, dict) or mark.get("step") not in ("forward", "back", "clean"):
        return {"step": "unknown"}
    return mark


def swap_state(nid: str) -> str | None:
    """'추출부터 다시'의 바꾸기가 덜 끝났는지: None(아님) · "pending"(맞추는 중, 잠금이 풀리면 스케줄러가 끝낸다)
    · "broken"(표시 파일이 깨져 저절로는 못 맞춤: 사용자가 '추출부터 다시'로 새로 만든다)."""
    try:
        mark = _read_mark(note_dir(nid))
    except OSError:
        return "pending"   # 표시 파일을 잠깐 못 읽음
    if mark is None:
        return None
    return "broken" if mark["step"] == "unknown" else "pending"


@_holding_swap_lock
def _recover_reextract(d: Path, meta: dict) -> bool:
    """덜 끝난 새 추출본·요약 바꾸기를 표시 파일의 단계에 맞춰 한쪽으로 맞춘다 (_swap_in_reextract 참고).
    서버를 켤 때, 작업을 시작하기 전, 스케줄러가 부른다. 파일이 잠겨 있으면 OSError를 올려 보낸다
    (표시가 그대로 남아 나중에 다시 해 본다). 마저 바꿔 노트를 완료로 기록했으면 True."""
    cur, bak, staged, mark_path = d / "extract.md", d / EXTRACT_PREV, d / SUMMARY_NEXT, d / SWAP_MARK
    mark = _read_mark(d)
    if mark is not None and mark["step"] == "unknown":
        raise SwapUnreadable(f"표시 파일({SWAP_MARK})이 깨져 어느 단계였는지 알 수 없습니다: {d.name}")
    if mark is None or mark["step"] == "back":
        # 바꾸기 전에 꺼졌거나(표시 없음) 되돌리던 중 → 이전 추출본·요약으로
        staged.unlink(missing_ok=True)
        # 표시 없이 이전 추출본만 남은 경우는 원문을 옆으로 옮긴 직후(표시를 쓰기 전) 꺼졌을 때뿐이라 원문이 없다.
        # 원문이 있으면 남은 백업은 지난 작업의 찌꺼기다: 되돌리면 잘 맞던 원문·요약이 어긋나므로 건드리지 않는다.
        if mark is not None or not cur.exists():
            _restore_extract(d, mark is None or mark.get("had_extract") is not False)
        if mark is not None:
            mark_path.unlink()
        return False
    finished = False
    if mark["step"] == "forward":   # 둘 다 준비된 뒤 꺼짐 → 남은 교체를 마저 하고 완료로 기록 (다시 추출하지 않게)
        if (d / EXTRACT_NEXT).exists():
            _replace(d / EXTRACT_NEXT, cur)
        if staged.exists():
            _replace(staged, d / "summary.md")
        if meta.get("reextracting"):
            keep = {k: mark[k] for k in ("tags", "preset") if k in mark}
            update_meta(d.name, status="done", stage=DONE, error=None, retry_at=None, progress=None, stage_detail=None,
                        summarized_at=_now(), **_swap_fields(meta), **keep)
            invalidate_graph()
            finished = True
    bak.unlink(missing_ok=True)   # '정리 중'이면 지우기만 남았다
    mark_path.unlink()
    return finished


def unfinished_swaps() -> list[Path]:
    """바꾸기가 덜 끝난 노트 폴더 (표시 파일이 남아 있음)."""
    if not config.NOTES_DIR.exists():
        return []
    return [m.parent for m in config.NOTES_DIR.glob(f"*/{SWAP_MARK}") if NOTE_ID_RE.match(m.parent.name)]


def _settle_swaps() -> None:
    """스케줄러: 서버를 켤 때 파일이 잠겨 못 맞춘 노트를 다시 맞춘다. 맞춘 뒤 아직 '대기·처리 중'이면
    (이전 것으로 되돌린 경우) 대기열에 넣어 다시 추출한다."""
    for d in unfinished_swaps():
        nid = d.name
        if is_busy(nid) or swap_state(nid) == "broken":
            continue
        try:
            meta = read_meta(nid)
            _recover_reextract(d, meta)
            if read_meta(nid).get("status") in ("queued", "running"):
                retry(nid)
        except PermissionError as e:   # 파일이 잠겨 있음: 30초마다 다시 해 보니 한 줄만 남긴다
            print(f"[DeepDive] '추출부터 다시' 결과 맞추기 대기 ({nid}): {e.strerror}", flush=True)
        except (OSError, KeyError, ValueError):
            traceback.print_exc()


# ---------- 사용량 연동 ----------

_LIMIT_HINT = re.compile(r"429|rate.?limit|usage|quota|limit|exhaust|한도|사용량", re.I)


def _ts(iso: str) -> float:
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


def _needed_services(nid: str, meta: dict) -> set[str]:
    has_extract = (config.NOTES_DIR / nid / (EXTRACT_NEXT if meta.get("reextracting") else "extract.md")).exists()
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


def _error_text(msg: str) -> str:
    """노트에 남길 오류 글. 오류에 든 주소의 토큰·인증 정보는 가린다 (자른 뒤에 가리면 잘린 값이 남을 수 있어 먼저 가린다)."""
    return redact_text(msg)[:2000]


def _wait_for_reset(nid: str, reset_at: str, error: str | None = None) -> None:
    retry_at = datetime.fromtimestamp(_ts(reset_at) + 60).isoformat(timespec="seconds")
    update_meta(nid, status="waiting", stage=LIMIT, progress=None, retry_at=retry_at, error=error and _error_text(error))


def _scheduler() -> None:
    """한도 대기 중인 작업을 초기화 시각이 지나면 다시 큐에 넣는다. 멈춘 '처리 중' 노트도 정리한다."""
    while True:
        time.sleep(30)
        _scheduler_tick()


def _scheduler_tick() -> None:
    """노트 하나가 오류를 내도(재시도 시각이 깨짐 등) 나머지 노트와 다음 정리는 계속한다."""
    try:
        metas = list_notes()
    except Exception:   # noqa: BLE001
        traceback.print_exc()
        return
    for meta in metas:
        try:
            if meta.get("status") == "waiting" and meta.get("retry_at") and _ts(meta["retry_at"]) <= time.time():
                retry(meta["id"])
        except Exception:   # noqa: BLE001
            traceback.print_exc()
    for step in (_settle_swaps, lambda: _settle_orphans(metas)):
        try:
            step()
        except Exception:   # noqa: BLE001
            traceback.print_exc()


_unsaved_fail: dict[str, str] = {}   # 실패를 기록하지 못한 노트 → 보여 줄 오류 문구
_orphan_seen: set[str] = set()


def _settle_orphans(metas: list[dict]) -> None:
    """파일에는 '대기·처리 중'인데 실제로는 대기열에도 처리 중에도 없는 노트를 실패(또는 이전 요약이 있으면 완료)로
    돌린다. 실패를 기록하다 파일 오류가 난 경우 등에 생기며, 그대로 두면 영영 '처리 중'으로 보인다.
    다시 시도를 누른 직후처럼 '대기'로 쓴 뒤 대기열에 넣기 전의 짧은 틈과 헷갈리지 않도록 두 번 연속 보일 때만."""
    global _orphan_seen
    if _shutting_down.is_set():
        return
    # 바꾸기가 덜 끝난 노트는 _settle_swaps가 맞춘 뒤 다시 넣는다. 표시가 깨진 노트는 저절로 맞춰지지 않으니 여기서 정리해
    # 화면이 '추출부터 다시'를 안내하게 한다
    swapping = {d.name for d in unfinished_swaps() if swap_state(d.name) != "broken"}
    now = {m["id"] for m in metas if m.get("status") in ("queued", "running") and not is_busy(m["id"])
           and m["id"] not in swapping}
    for nid in now & _orphan_seen:
        msg = _unsaved_fail.get(nid) or ("처리가 중간에 끊겼습니다. "
                                         + ("'추출부터 다시'를 눌러 주세요." if swap_state(nid) == "broken" else "다시 시도해 주세요."))
        try:
            try:
                _fail(nid, msg)
            except (OSError, KeyError):
                raise
            except Exception:   # noqa: BLE001 — 오류를 분류하다 실패해도(노트 정보가 깨짐 등) 실패 기록은 남겨 '처리 중'에서 벗어난다
                traceback.print_exc()
                _record_failure(nid, msg)
            _unsaved_fail.pop(nid, None)
            now.discard(nid)
        except Exception:   # noqa: BLE001 — 파일이 잠겨 못 쓰면 다음 차례에 다시
            traceback.print_exc()
    _orphan_seen = now


# ---------- 워커 ----------

on_idle = None   # 대기 중인 작업이 없어졌을 때 부를 것 (main.py가 사용법 모음을 이어 준다)


def _worker() -> None:
    while True:
        nid = _jobs.get()
        try:
            _work_one(nid)
            if on_idle and _jobs.empty() and not _shutting_down.is_set():
                on_idle()
        except Exception:   # noqa: BLE001 — 어떤 오류도 처리기를 멈추면 안 된다 (멈추면 뒤 작업이 영영 대기)
            traceback.print_exc()
        finally:
            _jobs.task_done()


def _work_one(nid: str) -> None:
    with _lock:
        # 취소됐거나(=_pending에 없음) 재시도로 중복 등록된 항목은 건너뛴다
        if nid not in _pending:
            return
            # 대기 목록에서 빼는 것과 '처리 중' 표시를 한 번에 한다. 사이에 틈이 있으면
            # 사용량 확인(최대 90초) 동안 취소·중단이 거부되고 삭제는 허용되는 공백이 생긴다.
        _pending.remove(nid)
        _running.update(nid=nid, proc=None)
    try:
        reset_at = _limit_reset_at(nid, read_meta(nid))
        _check_abort(nid)   # 사용량을 확인하는 동안 취소·중단했으면 여기서 멈춘다
        if reset_at:
            _wait_for_reset(nid, reset_at)
            return
        process(nid)
    except KeyError:
        pass  # 처리 전·중에 삭제된 노트
    except Exception as e:
        try:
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
        except Exception:   # noqa: BLE001 — 실패 기록마저 실패해도(파일 잠금 등) 다음 작업은 계속한다
            traceback.print_exc()
            # 노트는 '처리 중'으로 남는다: 스케줄러가 _settle_orphans에서 실패 기록을 다시 시도한다
            _unsaved_fail[nid] = ("사용자가 중단했습니다." if nid in _abort
                                  else str(e) if isinstance(e, RuntimeError) else f"{type(e).__name__}: {e}")
    finally:
        with _lock:
            _running.update(nid=None, proc=None)
            _abort.discard(nid)
        try:
            _sweep_stale_temp()
        except Exception:   # noqa: BLE001 — 정리 실패가 워커를 멈추면 안 됨
            traceback.print_exc()


# yt-dlp 다운로드가 YouTube에 막힌 경우: 봇 확인("Sign in to confirm you're not a bot")·요청 과다(429)·거부(403).
# 보통 시간이 지나면 풀린다. 연령 제한("Sign in to confirm your age")·비공개 영상처럼 기다려도 안 풀리는 오류는 넣지 않는다.
_YT_BLOCK = re.compile(r"not a bot|HTTP Error 403|HTTP Error 429|Too Many Requests", re.I)
# 영상 정보는 받았는데 영상 파일을 받다가 거부된 403. 12-22 실제 사례: 13:35에 거부, 2~3분 뒤 같은 PC에서 같은 영상이
# 정상으로 받아짐 → 첫 번째는 짧게 기다렸다 다시 해 본다 (그다음부터는 다른 차단과 같이 길게)
_YT_VIDEO_403 = re.compile(r"unable to download video data: HTTP Error 403", re.I)
_YT_UPDATE = ("계속 막히면 yt-dlp를 최신으로 올리세요: "
              + ('py -m pip install --user -U "yt-dlp[default]"' if os.name == "nt" else f'"{sys.executable}" -m pip install -U "yt-dlp[default]"'))


def _yt_block_hint(msg: str) -> str:
    """403만으로는 봇 차단이라고 단정할 수 없어, 오류에 적힌 대로만 안내한다."""
    if re.search(r"not a bot", msg, re.I):
        why = "YouTube가 이 PC의 요청을 자동 요청(봇)으로 보고 로그인 확인을 요구했습니다."
    elif re.search(r"HTTP Error 429|Too Many Requests", msg, re.I):
        why = "YouTube가 요청이 너무 많다며 잠시 막았습니다 (HTTP 429)."
    elif _YT_VIDEO_403.search(msg):
        why = "YouTube가 영상 파일 받기를 일시적으로 거부했습니다 (HTTP 403)."
    else:
        why = "YouTube가 요청을 거부했습니다 (HTTP 403)."
    return f"{why} 보통 시간이 지나면 풀립니다. {_YT_UPDATE}"


def _is_youtube_block(meta: dict, msg: str) -> bool:
    return (meta.get("kind") == "video" and "youtu" in (meta.get("url") or "")
            and "DownloadError" in msg and bool(_YT_BLOCK.search(msg)))


def _yt_block_wait(msg: str, tries: int) -> float:
    if tries == 0 and _YT_VIDEO_403.search(msg) and not re.search(r"not a bot|HTTP Error 429|Too Many Requests", msg, re.I):
        return config.YT_403_FIRST_WAIT_SEC
    return config.YT_BLOCK_WAIT_MIN * 60


# 받는 도중 연결이 끊긴 경우 (WinError 10054 "원격 호스트에 의해 강제로 끊겼습니다", 응답 없음 등).
# 네트워크·상대 서버의 순간적인 문제라 보통 몇 분 뒤 다시 하면 된다. 인증서 오류·404처럼
# 다시 해도 같은 오류는 넣지 않는다. (Gemini·Claude CLI 오류는 DownloadError·requests 오류가 아니라 해당 없음)
_NET_DROP = re.compile(r"Connection aborted|Connection reset|Connection refused|ConnectionResetError|RemoteDisconnected"
                       r"|IncompleteRead|Failed to establish a new connection|Read timed out|ConnectTimeout|ReadTimeout"
                       r"|getaddrinfo failed|nodename nor servname|Temporary failure in name resolution"
                       r"|WinError 100(?:53|54|60|61)|\b100(?:53|54|60|61)\b", re.I)
_NET_DROP_HINT = ("영상·글을 받는 도중 연결이 끊겼습니다 (인터넷·회사망·상대 서버의 순간적인 문제). "
                  "보통 잠시 뒤 다시 하면 됩니다. 계속되면 인터넷 연결이나 VPN·프록시를 확인하세요.")


def _is_net_drop(meta: dict, msg: str) -> bool:
    return bool(re.match(r"(DownloadError|ConnectionError|ConnectionResetError|ConnectionAbortedError|ChunkedEncodingError|ReadTimeout|ConnectTimeout)\b", msg)
                and _NET_DROP.search(msg))


# 기다리면 풀리는 오류: 판별, 대기 단계 이름, 안내(오류 → 글), 대기(오류, 지난 횟수 → 초), 최대 횟수 설정 이름, 횟수를 세는 meta 필드
_AUTO_RETRY = (
    (_is_youtube_block, YT_BLOCKED, _yt_block_hint, _yt_block_wait, "YT_BLOCK_RETRIES", "yt_block_retries"),
    (_is_net_drop, NET_DROPPED, lambda msg: _NET_DROP_HINT, lambda msg, tries: config.NET_RETRY_WAIT_MIN * 60,
     "NET_RETRIES", "net_retries"),
)
# 사용자가 직접 시작한 작업(다시 시도·추출부터 다시·다시 요약·설명 다시 가져오기)은 이 횟수들을 처음부터 센다.
# 스케줄러의 자동 재시도만 이어서 센다
RETRY_COUNTERS = tuple(r[-1] for r in _AUTO_RETRY)
RETRY_LOG_MAX = 10   # meta.retry_log에 남기는 최근 자동 재시도 기록 수


def _retry_log(meta: dict, kind: str, msg: str, wait_sec: float | None) -> list[dict]:
    """자동 재시도 기록 (나중에 오래 걸린 이유를 볼 수 있게): 시각, 종류, 대기(초, 포기했으면 None), 오류 첫 줄."""
    line = redact_text(next((l for l in msg.splitlines() if l.strip()), ""))[:300]
    return [*(meta.get("retry_log") or []), {"at": _now(), "kind": kind, "wait_sec": wait_sec and int(wait_sec), "error": line}][-RETRY_LOG_MAX:]


def _auto_retry(nid: str, meta: dict, msg: str) -> str | None:
    """기다리면 풀리는 오류면 정해진 시간 뒤 자동으로 다시 시도하도록 대기시키고 None.
    횟수를 다 썼으면 안내를 붙인 실패 메시지, 해당 없으면 msg 그대로."""
    for match, stage, hint_of, wait_of, tries_key, counter in _AUTO_RETRY:
        if not match(meta, msg):
            continue
        tries, most = meta.get(counter) or 0, getattr(config, tries_key)   # 깨진 횟수는 _clean_meta가 0으로
        hint = hint_of(msg)
        if tries >= most:
            update_meta(nid, retry_log=_retry_log(meta, counter, msg, None))
            return f"{hint} (자동 재시도 {most}회를 모두 했습니다)\n\n{msg}"
        wait = wait_of(msg, tries)
        retry_at = (datetime.now() + timedelta(seconds=wait)).isoformat(timespec="seconds")
        update_meta(nid, status="waiting", stage=stage, progress=None, stage_detail=None, retry_at=retry_at,
                    error=_error_text(f"{hint} (자동 재시도 {tries + 1}/{most}회)\n\n{msg}"), **{counter: tries + 1},
                    retry_log=_retry_log(meta, counter, msg, wait))
        return None
    return msg


def _fail(nid: str, msg: str) -> None:
    msg = re.sub(r"\x1b\[[0-9;]*m", "", msg).replace("\r", "").strip()   # yt-dlp 오류의 글자색 코드
    try:
        meta = read_meta(nid)
        msg = _auto_retry(nid, meta, msg)
        if msg is None:
            return
        # 오류 내용이 사용량 한도로 보일 때만 '한도 대기'로 돌린다. (내용과 상관없이 남은 사용량만 보면,
        # 죽은 URL·파일 크기 초과 같은 일반 오류도 사용량이 적을 때 몇 시간 뒤 헛되이 다시 시도된다)
        reset_at = _limit_reset_at(nid, meta, fresh=True) if _LIMIT_HINT.search(msg) else None
        if reset_at:
            _wait_for_reset(nid, reset_at, error=msg)
            return
        _record_failure(nid, msg)
    except KeyError:
        pass


def _record_failure(nid: str, msg: str) -> None:
    """다시 요약하다 실패한 경우 기존 요약이 있으면 완료 상태로 두고 오류만 알린다
    ('추출부터 다시'가 실패한 경우도 이전 추출본·요약을 그대로 보여 준다)."""
    done = (note_dir(nid) / "summary.md").exists()
    update_meta(nid, status="done" if done else "error", stage=DONE if done else FAILED,
                error=_error_text(msg), progress=None, stage_detail=None, retry_at=None,
                **(_drop_reextract(nid) if done else {}))


class AlreadyRunning(RuntimeError):
    pass


_instance_lock = None   # 열어 둔 잠금 파일 (프로세스가 끝나면 운영체제가 잠금을 푼다)


def try_lock(path: Path):
    """파일을 잠가 연 채로 돌려준다. 다른 프로세스가 잠갔으면 None. 닫거나 프로세스가 끝나면 운영체제가 잠금을 푼다."""
    f = open(path, "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except OSError:
        f.close()
        return None


def acquire_instance_lock() -> None:
    """노트 폴더 하나에는 서버 하나만. run.bat을 두 번 실행하면 두 번째 서버가 포트 충돌로 꺼지기 전에
    시작 정리(영상 임시 파일 삭제·진행 중 작업을 대기로 되돌림)를 해서 첫 서버의 작업을 망가뜨렸다.
    uvicorn은 포트를 잡기 전에 시작 처리를 하므로, 시작 처리의 맨 앞에서 폴더 잠금부터 잡는다."""
    global _instance_lock
    config.NOTES_DIR.mkdir(parents=True, exist_ok=True)
    f = try_lock(config.NOTES_DIR / "_server.lock")
    if not f:
        raise AlreadyRunning(f"이미 다른 DeepDive Notes 서버가 이 노트 폴더를 쓰고 있습니다 ({config.NOTES_DIR}). "
                             "열려 있는 서버 창을 쓰거나, 그 창을 닫은 뒤 다시 실행하세요.")
    _instance_lock = f


def start_worker() -> None:
    acquire_instance_lock()
    if config.TRASH_DAYS > 0:
        try:
            empty_trash(config.TRASH_DAYS)   # 오래전에 지운 노트는 휴지통에서도 지운다
        except Exception:   # noqa: BLE001 — 휴지통 정리 때문에 서버가 안 켜지면 안 된다
            traceback.print_exc()
    for d in config.NOTES_DIR.iterdir():
        if not NOTE_ID_RE.match(d.name):
            continue
        try:
            meta = _load(d / "meta.json")
        except (OSError, ValueError):   # ValueError: JSON이 깨졌거나 글자 인코딩이 깨짐 → 이 노트만 건너뜀
            continue
        if not _meta_ok(meta, d.name):
            continue
        if meta.get("status") == "cancelled":  # 이전 버전의 '취소됨' 노트 정리
            shutil.rmtree(d, ignore_errors=True)
            continue
        try:   # 새 추출본·요약으로 바꾸던 중에 서버가 꺼졌으면 둘을 한쪽으로 맞춘다
            _recover_reextract(d, _clean_meta(meta))
        except SwapUnreadable as e:   # 깨진 표시: 아무것도 건드리지 않고 화면에서 '추출부터 다시'를 안내한다
            print(f"[DeepDive] {e}", flush=True)
        except Exception:   # noqa: BLE001 — 한 노트의 복구 오류가 다른 노트의 시작을 막지 않는다
            traceback.print_exc()   # 파일이 잠겨 못 맞췄으면 표시가 남는다: 대기열에 넣지 않고 스케줄러가 다시 맞춘다
        _cleanup_temp(d, include_tmp=True)
    held = {d.name for d in unfinished_swaps()}
    # 서버가 꺼졌을 때 끝나지 않은 작업은 다시 큐에 넣는다 (한도 대기는 스케줄러가 처리)
    for meta in reversed(list_notes()):
        if meta.get("status") not in ("queued", "running"):
            continue
        try:
            if meta["id"] not in held:
                retry(meta["id"])
            elif swap_state(meta["id"]) == "broken":
                # 깨진 표시 노트의 '추출부터 다시'가 서버 종료로 끊김: 이어 하지 않고(남은 새 추출본이 어느 작업 것인지 모른다)
                # '처리 중'에서 풀어, 화면이 '추출부터 다시'를 바로 안내하게 한다
                _record_failure(meta["id"], "서버가 꺼져 처리가 중간에 끊겼습니다. '추출부터 다시'를 눌러 주세요.")
        except Exception:   # noqa: BLE001 — 노트 하나 때문에 서버가 안 켜지면 안 된다 (스케줄러가 곧 정리한다)
            traceback.print_exc()
    _start_worker_thread()
    threading.Thread(target=_scheduler, daemon=True, name="deepdive-scheduler").start()
    threading.Thread(target=_warm_caches, daemon=True, name="deepdive-warm").start()


def _warm_caches() -> None:
    """서버를 켠 뒤 첫 검색·첫 노트 전체 질문·첫 도구 창고가 느리지 않도록 노트 글과 낱말 수를 미리 읽어 둔다."""
    try:
        _rank_notes("미리 읽기", _graph_docs(), link_graph())
        search_notes("미리 읽기")
        from . import toolbox   # 첫 도구 창고 열기가 느리지 않도록 요약을 미리 훑어 둔다
        toolbox.collect()
    except Exception:   # noqa: BLE001 — 미리 읽기 실패는 무시 (필요할 때 다시 읽는다)
        traceback.print_exc()


# ---------- 검색 ----------

def _snippet(text: str, term: str, width: int = 50) -> str | None:
    i = text.lower().find(term)
    if i < 0:
        return None
    s, e = max(0, i - width), min(len(text), i + len(term) + width)
    snip = re.sub(r"\s+", " ", text[s:e]).strip()
    return ("…" if s > 0 else "") + snip + ("…" if e < len(text) else "")


_low_cache: dict[str, str] = {}


def _lowered(text: str) -> str:
    """검색할 때마다 모든 본문을 소문자로 바꾸지 않도록 결과를 재사용한다 (글이 바뀌면 새로 만든다)."""
    low = _low_cache.get(text)
    if low is None:
        if len(_low_cache) > 3000:
            _low_cache.clear()
        low = _low_cache[text] = text.lower()
    return low


def search_notes(q: str = "", tag: str = "") -> list[dict]:
    """q가 있으면 잘 맞는 순서로. 찾는 말이 글자 그대로 다 있는 노트에, 조사나 표현이 달라도 내용이 맞는 노트를 10개까지 더한다."""
    terms = [t for t in q.lower().split() if t]
    out = []
    metas = list_notes()
    rows = [m for m in metas if not tag or tag.lower() in [t.lower() for t in m.get("tags") or []]]
    fits: dict[str, tuple] = {}   # 노트 id → (순서를 정할 점수, 발췌)
    if terms:
        docs = [{"meta": m, **{k: _read_cached(config.NOTES_DIR / m["id"] / f"{k}.md") for k in ("memo", "summary", "extract")}} for m in rows]
        scored = _score_notes(q, docs)
        least = 0.3 * max((s for s, _ in scored), default=0)
        near = []
        looks = terms[:1] + [w for word in _query_words(q) for w in word]
        for d, (score, share) in zip(docs, scored):
            texts = [d["memo"], d["summary"], d["extract"]]
            head = f"{d['meta'].get('title') or ''}\n{' '.join(d['meta'].get('tags') or [])}".lower()
            lows = [_lowered(t) for t in texts]
            exact = all(t in head or any(t in low for low in lows) for t in terms)
            if exact or (score > 0 and score >= least and share >= 0.5):
                snippet = next(filter(None, (_snippet(t, w) for w in (terms[:1] if exact else looks) for t in texts)), None)
                fits[d["meta"]["id"]] = (score * (1.5 if exact else 1), snippet)
                near += [] if exact else [(score, d["meta"]["id"])]
        for _, nid in sorted(near)[:-10]:
            del fits[nid]
        rows = sorted((m for m in rows if m["id"] in fits), key=lambda m: -fits[m["id"]][0])
    held = {d.name for d in unfinished_swaps()}   # 노트마다 표시 파일을 여는 것보다 한 번에 찾는 쪽이 빠르다
    by_url = None
    for meta in rows:
        if terms:
            meta = {**meta, "snippet": fits[meta["id"]][1]}
        meta = {k: v for k, v in meta.items() if k not in ("retry_log", "next_extras")}   # 재시도 기록은 노트 상세에서만
        swap = swap_state(meta["id"]) if meta["id"] in held else None   # 화면이 '분석 완료'와 따로 보여 준다
        if swap:
            meta["swap"] = swap
        if meta["status"] == "error" and meta.get("url"):
            if by_url is None:
                by_url = _notes_by_url(metas)
            meta["completed_note"] = completed_note_for(meta, by_url)
        out.append(meta)
    return out


# ---------- 내 메모·링크 (지식 베이스) ----------
# 메모의 [[노트 id 또는 제목|보여줄 글자]]가 노트 사이의 링크가 된다 (Obsidian 위키링크 형식).
# 묶음 노트 → 원래 노트도 링크로 친다. 모두 notes/ 폴더를 그때그때 읽어 계산한다.

WIKILINK_RE = re.compile(r"\[\[([^\[\]|\n]+?)(?:\|[^\[\]\n]*)?\]\]")


class MemoConflict(Exception):
    """다른 탭·다른 프로그램이 먼저 메모를 바꿔서 저장하지 않음 (HTTP 409). 지금 저장된 글과 판을 알려 준다."""
    def __init__(self, text: str, version: str):
        super().__init__("이 메모가 다른 곳에서 먼저 바뀌었습니다")
        self.text, self.version = text, version


def memo_version(text: str | None) -> str:
    """메모 판 = 내용의 해시. 서버를 다시 켜도, 다른 편집기로 memo.md를 고쳐도 그대로 맞는다."""
    return hashlib.sha1((text or "").rstrip().encode("utf-8")).hexdigest()[:12]


# 노트별로 마지막에 저장한 (탭 id, 순번, 저장한 판). 서버 실행 중에만 유지한다.
_memo_last: dict[str, tuple[str, int, str]] = {}


def save_memo(nid: str, text: str, base: str | None = None, client: str | None = None,
              seq: int | None = None) -> dict:
    """base: 이 화면이 마지막으로 본(또는 저장한) 메모의 판. 지금 판과 다르면 다른 탭·다른 곳에서 먼저
    바뀐 것이므로 덮어쓰지 않고 MemoConflict를 낸다 (작성 중인 글은 화면에 남아 있다).
    client·seq: 같은 탭의 저장 순서. 탭을 닫을 때 보내는 마지막 저장이 자동 저장과 겹쳐 늦게 도착해도,
    같은 탭의 옛 요청은 무시하고(stale) 같은 탭이 방금 쓴 판 위에 이어 쓰는 것은 충돌로 보지 않는다."""
    path = note_dir(nid) / "memo.md"
    text = text.rstrip()
    with _lock:
        try:
            cur = (read_strict(nid, "memo.md") or "").rstrip()
        except UnicodeDecodeError:   # 읽을 수 없는 메모를 덮어쓰면 살릴 수 있는 글까지 사라진다
            raise UserError(f"지금 메모 파일의 글자가 깨져 있어 덮어쓰지 않았습니다. notes/{nid}/memo.md를 고치거나 "
                            "다른 곳으로 옮긴 뒤 다시 저장해 주세요 (방금 쓴 글은 이 브라우저에 남아 있습니다)") from None
        cur_ver = memo_version(cur)
        last = _memo_last.get(nid)
        same_tab = bool(client) and last is not None and last[0] == client
        if same_tab and seq is not None and seq <= last[1]:
            return {"id": nid, "stale": True, "version": cur_ver, "saved_at": _now()}
        own_write = same_tab and last[2] == cur_ver   # 파일이 이 탭이 마지막으로 쓴 그대로
        if base is not None and base != cur_ver and not own_write and cur != text:
            raise MemoConflict(cur, cur_ver)
        if text:
            _write_atomic(path, text + "\n")
        else:
            path.unlink(missing_ok=True)
        if client and seq is not None:
            _memo_last[nid] = (client, seq, memo_version(text))
    invalidate_graph()
    return {"id": nid, "memo": text or None, "version": memo_version(text), "saved_at": _now()}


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
    """노드 = 노트, 링크 = 메모의 위키링크(memo) + 묶음 노트의 원래 노트(bundle)
    + 영상 설명·댓글 속 링크로 만든 노트(ref)."""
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

    by_url = {k: m["id"] for k, m in _notes_by_url(metas, include_errors=True).items()}
    for m in metas:
        for nid in m.get("note_ids") or []:
            add(m["id"], nid if nid in ids else None, "bundle")
        memo = _read_cached(config.NOTES_DIR / m["id"] / "memo.md")   # 깨지거나 잠긴 메모 하나 때문에 그래프가 멈추지 않게
        for target in WIKILINK_RE.findall(memo):
            add(m["id"], resolve(target), "memo")
        for l in m.get("extra_links") or []:   # 영상 설명·댓글 속 링크를 노트로 만든 경우
            add(m["id"], by_url.get(canonical_key(l["url"])), "ref")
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
    brief = lambda n, **kw: {"id": n["id"], "title": n["title"] or n["id"], "kind": n["kind"],  # noqa: E731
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
_chat_q: dict[str, str] = {}     # 답변 중인 질문


def pending_question(key: str) -> list[dict]:
    """지금 답변을 쓰고 있는 질문. 저장된 대화 뒤에 붙여 보내면 새로고침한 화면도 '답변 작성 중'을 이어서 보인다."""
    with _lock:
        q = _chat_q.get(key) if key not in _chat_stop else None
    return [{"role": "user", "content": q, "pending": True}] if q else []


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
    swap, summary, extract = read_pair(nid)   # 답변을 기다리는 동안은 바꾸기를 막지 않는다
    if swap:   # 원문과 요약이 서로 다른 판일 수 있다
        raise UserError("'추출부터 다시' 결과를 아직 맞추지 못한 노트입니다. 원문·요약이 정리된 뒤 질문해 주세요.")
    if not extract:
        raise RuntimeError("아직 추출본이 없습니다. 분석이 끝난 뒤 질문해 주세요.")
    chat = read_chat(nid)
    prompt = (
        _note_chat_source(extract, summary or "", message, chat) + "\n\n"
        + _history_block(chat)
        + _inside("question", message) + "\n"
    )
    system = _prompt("chat_system.md") + "\n\n" + _prompt(CHAT_SCOPES[scope])
    if read_meta(nid).get("kind") == "bundle":
        system += "\n\n" + _prompt("chat_bundle.md")
    answer = yield from _stream_answer(nid, d, prompt, system, "이 노트에서 이미 답변을 작성하고 있습니다.",
                                       message, d / "chat.jsonl")
    yield {"done": True, "content": answer}


def _note_chat_source(extract: str, summary: str, message: str, chat: list[dict]) -> str:
    """노트 채팅에 보낼 근거. 추출본이 NOTE_CHAT_MAX_CHARS보다 길면 질문(과 바로 앞 질문 2개 — "더 자세히" 같은
    이어지는 질문 대비)의 낱말이 나오는 문단과 그 앞뒤·머리글만 원문 순서대로 넣고, 전체 흐름을 위해 요약을 함께 넣는다.
    그래프 채팅의 문단 고르기(_passages)를 그대로 쓴다."""
    limit = config.NOTE_CHAT_MAX_CHARS
    if limit <= 0 or len(extract) <= limit:
        return _inside("source", extract)
    recent = [m["content"] for m in chat if m["role"] == "user"][-2:]
    q = set(_terms(" ".join([message, *recent])))
    summary = summary.strip()
    note = (f"(원문 추출본이 길어({len(extract):,}자) 질문과 관련된 부분만 골라 넣었다. '…(중략)…'은 생략된 곳이다. "
            "답에 필요한 내용이 생략된 부분에 있을 수 있으면 그렇다고 말하고, 생략된 부분을 짐작해 채우지 않는다.)")
    return ((_inside("summary", _fit(summary, limit // 5)) + "\n\n" if summary else "")
            + _inside("source", f"{note}\n\n{_passages(extract, q, limit)}"))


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


def _stream_answer(key: str, cwd: Path, prompt: str, system: str, busy_msg: str, question: str, log: Path, **extra):
    """claude 답변 조각({"delta"})을 흘려보내고, 다 받은 전체 답변을 log에 적은 뒤 return 한다 (yield from으로 받음).
    key 하나에 답변은 한 번에 하나만 — stop_chat(key)로 중단한다."""
    with _lock:   # 같은 대화에서 답변을 두 개 동시에 만들지 않는다 (자리만 먼저 잡아 둠)
        if key in _chats:
            raise RuntimeError(busy_msg)
        _chats[key] = None
        _chat_q[key] = question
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
        _append_chat(log, question, answer, **extra)   # 자리를 비우기 전에: 그사이 대화를 읽은 화면이 답을 놓치지 않게
    finally:
        with _lock:
            _chats.pop(key, None)
            _chat_q.pop(key, None)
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


# 노트를 고를 때 빼는, 부탁하는 말과 어디에나 나오는 말. 넣고 찾으면 "잘 쓰는 방법 정리해 줘"에서 주제보다
# '쓰는 방법'이 제목에 든 노트가 먼저 뽑힌다. 답을 쓰는 Claude에게는 질문을 그대로 보낸다.
_ASKING_RE = re.compile(
    r"(?<!\w)(?:(?:알려|말해|보여|골라|찾아|가르쳐)(?:줘|줘요|줄래|주세요|봐)?"
    r"|(?:정리|설명|요약|추천|비교)(?:해서|하고|해?\s*(?:줘|줘요|줄래|주세요|봐))"   # '영상 요약 스킬'처럼 주제일 때는 남긴다
    r"|(?:노트|내용|핵심|부분|방법|것|거|점)들?(?:만|을|를|은|는|이|가|의|에|에서|마다|도|중에|중에서)?|법[을은이]?"
    r"|관련(?:된|해서|해)?|관한|관해서?|대한|대해서?|저장한|모아|모은|지금까지|지금|먼저|바로|잘|좀|더|다|꼭"
    r"|해|줘|줄래|주세요|주는|중에서?|있어요?|있는|있나|있었나|있을까|있던데|없나|없을까|뭐|뭐야|뭐가|뭐였지|추천해|싶은데|싶어|무엇이?|뭔가|어떤|어떻게|만한|볼|써|쓰는|쓸|하는|되는|좋은|좋아|왜)(?!\w)")


# 같은 뜻으로 섞어 쓰는 말. 한쪽으로 찾아도 다른 쪽으로 적힌 노트와 도구가 나온다 (도구 창고 찾기도 쓴다)
_SAME = {w: [o for o in g if o != w] for g in (x.split() for x in (
    "ppt pptx 피피티 파워포인트 powerpoint 발표자료 슬라이드 slide|gpt chatgpt 지피티 챗지피티|클로드 claude|제미나이 gemini|코덱스 codex|"
    "깃허브 github|유튜브 youtube|옵시디언 obsidian|노션 notion|엑셀 excel|한글 hwp|홈페이지 웹사이트 사이트 랜딩 website|러스트 rust|폰 휴대폰 핸드폰 스마트폰 공기계|"
    "크롤링 crawl 스크래핑 scrap 긁어서 긁어|리뷰 review|브라우저 brows 크롬 chrom|디자인 design|토큰 token|메모리 memory|테스트 test|에이전트 agent|게임 game|"
    "이미지 image|다이어그램 diagram|데이터베이스 database|마케팅 market|로고 logo|프롬프트 prompt|워크플로 workflow|"
    "터미널 terminal|디버깅 debugg|보안 security|코드 code").split("|")) for w in g}
_TAIL_RE = re.compile(r"(?<=[가-힣]{2})(?:에서|으로|하는|하기|하고|하게|해서|했던|이랑|까지|부터|처럼|이나|은|는|이|가|을|를|에|로|와|과|랑|도|만|의|나|한|할|된)$")


def _stem_ko(w: str) -> str:
    """낱말 끝의 조사와 어미를 뗀다 ('아끼는' → '아끼'). 이·은·을·과는 받침 뒤에, 가·를·와는 받침 없는 글자 뒤에만 붙는다 ('와이파이'는 그대로)."""
    if not (m := _TAIL_RE.search(w)):
        return w
    closed = (ord(w[m.start() - 1]) - 0xAC00) % 28 > 0
    return w if m[0] in ("이", "은", "을", "과") and not closed or m[0] in ("가", "를", "와") and closed else w[:m.start()]


def _query_words(query: str) -> list[list[str]]:
    """찾는 말 → 낱말마다 [그 낱말, 같은 뜻의 다른 말 …]. '알려줘'·'하는 법'처럼 부탁하는 말은 그 말뿐일 때만 쓴다."""
    query = query.lower()
    topic = _ASKING_RE.sub(" ", query)
    stems = dict.fromkeys(_stem_ko(w) for w in _WORD_RE.findall(topic if _terms(topic) else query))
    return [[w, *_SAME.get(w, ())] for w in stems if len(w) > 1 or w in _SAME]


# 질문마다 모든 노트 본문을 다시 낱말로 나누면 노트 300개에서 몇 초가 걸린다. 같은 글이면 결과를 재사용한다
# (글이 바뀌면 다른 문자열이라 자동으로 새로 센다).
_tf_cache: dict[str, tuple[Counter, int]] = {}


def _term_stats(text: str) -> tuple[Counter, int]:
    hit = _tf_cache.get(text)
    if hit is None:
        terms = _terms(text)
        hit = (Counter(terms), len(terms))
        if len(_tf_cache) > 4500:   # 노트마다 셋(제목·태그·메모, 요약, 추출본)
            _tf_cache.clear()
        _tf_cache[text] = hit
    return hit


def _bm25(words: list[list[str]], texts: list[str]) -> list[list[float]]:
    """글마다 [낱말별 점수]. 낱말마다 같은 뜻의 말 가운데 가장 잘 맞는 것을 세고, 긴 낱말은 조각이 절반은 맞아야 센다.
    모든 노트에 나오는 말(예: AI 노트만 모았을 때의 'AI')도 조금은 점수가 되도록 idf 하한을 둔다."""
    if not texts:
        return []
    stats = [_term_stats(t) for t in texts]
    n, avg = len(texts), (sum(length for _, length in stats) / len(texts)) or 1.0
    forms = [[t for f in word if (t := _terms(f))] for word in words]
    df = {t: sum(1 for counts, _ in stats if t in counts) for word in forms for f in word for t in f}
    idf = {t: max(0.2, math.log(1 + (n - d + 0.5) / (d + 0.5))) for t, d in df.items()}
    k1, b = 1.2, 0.75
    out = []
    for counts, length in stats:
        norm, row = k1 * (1 - b + b * length / avg), []
        for word in forms:
            hits = [(f, [t for t in f if t in counts]) for f in word]
            row.append(max((sum(idf[t] * counts[t] * (k1 + 1) / (counts[t] + norm) for t in here) / math.sqrt(len(f))
                            for f, here in hits if len(here) * 2 >= len(f)), default=0.0))
        out.append(row)
    return out


def _score_notes(query: str, docs: list[dict]) -> list[tuple[float, float]]:
    """노트마다 (찾는 말에 맞는 점수, 제목·태그·메모·요약에 나온 낱말의 비율). 제목·태그·내 메모 > 요약 > 추출본 순으로 무겁게 본다.
    따로 세는 이유: 긴 영상 추출본은 흔한 말이 수백 번 나와 제목에 담긴 주제를 묻어 버린다.
    docs: {"meta", "summary", "memo", "extract"}"""
    words = _query_words(query)
    head = _bm25(words, [f"{d['meta'].get('title') or ''}\n{' '.join(d['meta'].get('tags') or [])}\n{d['memo']}" for d in docs])
    summary, extract = (_bm25(words, [d[k] for d in docs]) for k in ("summary", "extract"))
    return [(3 * sum(h) + sum(s) + 0.3 * sum(e), sum(1 for x, y in zip(h, s) if x or y) / max(1, len(words)))
            for h, s, e in zip(head, summary, extract)]


def _rank_notes(query: str, docs: list[dict], graph: dict) -> list[tuple[float, dict]]:
    """질문에 맞는 노트를 높은 점수부터 (0점은 빼고). 메모 링크·묶음으로 이어진 노트가 높은 점수를 받으면 조금 따라 올라간다."""
    scores = {d["meta"]["id"]: s for d, (s, _) in zip(docs, _score_notes(query, docs))}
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
    """질문에 쓸 수 있는 노트 (요약이나 추출본이 있는 것). '추출부터 다시'의 바꾸기가 덜 끝난 노트는
    원문과 요약이 서로 다른 판일 수 있어 뺀다."""
    docs = []
    for m in list_notes():
        d = config.NOTES_DIR / m["id"]
        with swap_lock:   # 표시 확인과 요약·원문 읽기를 바꾸기와 겹치지 않게 한꺼번에
            if swap_state(m["id"]):
                continue
            summary, extract = _read_cached(d / "summary.md"), _read_cached(d / "extract.md")
        if summary or extract:
            docs.append({"meta": m, "summary": summary, "extract": extract, "memo": _read_cached(d / "memo.md")})
    return docs


_PASSAGE_MAX = 2500   # 문단 하나에서 넣는 최대 글자 수 (문단 구분 없이 긴 글 대비)


def _passages(text: str, q: set[str], limit: int) -> str:
    """긴 원문에서 질문 낱말이 나오는 문단과 그 앞뒤 문단(+ 그 문단이 속한 머리글)을 골라 원문 순서대로
    limit자 안에서 돌려준다. 앞에서부터 자르면 원문 끝에만 있는 근거가 빠지기 때문. 맞는 문단이 없으면 앞부분."""
    if len(text) <= limit:
        return text
    paras = [p for p in re.split(r"\n\s*\n", text) if p.strip()]
    heading, cur = [], None
    for i, p in enumerate(paras):
        if p.lstrip().startswith("#"):
            cur = i
        heading.append(cur)
    scores = [sum(1 for t in _terms(p) if t in q) for p in paras]   # 고른 노트 몇 개에만 하므로 캐시하지 않음

    def clip(p: str) -> str:   # 너무 긴 문단은 질문 낱말이 처음 나오는 곳 주변만
        if len(p) <= _PASSAGE_MAX:
            return p
        low = p.lower()
        pos = min((low.find(t) for t in q if low.find(t) >= 0), default=0)
        s = max(0, pos - _PASSAGE_MAX // 3)
        return ("…" if s else "") + p[s:s + _PASSAGE_MAX] + ("…" if s + _PASSAGE_MAX < len(p) else "")

    picked: set[int] = set()
    used = 0

    def add(i: int | None) -> None:
        nonlocal used
        if i is None or i in picked or not 0 <= i < len(paras):
            return
        size = min(len(paras[i]), _PASSAGE_MAX) + 12   # 문단 사이 구분 표시 몫
        if used + size <= limit:
            picked.add(i)
            used += size

    for i in sorted((i for i, s in enumerate(scores) if s > 0), key=lambda i: (-scores[i], i)):
        add(i)
        if i in picked:
            add(heading[i]); add(i - 1); add(i + 1)
    if not picked:
        return text[:limit] + "\n…(이하 생략)"
    out, last = [], -1
    for i in sorted(picked):
        if i != last + 1:
            out.append("…(중략)…" if last >= 0 else "…(앞부분 생략)…")
        out.append(clip(paras[i]))
        last = i
    if last < len(paras) - 1:
        out.append("…(이하 생략)…")
    return "\n\n".join(out)[:limit]


def _fit(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:max(0, limit - 12)].rstrip() + "\n…(이하 생략)"


def _graph_context(query: str) -> tuple[str, list[dict]]:
    """(Claude에게 보낼 노트 묶음 글, 고른 노트 [{id, title}])"""
    docs, graph = _graph_docs(), link_graph()
    if not docs:
        raise UserError("아직 분석이 끝난 노트가 없습니다.")
    ranked = _rank_notes(query, docs, graph)
    chosen = [d for s, d in ranked if s >= ranked[0][0] * 0.3][:config.GRAPH_CHAT_NOTES] if ranked else []
    titles = {n["id"]: n.get("title") or n["id"] for n in graph["nodes"]}
    # 글자 수 제한은 보내는 글 전체(목록 + 머리 정보 + 요약·메모 + 원문)에 건다
    budget = config.GRAPH_CHAT_MAX_CHARS
    lines = [f"- [[{d['meta']['id']}|{_title_of(d['meta'])}]]" + "".join(f" #{t}" for t in d["meta"].get("tags") or [])
             for d in docs]
    catalog, cap = [], budget // 10   # 전체 노트 목록은 최대 1/10
    for line in lines:
        if sum(len(x) + 1 for x in catalog) + len(line) > cap:
            catalog.append(f"- …외 {len(lines) - len(catalog)}개")
            break
        catalog.append(line)
    catalog_text = "\n".join(catalog)
    budget -= len(catalog_text) + 100

    heads = {}
    for d in chosen:
        m = d["meta"]
        links = note_links(m["id"], graph)
        linked = ", ".join(f"[[{x['id']}|{titles.get(x['id'], '')}]]" for x in links["out"] + links["back"])
        tags = " ".join("#" + t for t in m.get("tags") or [])
        origin = m.get("url") or m.get("source")
        heads[m["id"]] = "\n".join([
            f"## [[{m['id']}|{_title_of(m)}]]",
            f"- 종류: {m.get('kind')} · 등록: {_day_of(m)}" + (f" · 출처: {origin}" if origin else ""),
            *([f"- 태그: {tags}"] if tags else []), *([f"- 연결된 노트: {_fit(linked, 600)}"] if linked else [])])
        budget -= len(heads[m["id"]]) + 40

    # 요약·메모: 합이 남은 양의 60%를 넘으면 노트마다 같은 몫으로 자른다 (내 메모를 먼저 살림)
    memos = {d["meta"]["id"]: d["memo"].strip() for d in chosen}
    summaries = {d["meta"]["id"]: d["summary"].strip() for d in chosen}
    cap = int(max(budget, 0) * 0.6)
    if chosen and sum(len(memos[i]) + len(summaries[i]) for i in memos) > cap:
        per = cap // len(chosen)
        for i in memos:
            memos[i] = _fit(memos[i], per)
            summaries[i] = _fit(summaries[i], max(0, per - len(memos[i])))
    budget -= sum(len(memos[i]) + len(summaries[i]) + 30 for i in memos)

    # 원문 추출본: 짧은 것부터 남은 양을 고르게 나눠 넣고(남으면 다음 노트로), 넘치는 노트는
    # 질문 낱말이 나오는 문단과 그 앞뒤만 넣는다
    q = {t for word in _query_words(query) for f in word for t in _terms(f)}
    extracts: dict[str, str] = {}
    pending = sorted((d for d in chosen if d["extract"].strip()), key=lambda d: len(d["extract"]))
    for k, d in enumerate(pending):
        share = max(budget, 0) // (len(pending) - k)
        if share >= 300:
            extracts[d["meta"]["id"]] = _passages(d["extract"].strip(), q, share)
            budget -= len(extracts[d["meta"]["id"]]) + 20

    sections = []
    for d in chosen:
        i = d["meta"]["id"]
        body = [f"### 요약\n{summaries[i]}" if summaries[i] else "",
                f"### 내 메모\n{memos[i]}" if memos[i] else "",
                f"### 원문 추출본\n{extracts[i]}" if i in extracts else ""]
        sections.append(heads[i] + "\n\n" + "\n\n".join(p for p in body if p))
    notes = "\n\n---\n\n".join(sections) or "(질문과 관련된 노트를 찾지 못했다)"
    text = _inside("catalog", catalog_text) + "\n\n" + _inside("notes", notes)
    return text, [{"id": d["meta"]["id"], "title": _title_of(d["meta"])} for d in chosen]


_REFER_RE = re.compile(r"(?<!\w)(?:그|이|저)(?:거|것|건|게|중|럼)?(?:[은는이가을를도로에]|에서)?(?!\w)|번째|방금|아까|위에")


def _with_topic(message: str, chat: list[dict]) -> str:
    """이어지는 질문("그거 더 자세히", "무료야?")은 무엇을 묻는지 정한 앞 질문까지 붙여서 찾는다.
    주제가 분명한 새 질문에는 붙이지 않는다 (앞 주제의 노트가 새 주제의 노트를 밀어낸다)."""
    docs, asked = _graph_docs(), [message]
    clear = 3.6 * math.log(len(docs) + 1)   # 드문 낱말이 제목이나 요약에 나오는 질문은 이 점수를 넘는다
    for prev in [m["content"] for m in reversed(chat) if m["role"] == "user"][:3]:
        if not _REFER_RE.search(asked[-1]) and max((s for s, _ in _score_notes(asked[-1], docs)), default=0) >= clear:
            break
        asked.append(prev)
    return "\n".join(asked)


def graph_chat_stream(message: str, scope: str = "general"):
    """노트 전체를 대상으로 답한다. {"sources": [...]} → {"delta"} … → {"done", "content", "sources"}"""
    if scope not in CHAT_SCOPES:
        raise UserError(f"알 수 없는 답변 범위: {scope}")
    chat = read_graph_chat()
    context, sources = _graph_context(_with_topic(message, chat))
    yield {"sources": sources}
    prompt = context + "\n\n" + _history_block(chat) + _inside("question", message) + "\n"
    system = _prompt("graph_chat.md") + "\n\n" + _prompt(CHAT_SCOPES[scope])
    config.NOTES_DIR.mkdir(parents=True, exist_ok=True)
    answer = yield from _stream_answer(GRAPH_CHAT, config.NOTES_DIR, prompt, system,
                                       "이미 노트 전체에 대한 답변을 작성하고 있습니다.",
                                       message, _graph_chat_path(), sources=sources)
    yield {"done": True, "content": answer, "sources": sources}
