"""노트 저장소 + 순차 작업 큐(수집 → 추출 → 정리) + 채팅·검색·묶음 노트."""
import base64
import json
import os
import queue
import re
import shutil
import threading
import time
import traceback
import uuid
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, urlencode, urlparse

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
_TEMP_GLOBS = ("video.*", "part*.mp4", "image.*", "*.tmp")

_jobs: "queue.Queue[str]" = queue.Queue()
_pending: list[str] = []          # 큐 순서 표시용 (여기 없는 항목은 워커가 건너뜀)
_lock = threading.Lock()
_running: dict = {"nid": None, "proc": None}
_abort: set[str] = set()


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
    (그래서 읽기는 잠금 없이 해도 반쯤 쓴 파일을 읽지 않는다)"""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    for _ in range(5):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:  # Windows: 다른 쪽이 잠깐 열고 있는 경우
            time.sleep(0.05)
    os.replace(tmp, path)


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
    key = canonical_key(url)
    return next((m for m in list_notes() if m.get("url") and canonical_key(m["url"]) == key), None)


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
    data = base64.b64decode(data_b64)
    if len(data) > config.UPLOAD_MAX_MB * 1024 * 1024:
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

def enqueue(nid: str) -> None:
    with _lock:
        _pending.append(nid)
    _jobs.put(nid)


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


def _cleanup_temp(d: Path) -> None:
    for pattern in _TEMP_GLOBS:
        for f in d.glob(pattern):
            f.unlink(missing_ok=True)


def _remove_or_restore(nid: str, reason: str) -> dict:
    """취소·중단 후 정리: 요약이 있으면 완료로, 추출까지 했으면 실패로 되돌리고, 아무 결과가 없으면 삭제."""
    d = note_dir(nid)
    _cleanup_temp(d)
    if (d / "summary.md").exists():
        return {**update_meta(nid, status="done", stage=DONE, error=None, retry_at=None, progress=None),
                "deleted": False}
    if (d / "extract.md").exists():
        return {**update_meta(nid, status="error", stage=FAILED, error=reason, retry_at=None, progress=None),
                "deleted": False}
    with _lock:
        shutil.rmtree(d, ignore_errors=True)
    return {"id": nid, "deleted": True}


def cancel(nid: str) -> dict:
    """대기(queued·waiting) 중인 작업 취소. queue.Queue에서는 항목을 뺄 수 없으므로
    _pending에서만 지우고, 워커는 _pending에 없는 항목을 건너뛴다."""
    status = read_meta(nid).get("status")
    with _lock:
        if nid in _pending:
            _pending.remove(nid)
        elif status != "waiting":
            raise NotCancellable("대기 중인 작업만 취소할 수 있습니다 (처리 중이면 '중단'을 쓰세요)")
    return _remove_or_restore(nid, "다시 시도를 취소했습니다.")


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
    return {"id": nid, "deleted": True}


def rename_note(nid: str, title: str) -> dict:
    title = title.strip()
    if not title:
        raise UserError("제목을 입력하세요")
    return update_meta(nid, title=title[:200], title_locked=True)


def _prompt(name: str) -> str:
    return (config.PROMPTS_DIR / name).read_text(encoding="utf-8")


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
        info = ydl.extract_info(url, download=True)
        captions = _save_captions(ydl, info, d)
    files = sorted(d.glob("video.*"))
    if not files:
        raise RuntimeError("영상 다운로드 결과 파일이 없음")
    return info, files[0], captions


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
    lines = []
    chapters = info.get("chapters") or []
    if chapters:
        ch = " / ".join(f"{_fmt_ts(c.get('start_time', 0))} {c.get('title', '')}" for c in chapters[:40])
        lines.append(f"- 유튜브 챕터(섹션 구분 참고용, 전체 영상 기준 시각): {ch}")
    if captions:
        rng = f" 이 조각은 전체 영상의 {_fmt_ts(segment[0])}~{_fmt_ts(segment[1])} 구간이므로 자막도 그 구간만 참고하라." \
            if segment else ""
        lines.append(
            f"- 같은 폴더의 `{captions.name}`는 유튜브 자막(자동 생성일 수 있음, 전체 영상 기준 시각)이다. "
            "이 파일도 읽어서 고유명사·전문용어 철자 확인과 잘 안 들리는 발언 보완에만 참고하라. "
            "영상에서 확인되지 않는 내용을 자막만 보고 추가하지는 마라." + rng
        )
    if segment:
        lines.append(
            f"- 이 영상 파일은 전체 영상의 {_fmt_ts(segment[0])}~{_fmt_ts(segment[1])} 구간을 잘라낸 조각이다. "
            "**타임스탬프는 이 조각 파일 기준(00:00부터)으로** 적어라 (서버가 전체 기준으로 바꾼다)."
        )
        if segment[0] > 0:
            lines.append("- 중간 구간이므로 `## 개요`는 생략하고 시간순 섹션부터 출력하라.")
    return ("\n## 참고 자료\n" + "\n".join(lines) + "\n") if lines else ""


def _agy_video(nid: str, d: Path, video: Path, info: dict, captions: Path | None,
               segment: tuple[float, float] | None = None, detail: str | None = None) -> str:
    prompt = (_prompt("extract_video.md").replace("{video_file}", video.name)
              .replace("{hints}", _video_hints(info, captions, segment)))
    size = (segment[1] - segment[0]) if segment else (info.get("duration") or 300)
    return _timed(nid, VIDEO, "analyze", size,
                  partial(run_agy, prompt, cwd=d, timeout=config.EXTRACT_TIMEOUT), detail=detail)


_TS_RE = re.compile(r"(?<![\d:.])(?:(\d{1,2}):)?(\d{1,2}):(\d{2})(?![\d:])")


def _shift_timestamps(text: str, offset: float, long: bool) -> str:
    """코드 블록 밖의 mm:ss / h:mm:ss 를 offset초만큼 뒤로 민다 (분할 추출 결과를 전체 기준으로)."""
    def shift(m: re.Match) -> str:
        h, mi, s = int(m.group(1) or 0), int(m.group(2)), int(m.group(3))
        return m.group(0) if s >= 60 else _fmt_ts(h * 3600 + mi * 60 + s + offset, long)

    out, in_code = [], False
    for line in text.split("\n"):
        if line.lstrip().startswith("```"):
            in_code = not in_code
        out.append(line if in_code else _TS_RE.sub(shift, line))
    return "\n".join(out)


def _extract_chunked(nid: str, d: Path, video: Path, info: dict, captions: Path | None) -> str:
    import imageio_ffmpeg

    ff = imageio_ffmpeg.get_ffmpeg_exe()
    duration = float(info.get("duration") or 0)
    starts = list(range(0, int(duration), int(config.CHUNK_MIN * 60)))
    if len(starts) > 1 and duration - starts[-1] < 120:
        starts.pop()  # 2분 미만 꼬리는 앞 구간에 붙인다
    long = duration >= 3600
    bodies = []
    for i, s in enumerate(starts):
        e = min(duration, starts[i + 1] + 10) if i + 1 < len(starts) else duration  # 10초 겹침
        label = f"구간 {i + 1}/{len(starts)} ({_fmt_ts(s, long)}~{_fmt_ts(e, long)})"
        part = d / f"part{i + 1}.mp4"
        p = _run([ff, "-y", "-loglevel", "error", "-ss", str(s), "-i", str(video), "-t", str(e - s),
                  "-c", "copy", "-avoid_negative_ts", "make_zero", str(part)],
                 cwd=d, timeout=600, on_start=_set_proc(nid))
        _check_abort(nid)
        if p.returncode != 0 or not part.exists():
            raise RuntimeError(f"영상 분할 실패: {(p.stderr or '').strip()[-300:]}")
        try:
            body = _agy_video(nid, d, part, info, captions, (s, e), detail=label)
        finally:
            part.unlink(missing_ok=True)
        bodies.append(f"> 🎞 {label}\n\n" + _shift_timestamps(body, s, long))
    return "\n\n".join(bodies)


def _process_video(nid: str, d: Path, meta: dict) -> str:
    _set_stage(nid, DOWNLOAD, progress="download", download=None)
    height = int(meta.get("video_height") or config.VIDEO_MAX_HEIGHT)
    info, video, captions = _download_video(meta["url"], d, nid, height)
    title = info.get("title") or meta["url"]
    duration = info.get("duration") or 0
    channel = info.get("channel") or info.get("uploader")
    update_meta(nid, title=title, channel=channel, duration=duration)
    split = duration > config.SPLIT_MIN * 60
    try:
        body = _extract_chunked(nid, d, video, info, captions) if split \
            else _agy_video(nid, d, video, info, captions)
    finally:
        if not config.KEEP_VIDEO:
            video.unlink(missing_ok=True)
        if captions:
            captions.unlink(missing_ok=True)
    extras = (["유튜브 자막을 용어 확인용으로 참고"] if captions else []) + \
             ([f"{config.CHUNK_MIN:g}분 단위로 나눠 추출"] if split else [])
    return (f"# {title}\n\n- 출처: {meta['url']}\n- 채널: {channel or '-'}\n"
            f"- 길이: {_fmt_ts(duration) if duration else '알 수 없음'}\n"
            + (f"- 추출 방식: {', '.join(extras)}\n" if extras else "")
            + f"\n---\n\n{body}")


# ---------- 기사·SNS ----------

def _process_article(nid: str, d: Path, meta: dict) -> str:
    import trafilatura

    _set_stage(nid, ARTICLE)
    html = trafilatura.fetch_url(meta["url"])
    if not html:
        raise RuntimeError("페이지를 가져오지 못함")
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
            text += "\n\n" + _analyze_image_url(nid, d, image, desc)

    update_meta(nid, title=title)
    return f"# {title}\n\n" + "\n".join(source_lines) + f"\n\n---\n\n{text}\n"


_IMAGE_EXT = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif"}


def _download_image(url: str, d: Path) -> Path:
    import urllib.request

    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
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
    prompt = (_prompt("extract_image.md").replace("{image_file}", image.name)
              .replace("{post_text}", post_text[:1500]))
    return _timed(nid, IMAGE, "image", 1, partial(run_agy, prompt, cwd=d, timeout=600))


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
    """<meta property|name="name" content="..."> 값을 줄바꿈을 살려서 읽는다."""
    from html import unescape

    for pat in (
        rf'<meta[^>]+(?:property|name)="{re.escape(name)}"[^>]*?content="([^"]*)"',
        rf'<meta[^>]+content="([^"]*)"[^>]*?(?:property|name)="{re.escape(name)}"',
    ):
        m = re.search(pat, html, re.I)
        if m:
            return unescape(m.group(1)).strip() or None
    return None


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
    if len(text) < 80 * max(1, len(pages)):  # 쪽당 평균 80자 미만 → 텍스트 층이 없거나 거의 그림
        _add_step(nid, PDF_OCR, after=PDF_TEXT)
        text = _timed(nid, PDF_OCR, "pdf", len(pages),
                      partial(run_agy, _prompt("extract_pdf.md").replace("{pdf_file}", src.name),
                              cwd=d, timeout=config.EXTRACT_TIMEOUT))
        method = "Gemini 문서 분석 (텍스트 층이 없는 PDF)"
    return (f"# {title}\n\n- 출처: 직접 올린 PDF ({meta['source']}, {len(pages)}쪽)\n"
            f"- 추출 방식: {method}\n\n---\n\n{text}\n")


# ---------- 정리 ----------

def _split_tags(text: str) -> tuple[str, list[str]]:
    matches = list(re.finditer(r"^\s*`?TAGS?\s*:\s*(.+?)`?\s*$", text, re.M | re.I))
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
    preset = meta.get("preset") or ("compare" if meta["kind"] == "bundle" else "default")
    prompt = f"{_prompt(PRESETS[preset]['file'])}{TAG_INSTRUCTION}\n\n<source>\n{extract}\n</source>\n"
    summary, tags = _split_tags(_timed(nid, SUMMARIZE, "summarize", len(extract),
                                       partial(run_claude, prompt, cwd=d, timeout=config.CLAUDE_TIMEOUT)))
    _write_atomic(d / "summary.md", summary)
    _set_stage(nid, DONE, status="done", tags=tags, preset=preset, summarized_at=_now())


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
            _pending.remove(nid)
        try:
            reset_at = _limit_reset_at(nid, read_meta(nid))
            if reset_at:
                _wait_for_reset(nid, reset_at)
                continue
            with _lock:
                _running.update(nid=nid, proc=None)
            process(nid)
        except KeyError:
            pass  # 처리 전·중에 삭제된 노트
        except Exception as e:
            if nid in _abort:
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
            _jobs.task_done()


def _fail(nid: str, msg: str) -> None:
    try:
        meta = read_meta(nid)
        # 사용량 한도 때문으로 보이면 실패 대신 초기화 후 자동 재시도 (한도 관련 오류일 때만 새로 조회)
        reset_at = _limit_reset_at(nid, meta, fresh=bool(_LIMIT_HINT.search(msg)))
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
        _cleanup_temp(d)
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
            summary = read_text(meta["id"], "summary.md") or ""
            extract = read_text(meta["id"], "extract.md") or ""
            hay = "\n".join([meta.get("title") or "", " ".join(meta.get("tags") or []), summary, extract]).lower()
            if not all(t in hay for t in terms):
                continue
            meta = {**meta, "snippet": _snippet(summary, terms[0]) or _snippet(extract, terms[0])}
        out.append(meta)
    return out


# ---------- 채팅 ----------

def read_chat(nid: str) -> list[dict]:
    p = note_dir(nid) / "chat.jsonl"
    if not p.exists():
        return []
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def chat_stream(nid: str, message: str):
    """추출본만 근거로 답한다. {"delta": 조각} … {"done": True, "content": 전체 답변}을 내보낸다."""
    d = note_dir(nid)
    extract = read_text(nid, "extract.md")
    if not extract:
        raise RuntimeError("아직 추출본이 없습니다. 분석이 끝난 뒤 질문해 주세요.")
    history = read_chat(nid)[-config.CHAT_HISTORY_TURNS * 2:]
    hist_txt = "\n\n".join(
        f"[{'사용자' if m['role'] == 'user' else '어시스턴트'}]\n{m['content']}" for m in history
    )
    prompt = (
        f"<source>\n{extract}\n</source>\n\n"
        + (f"<history>\n{hist_txt}\n</history>\n\n" if hist_txt else "")
        + f"<question>\n{message}\n</question>\n"
    )
    system = _prompt("chat_system.md")
    if read_meta(nid).get("kind") == "bundle":
        system += "\n\n" + _prompt("chat_bundle.md")
    answer = None
    for ev in stream_claude(prompt, cwd=d, system=system):
        if "delta" in ev:
            yield ev
        else:
            answer = ev["result"]
    with _lock, (d / "chat.jsonl").open("a", encoding="utf-8") as f:
        for role, content in (("user", message), ("assistant", answer)):
            f.write(json.dumps({"role": role, "content": content, "at": _now()}, ensure_ascii=False) + "\n")
    yield {"done": True, "content": answer}
