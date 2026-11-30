"""노트 저장소 + 순차 작업 큐(수집 → 추출 → 정리)."""
import json
import queue
import re
import shutil
import threading
import time
import traceback
import uuid
from datetime import datetime
from pathlib import Path

from . import config
from .clis import CliError, run_agy, run_claude

NOTE_ID_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{4}$")
YOUTUBE_RE = re.compile(r"^https?://([a-z0-9-]+\.)?(youtube\.com|youtu\.be)/", re.I)

_jobs: "queue.Queue[str]" = queue.Queue()
_pending: list[str] = []          # 큐 순서 표시용
_lock = threading.Lock()


# ---------- 노트 저장소 ----------

def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def note_dir(nid: str) -> Path:
    if not NOTE_ID_RE.match(nid):
        raise KeyError(nid)
    d = config.NOTES_DIR / nid
    if not d.is_dir():
        raise KeyError(nid)
    return d


# meta.json 읽기·쓰기는 모두 _lock 안에서 한다 (쓰는 도중 읽으면 빈 파일을 읽게 됨)
def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _save(path: Path, meta: dict) -> None:
    path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")


def read_meta(nid: str) -> dict:
    path = note_dir(nid) / "meta.json"
    with _lock:
        return _load(path)


def update_meta(nid: str, **fields) -> dict:
    path = note_dir(nid) / "meta.json"
    with _lock:
        meta = _load(path)
        meta.update(fields, updated_at=_now())
        _save(path, meta)
        return meta


def read_text(nid: str, name: str) -> str | None:
    p = note_dir(nid) / name
    return p.read_text(encoding="utf-8") if p.exists() else None


def list_notes() -> list[dict]:
    if not config.NOTES_DIR.exists():
        return []
    out = []
    with _lock:
        for d in sorted(config.NOTES_DIR.iterdir(), reverse=True):
            path = d / "meta.json"
            if NOTE_ID_RE.match(d.name) and path.exists():
                try:
                    meta = _load(path)
                except (json.JSONDecodeError, OSError):
                    continue  # 손상된 노트는 목록에서 건너뜀
                if meta.get("status") != "cancelled":
                    out.append(meta)
    return out


def queue_position(nid: str) -> int | None:
    with _lock:
        return _pending.index(nid) + 1 if nid in _pending else None


def create_note(url: str) -> dict:
    nid = f"{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:4]}"
    d = config.NOTES_DIR / nid
    d.mkdir(parents=True)
    meta = {
        "id": nid,
        "url": url,
        "kind": "video" if YOUTUBE_RE.match(url) else "article",
        "title": url,
        "status": "queued",      # queued | running | done | error | cancelled
        "stage": "대기 중",
        "error": None,
        "created_at": _now(),
        "updated_at": _now(),
    }
    with _lock:
        _save(d / "meta.json", meta)
    enqueue(nid)
    return meta


def enqueue(nid: str) -> None:
    with _lock:
        _pending.append(nid)
    _jobs.put(nid)


def retry(nid: str) -> dict:
    meta = update_meta(nid, status="queued", stage="대기 중", error=None)
    enqueue(nid)
    return meta


class NotCancellable(Exception):
    pass


def cancel(nid: str) -> dict:
    """대기 중인 작업만 취소한다. queue.Queue에서는 항목을 뺄 수 없으므로
    _pending에서만 지우고, 워커는 _pending에 없는 항목을 건너뛴다.
    - 아직 아무것도 처리되지 않은 노트 → 폴더째 삭제 (목록에서 사라짐)
    - 실패 후 '다시 시도'로 대기 중이던 노트(추출본 있음) → 실패 상태로 되돌림"""
    d = note_dir(nid)
    with _lock:
        if nid not in _pending:
            raise NotCancellable("대기 중인 작업만 취소할 수 있습니다 (이미 처리 중이거나 끝남)")
        _pending.remove(nid)
    if (d / "extract.md").exists():
        meta = update_meta(nid, status="error", stage="실패", error="다시 시도를 취소했습니다.")
        return {**meta, "deleted": False}
    with _lock:
        shutil.rmtree(d, ignore_errors=True)
    return {"id": nid, "deleted": True}


# ---------- 수집 ----------

def _prompt(name: str) -> str:
    return (config.PROMPTS_DIR / name).read_text(encoding="utf-8")


def _download_hooks(nid: str):
    """yt-dlp 진행 콜백 → meta.download에 기록 (1초에 한 번).
    영상+음성을 따로 받는 경우 두 파일을 합친 전체 진행률을 계산한다."""
    state = {"done_parts": 0, "last": 0.0}

    def progress(d: dict) -> None:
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


def _download_video(url: str, d: Path, nid: str) -> tuple[dict, Path]:
    import imageio_ffmpeg
    import yt_dlp

    progress_hook, pp_hook = _download_hooks(nid)

    h = config.VIDEO_MAX_HEIGHT
    opts = {
        # mp4(H.264)+m4a 우선, 없으면 해상도 상한 내 아무거나
        "format": (
            f"bv*[height<={h}][vcodec^=avc1]+ba[ext=m4a]"
            f"/bv*[height<={h}][ext=mp4]+ba[ext=m4a]"
            f"/b[height<={h}][ext=mp4]/bv*[height<={h}]+ba/b"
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
    files = sorted(d.glob("video.*"))
    if not files:
        raise RuntimeError("영상 다운로드 결과 파일이 없음")
    return info, files[0]


def _fmt_duration(sec) -> str:
    if not sec:
        return "알 수 없음"
    sec = int(sec)
    return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}" if sec >= 3600 else f"{sec // 60}:{sec % 60:02d}"


# ---------- 진행률 추정 ----------
# CLI는 진행률을 알려주지 않으므로, 과거 실제 소요 시간으로 예상 시간을 잡는다.
# size: analyze = 영상 길이(초), summarize = 추출본 글자 수

def _stats_path() -> Path:
    return config.NOTES_DIR / "_stats.json"


def _default_expected(kind: str, size: float) -> float:
    if kind == "analyze":
        return 30 + 0.25 * size
    if kind == "image":
        return 60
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
        path.write_text(json.dumps(stats, indent=2), encoding="utf-8")


def _start_timed_stage(nid: str, stage: str, kind: str, size: float, **fields) -> float:
    update_meta(
        nid, stage=stage, stage_started_at=_now(),
        stage_expected_sec=_expected_sec(kind, size), **fields,
    )
    return time.monotonic()


# ---------- 수집·추출 ----------

def _process_video(nid: str, d: Path, meta: dict) -> str:
    update_meta(nid, stage="영상 다운로드 중", download=None)
    info, video = _download_video(meta["url"], d, nid)
    title = info.get("title") or meta["url"]
    size = info.get("duration") or 300
    t0 = _start_timed_stage(
        nid, "영상 분석 중 (Gemini)", "analyze", size,
        title=title, channel=info.get("channel") or info.get("uploader"), duration=info.get("duration"),
    )
    try:
        prompt = _prompt("extract_video.md").replace("{video_file}", video.name)
        body = run_agy(prompt, cwd=d, timeout=config.EXTRACT_TIMEOUT)
    finally:
        if not config.KEEP_VIDEO:
            video.unlink(missing_ok=True)
    _record_elapsed("analyze", size, time.monotonic() - t0)
    header = (
        f"# {title}\n\n"
        f"- 출처: {meta['url']}\n"
        f"- 채널: {info.get('channel') or info.get('uploader') or '-'}\n"
        f"- 길이: {_fmt_duration(info.get('duration'))}\n\n---\n\n"
    )
    return header + body


def _process_article(nid: str, d: Path, meta: dict) -> str:
    import trafilatura

    update_meta(nid, stage="본문 추출 중")
    html = trafilatura.fetch_url(meta["url"])
    if not html:
        raise RuntimeError("페이지를 가져오지 못함")
    text = trafilatura.extract(html, output_format="markdown", include_tables=True, include_links=False)
    md = trafilatura.extract_metadata(html)
    site = md.sitename if md else None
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
        first_line = next((l.strip() for l in desc.splitlines() if l.strip()), "")
        title = (first_line[:80] + ("…" if len(first_line) > 80 else "")) or title
        text = desc
        if image:
            update_meta(nid, title=title, site=site, image_url=image)
            text += "\n\n" + _analyze_image(nid, d, image, desc)

    update_meta(nid, title=title, site=site)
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


def _analyze_image(nid: str, d: Path, url: str, post_text: str) -> str:
    """대표 이미지를 agy로 분석한다. 실패해도 노트 전체를 실패시키지 않고 사유만 남긴다."""
    t0 = _start_timed_stage(nid, "이미지 분석 중 (Gemini)", "image", 1)
    path = None
    try:
        path = _download_image(url, d)
        prompt = (
            _prompt("extract_image.md")
            .replace("{image_file}", path.name)
            .replace("{post_text}", post_text[:1500])
        )
        body = run_agy(prompt, cwd=d, timeout=600)
        _record_elapsed("image", 1, time.monotonic() - t0)
        return f"## 첨부 이미지 분석 (Gemini)\n\n{body}"
    except Exception as e:  # 네트워크·형식·agy 오류 모두 비치명적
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


# ---------- 정리 ----------

def _summarize(nid: str, d: Path, extract: str) -> str:
    t0 = _start_timed_stage(nid, "요약·정리 중 (Claude)", "summarize", len(extract))
    prompt = f"{_prompt('summarize.md')}\n\n<source>\n{extract}\n</source>\n"
    result = run_claude(prompt, cwd=d, timeout=config.CLAUDE_TIMEOUT)
    _record_elapsed("summarize", len(extract), time.monotonic() - t0)
    return result


def process(nid: str) -> None:
    d = note_dir(nid)
    meta = update_meta(nid, status="running", error=None)
    extract_path = d / "extract.md"
    # 재시도 시 이미 추출본이 있으면 추출을 건너뛴다
    if extract_path.exists():
        extract = extract_path.read_text(encoding="utf-8")
    else:
        extract = (_process_video if meta["kind"] == "video" else _process_article)(nid, d, meta)
        extract_path.write_text(extract, encoding="utf-8")
    summary = _summarize(nid, d, extract)
    (d / "summary.md").write_text(summary, encoding="utf-8")
    update_meta(nid, status="done", stage="완료")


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
            process(nid)
        except (CliError, RuntimeError) as e:
            _fail(nid, str(e))
        except Exception as e:  # yt-dlp 오류 등
            traceback.print_exc()
            _fail(nid, f"{type(e).__name__}: {e}")
        finally:
            _jobs.task_done()


def _fail(nid: str, msg: str) -> None:
    try:
        update_meta(nid, status="error", stage="실패", error=msg[:2000])
    except KeyError:
        pass


def start_worker() -> None:
    config.NOTES_DIR.mkdir(parents=True, exist_ok=True)
    # 이전 버전에서 '취소됨'으로 남은 노트 정리
    for d in config.NOTES_DIR.iterdir():
        try:
            if NOTE_ID_RE.match(d.name) and _load(d / "meta.json").get("status") == "cancelled":
                shutil.rmtree(d, ignore_errors=True)
        except (OSError, json.JSONDecodeError):
            pass
    # 서버가 꺼졌을 때 끝나지 않은 작업은 다시 큐에 넣는다
    for meta in reversed(list_notes()):
        if meta.get("status") in ("queued", "running"):
            update_meta(meta["id"], status="queued", stage="대기 중")
            enqueue(meta["id"])
    threading.Thread(target=_worker, daemon=True, name="deepdive-worker").start()


# ---------- 채팅 ----------

def read_chat(nid: str) -> list[dict]:
    p = note_dir(nid) / "chat.jsonl"
    if not p.exists():
        return []
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def chat(nid: str, message: str) -> dict:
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
    answer = run_claude(prompt, cwd=d, timeout=config.CLAUDE_TIMEOUT, system=_prompt("chat_system.md"))
    with _lock, (d / "chat.jsonl").open("a", encoding="utf-8") as f:
        for role, content in (("user", message), ("assistant", answer)):
            f.write(json.dumps({"role": role, "content": content, "at": _now()}, ensure_ascii=False) + "\n")
    return {"role": "assistant", "content": answer}
