"""DeepDive Notes 로컬 웹 서버.

실행: py -m uvicorn app.main:app --port 8799
"""
import json
import queue
import re
import tempfile
import threading
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from . import config, export_obsidian, guide, installed, pipeline, sync, toolbox, transfer, usage, village, voyage

STATIC = Path(__file__).parent / "static"


def _code_time() -> int:
    """앱 코드가 마지막으로 바뀐 때. 켤 때와 다르면 업데이트를 받고 아직 다시 켜지 않은 것이다."""
    return max(p.stat().st_mtime_ns for p in Path(__file__).parent.glob("*.py"))


STARTED_CODE = _code_time()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    pipeline.on_idle = guide.on_idle
    pipeline.start_worker()
    voyage.recover()
    yield
    pipeline.shutdown()   # 실행 중인 agy·claude·ffmpeg를 남기지 않는다
    guide.stop()
    voyage.stop()


app = FastAPI(title="DeepDive Notes", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


def _hostname(value: str) -> str:
    """'127.0.0.1:8799' / '[::1]:8799' / 'http://localhost:8799' → 호스트 이름만."""
    if "//" not in value:
        value = "//" + value
    return (urlparse(value).hostname or "").lower()


@app.middleware("http")
async def _local_only(request: Request, call_next):
    """로컬 전용 서버 보호.
    - Host 검사: 외부 도메인을 127.0.0.1로 돌려 이 서버를 읽는 DNS 리바인딩을 막는다.
    - Origin 검사: 다른 사이트가 숨은 폼·fetch로 상태 변경 요청(다시 시도·중단·삭제 등)을 보내는 CSRF를 막는다.
      (브라우저는 다른 사이트에서 보낸 POST에 Origin을 붙인다)"""
    if _hostname(request.headers.get("host", "")) not in config.ALLOWED_HOSTS:
        return JSONResponse({"detail": "허용되지 않은 호스트로 들어온 요청입니다"}, status_code=403)
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("origin")
        cross = (origin is not None and _hostname(origin) not in config.ALLOWED_HOSTS) \
            or request.headers.get("sec-fetch-site") in ("cross-site", "same-site")
        if cross:
            return JSONResponse({"detail": "다른 사이트에서 보낸 요청은 받지 않습니다"}, status_code=403)
    res = await call_next(request)
    if not request.url.path.startswith("/api/"):   # 업데이트한 뒤 브라우저가 저장해 둔 예전 화면을 쓰지 않게 매번 확인시킨다
        res.headers["Cache-Control"] = "no-cache"
    return res


@app.exception_handler(pipeline.UserError)
async def _user_error(_req: Request, e: pipeline.UserError):
    return JSONResponse({"detail": str(e)}, status_code=400)


@app.exception_handler(pipeline.MemoConflict)
async def _memo_conflict(_req: Request, e: pipeline.MemoConflict):
    return JSONResponse({"detail": {"message": str(e), "conflict": {"text": e.text, "version": e.version}}},
                        status_code=409)


@app.exception_handler(pipeline.NotCancellable)
async def _conflict(_req: Request, e: pipeline.NotCancellable):
    return JSONResponse({"detail": str(e)}, status_code=409)


class UrlIn(BaseModel):
    url: str
    video_height: int | None = None
    force: bool = False
    follow_original: bool = True   # 쇼츠면 원본·롱폼 영상도 찾아 함께 분석


class TextIn(BaseModel):
    text: str
    title: str = ""


class FileIn(BaseModel):
    filename: str
    data: str          # base64
    title: str = ""


class BundleIn(BaseModel):
    note_ids: list[str]
    preset: str = "compare"


class ReportIn(BaseModel):
    days: int = 7


class TitleIn(BaseModel):
    title: str


class ExportIn(BaseModel):
    dir: str
    sub: str = "DeepDive"
    index: bool = True
    extract: bool = True
    note_chat: bool = False
    graph_chat: bool = False
    toolbox: bool = True


class ToolIn(BaseModel):
    key: str
    star: bool | None = None
    status: str | None = None
    memo: str | None = None
    type: str | None = None
    theme: str | None = None


class VillageIn(BaseModel):
    do: str
    key: str = ""
    id: str = ""
    type: str = ""
    zone: str = ""
    n: int | None = None


class ShipIn(BaseModel):
    zone: str


class ToolPromptIn(BaseModel):
    keys: list[str]
    target: str = "claude"


class TagsIn(BaseModel):
    tags: list[str]


class TagRenameIn(BaseModel):
    old: str
    new: str = ""


class PresetIn(BaseModel):
    preset: str


class ChatIn(BaseModel):
    message: str
    scope: Literal["source", "general"] = "general"   # 원문만 / 원문 + 일반 지식


class MemoIn(BaseModel):
    text: str
    base: str | None = None     # 화면이 마지막으로 본 메모의 판 (다른 탭에서 먼저 바뀌었는지 확인용)
    client: str | None = None   # 탭 id
    seq: int | None = None      # 그 탭의 저장 순번 (늦게 도착한 옛 저장 요청 무시용)


def _get(nid: str) -> dict:
    try:
        meta = pipeline.read_meta(nid)
        if not pipeline._meta_ok(meta, nid):
            raise ValueError(nid)
        return meta
    except (KeyError, FileNotFoundError):
        if pipeline.is_trashed(nid):   # 화면이 '휴지통에 있음 · 복구'를 보여 줄 수 있게
            raise HTTPException(404, {"message": "휴지통에 있는 노트입니다", "trashed": True})
        raise HTTPException(404, "노트를 찾을 수 없습니다")
    except ValueError:   # JSON·글자 인코딩이 깨졌거나 필수 항목이 이상함 (목록에서도 빠져 있다)
        raise HTTPException(409, f"노트 정보가 깨져 열 수 없습니다. notes/{nid}/meta.json을 확인해 주세요 (파일은 지우지 않았습니다)")


def _get_idle(nid: str, reextracting: bool = False) -> dict:
    meta = _get(nid)
    # 실제 대기열·처리 중인지로 본다. 파일의 상태만 보면, 실패를 기록하지 못해 '처리 중'으로 남은 노트를
    # 다시 시도할 수 없다 (그런 노트는 스케줄러가 곧 실패로 돌리지만, 그 전에도 다시 시도할 수 있게)
    if pipeline.is_busy(nid):
        raise HTTPException(409, "이미 처리 중입니다")
    # '추출부터 다시'의 새 원문·요약 바꾸기가 덜 끝난 노트: 섞이지 않도록 끝날 때까지 다른 작업을 막는다
    swap = pipeline.swap_state(nid)
    if swap == "pending":
        raise HTTPException(409, "이전 '추출부터 다시' 결과를 맞추는 중입니다. 파일 잠금이 풀리면 자동으로 끝납니다")
    if swap == "broken" and not reextracting:
        raise HTTPException(409, "'추출부터 다시' 결과를 맞추지 못했습니다. '추출부터 다시'를 눌러 원문·요약을 새로 만들어 주세요")
    return meta


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/usage")
def usage_info(refresh: bool = False):
    return usage.get_usage(force=refresh)


@app.get("/api/presets")
def presets():
    return [{"key": k, "label": v["label"], "scope": v["scope"]} for k, v in pipeline.PRESETS.items()]


@app.get("/api/settings")
def settings():
    """화면이 미리 알아야 하는 서버 설정 (업로드 전에 크기를 확인하는 데 씀)."""
    return {"upload_max_mb": config.UPLOAD_MAX_MB, "restart": _code_time() != STARTED_CODE}


@app.get("/api/notes")
def notes(q: str = "", tag: str = ""):
    return pipeline.search_notes(q, tag)


@app.get("/api/broken-notes")
def broken_notes():
    """노트 정보(meta.json)가 깨져 목록에서 뺀 노트 폴더 이름."""
    return pipeline.broken_notes()


# ---------- 생성 ----------

@app.post("/api/notes")
def create(body: UrlIn):
    url = body.url.strip()
    if not re.match(r"^https?://\S+$", url):
        raise HTTPException(400, "http(s)로 시작하는 URL을 입력하세요")
    try:
        parts = urlparse(url)
        ok = bool(parts.hostname) and parts.port != 0   # .port: ':xyz'·':70000'처럼 잘못된 포트면 ValueError
    except ValueError:   # 'http://[::1'처럼 대괄호·포트가 잘못된 주소
        ok = False
    if not ok:
        raise HTTPException(400, "주소 형식이 올바르지 않습니다. 브라우저 주소창의 주소를 그대로 복사해 넣으세요")
    try:
        return pipeline.create_url_note(url, video_height=body.video_height, force=body.force,
                                        follow_original=body.follow_original)
    except pipeline.Duplicate as e:
        m = e.meta
        raise HTTPException(409, {"message": str(e),
                                  "existing": {"id": m["id"], "title": pipeline._title_of(m), "status": m.get("status"),
                                               "swap": e.swap}})


@app.post("/api/notes/text")
def create_text(body: TextIn):
    return pipeline.create_text_note(body.title, body.text)


@app.post("/api/notes/file")
def create_file(body: FileIn):
    return pipeline.create_file_note(body.filename, body.data, body.title)


@app.post("/api/bundles")
def create_bundle(body: BundleIn):
    return pipeline.create_bundle(body.note_ids, body.preset)


@app.post("/api/reports/weekly")
def weekly_report(body: ReportIn):
    return pipeline.create_weekly_report(max(1, min(body.days, 90)))


# ---------- 노트 ----------

@app.get("/api/notes/{nid}")
def detail(nid: str):
    with pipeline.swap_lock:   # 노트 정보·상태·요약·원문이 한 판이 되게 ('추출부터 다시'의 바꾸기와 겹치지 않게) 함께 읽는다
        meta = _get(nid)
        swap, summary, extract = pipeline.read_pair(nid)
    memo = (pipeline.read_text(nid, "memo.md") or "").rstrip()
    asking = pipeline.pending_question(nid)   # 대화보다 먼저 읽는다: 그사이 답변이 끝나도 저장된 답이 빠지지 않게
    return {
        **meta,
        "completed_note": pipeline.completed_note_for(meta),
        "video_id": pipeline.youtube_id(meta.get("url")) if meta.get("kind") == "video" else None,
        "queue_position": pipeline.queue_position(nid),
        "busy": pipeline.is_busy(nid),   # 파일엔 '처리 중'인데 실제로는 아닌(멈춘) 노트를 화면이 알아보게
        "swap": swap,   # '추출부터 다시' 결과를 맞추는 중(pending)·못 맞춤(broken)
        "damaged": pipeline.damaged_files(nid),   # 있기는 한데 글자가 깨져 읽을 수 없는 파일 이름
        "summary": summary,
        "extract": extract,
        "chat": pipeline.read_chat(nid) + asking,
        "memo": memo or None,
        "memo_version": pipeline.memo_version(memo),
        "links": pipeline.note_links(nid),
        "extra_links": pipeline.extra_links(meta),   # 영상 설명·댓글 속 링크 (+ 이미 만든 노트)
    }


@app.get("/api/notes/{nid}/status")
def note_status(nid: str):
    """처리 중 진행 상황만 (요약·추출본·채팅 본문 없이). 화면이 1.5~3초마다 묻는다.
    has_summary·has_extract·memo_version이 바뀌면 화면이 전체(/api/notes/{id})를 다시 받는다."""
    meta = _get(nid)
    memo = (pipeline.read_text(nid, "memo.md") or "").rstrip()

    def has(name: str) -> bool:   # 상세 응답의 !!summary·!!extract와 같은 뜻 (빈 파일·깨진 파일 = 없음)
        return bool(pipeline._read_cached(config.NOTES_DIR / nid / name).strip())
    return {
        **meta,
        "video_id": pipeline.youtube_id(meta.get("url")) if meta.get("kind") == "video" else None,
        "queue_position": pipeline.queue_position(nid),
        "busy": pipeline.is_busy(nid),   # 파일엔 '처리 중'인데 실제로는 아닌(멈춘) 노트를 화면이 알아보게
        "swap": pipeline.swap_state(nid),   # '추출부터 다시' 결과를 맞추는 중(pending)·못 맞춤(broken)
        "memo_version": pipeline.memo_version(memo),
        "has_summary": has("summary.md"),
        "has_extract": has("extract.md"),
    }


@app.put("/api/notes/{nid}/memo")
def save_memo(nid: str, body: MemoIn):
    _get(nid)
    return pipeline.save_memo(nid, body.text, body.base, body.client, body.seq)


@app.get("/api/graph")
def graph():
    return pipeline.link_graph()


_END = object()


def _in_background(gen):
    """gen을 별도 스레드에서 끝까지 돌리고 나오는 이벤트를 넘겨준다.
    브라우저 연결이 끊기면(중단 버튼·새로고침) 서버는 응답 생성기를 그냥 버리는데, 그러면 생성기 안의
    정리 코드(finally: '답변 중' 표시 해제 등)가 한참 동안 실행되지 않아 다음 질문이 "이미 답변 중"으로
    막혔다. 스레드가 끝까지 돌리면 정리·기록이 항상 실행된다 (중단은 stop으로 프로세스를 끊어서 한다)."""
    q: queue.Queue = queue.Queue()

    def run():
        try:
            for ev in gen:
                q.put(ev)
        except Exception as e:
            q.put(e)
        finally:
            q.put(_END)

    threading.Thread(target=run, daemon=True).start()
    while (item := q.get()) is not _END:
        if isinstance(item, Exception):
            raise item
        yield item


def _sse(gen):
    """Server-Sent Events: data: {"delta"} … data: {"done", "content"} 또는 data: {"error"}"""
    def events():
        try:
            for ev in _in_background(gen):
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
        except Exception as e:
            yield f"data: {json.dumps({'error': str(e)}, ensure_ascii=False)}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def _question(body: "ChatIn") -> str:
    msg = body.message.strip()
    if not msg:
        raise HTTPException(400, "질문을 입력하세요")
    return msg


# ---------- 그래프 채팅 (노트 전체에 대한 질문) ----------

@app.get("/api/graph/chat")
def graph_chat():
    asking = pipeline.pending_question(pipeline.GRAPH_CHAT)
    return pipeline.read_graph_chat() + asking


@app.delete("/api/graph/chat")
def graph_chat_clear():
    return pipeline.clear_graph_chat()


@app.post("/api/graph/chat/stop")
def graph_chat_stop():
    return pipeline.stop_chat(pipeline.GRAPH_CHAT)


@app.post("/api/graph/chat/stream")
def graph_chat_stream(body: ChatIn):
    """첫 이벤트로 {"sources": [고른 노트]}를 보낸 뒤 답변을 흘려보낸다."""
    return _sse(pipeline.graph_chat_stream(_question(body), body.scope))


@app.patch("/api/notes/{nid}")
def rename(nid: str, body: TitleIn):
    _get(nid)
    return pipeline.rename_note(nid, body.title)


@app.get("/api/export/obsidian")
def export_settings():
    """마지막으로 쓴 폴더·선택과 결과."""
    s = export_obsidian.settings()
    s.pop("files", None)   # 이 앱이 쓴 파일 목록은 화면에 필요 없다
    return s


@app.post("/api/export/obsidian")
def export_run(body: ExportIn):
    return export_obsidian.export(body.dir, sub=body.sub, extract=body.extract, note_chat=body.note_chat,
                                  graph_chat=body.graph_chat, index=body.index, toolbox=body.toolbox)


@app.get("/api/transfer")
def transfer_export():
    path, count, skipped = transfer.export_zip()
    return FileResponse(path, media_type="application/zip", filename=f"deepdive-notes-{date.today():%Y%m%d}.zip",
                        headers={"X-Notes": str(count), "X-Skipped": str(skipped)},
                        background=BackgroundTask(path.unlink, missing_ok=True))


@app.post("/api/transfer")
async def transfer_import(request: Request):
    """본문이 zip 파일 그대로다."""
    with tempfile.TemporaryFile() as f:
        async for chunk in request.stream():
            f.write(chunk)
        f.seek(0)
        return await run_in_threadpool(transfer.import_zip, f)


@app.get("/api/sync")
def sync_status():
    return sync.status()


@app.post("/api/sync")
def sync_run():
    """notes 폴더를 내 비공개 GitHub 저장소와 맞춘다."""
    return sync.run()


class PickIn(BaseModel):
    dir: str = ""


@app.get("/api/toolbox")
def toolbox_list():
    """노트 요약에 나온 스킬·플러그인·MCP·GitHub 저장소 (+ 내가 붙인 ⭐·상태·메모)."""
    return {"items": installed.mark(toolbox.collect()), "statuses": toolbox.STATUSES, "types": toolbox.TYPES,
            "themes": toolbox.THEMES, "theme_icons": toolbox.THEME_ICONS, "user_ok": toolbox.user_file_ok()}


@app.get("/api/toolbox/search")
def toolbox_search(q: str = ""):
    """찾는 말에 맞는 도구의 key를 맞는 순서로 (Claude·Codex가 플러그인으로 찾을 때와 같은 찾기)."""
    return {"keys": [it["key"] for it in toolbox.search(q, toolbox.collect())]}


@app.get("/api/guide")
def guide_get():
    """사용법 모음: 노트에서 뽑아 둔 AI 도구의 명령·요령 (+ 아직 읽지 않은 노트 수와 모으는 중인지)."""
    return guide.guide()


@app.post("/api/guide/collect")
def guide_collect():
    """아직 읽지 않은 노트를 Claude가 읽고 카드를 뽑는다 (뒤에서 돌고, 진행은 /api/guide로 본다)."""
    return guide.start()


@app.post("/api/guide/stop")
def guide_stop():
    guide.stop()
    return {"ok": True}


@app.get("/api/village")
def village_get():
    """픽셀 마을: 창고 도구에 이 PC에 설치했는지와 사용 횟수를 붙이고, 코인·꾸미기 상태를 함께 준다"""
    return village.village()


@app.post("/api/village")
def village_act(body: VillageIn):
    """수입 받기(collect)·건물 올리기(upgrade)·꾸미기 놓기/옮기기/치우기(place·move·remove)·부탁 보상(claim)"""
    return village.act(body.do, key=body.key, id=body.id, type=body.type, zone=body.zone, n=body.n)


@app.get("/api/village/ship")
def ship_get():
    """탐험선이 무엇을 하는 중인가 {step: 빈 글이면 항구에 있다, error}"""
    return voyage.state()


@app.post("/api/village/ship")
def ship_sail(body: ShipIn):
    """탐험선을 보낸다: 코인을 내고, GitHub에서 찾은 새 도구 하나를 Claude가 골라 창고에 넣는다 (뒤에서 돈다)."""
    return voyage.start(body.zone)


@app.delete("/api/village/ship")
def ship_recall():
    voyage.stop()
    return voyage.state()


@app.put("/api/toolbox")
def toolbox_save(body: ToolIn):
    return toolbox.save_user(body.key, star=body.star, status=body.status, memo=body.memo, type=body.type,
                             theme=body.theme)


@app.delete("/api/toolbox")
def toolbox_drop(key: str):
    """밖에서 찾아 넣은 도구를 창고에서 뺀다 (노트에 나온 도구는 노트를 따라가므로 그대로다)."""
    return toolbox.save_user(key, found=[])


@app.post("/api/toolbox/prompt")
def toolbox_prompt(body: ToolPromptIn):
    """고른 항목 → Claude Code·Codex에 붙여 넣을 설치 요청문 (테마별)."""
    return toolbox.install_prompt(body.keys, body.target)


@app.post("/api/export/pick-folder")
def export_pick_folder(body: PickIn):
    """이 컴퓨터에 Windows 폴더 선택 창을 띄운다 (localhost 전용 앱이라 가능). 취소하면 dir = null."""
    return {"dir": export_obsidian.pick_folder(body.dir)}


@app.put("/api/notes/{nid}/tags")
def save_tags(nid: str, body: TagsIn):
    _get(nid)
    return pipeline.set_tags(nid, body.tags)


@app.post("/api/tags/rename")
def tag_rename(body: TagRenameIn):
    """모든 노트에서 태그 이름 바꾸기 (이미 있는 이름이면 합치기, 빈 이름이면 빼기)."""
    return pipeline.rename_tag(body.old, body.new)


@app.delete("/api/notes/{nid}")
def delete(nid: str):
    """휴지통으로 옮긴다 (복구 가능)."""
    _get(nid)
    return pipeline.delete_note(nid)


# ---------- 휴지통 ----------

@app.get("/api/trash")
def trash():
    return {"notes": pipeline.list_trash(), "days": config.TRASH_DAYS}


@app.post("/api/trash/{nid}/restore")
def trash_restore(nid: str):
    try:
        return pipeline.restore_note(nid)
    except KeyError:
        raise HTTPException(404, "휴지통에 없는 노트입니다")


@app.delete("/api/trash/{nid}")
def trash_purge(nid: str):
    try:
        return pipeline.purge_note(nid)
    except KeyError:
        raise HTTPException(404, "휴지통에 없는 노트입니다")


@app.delete("/api/trash")
def trash_empty():
    return pipeline.empty_trash()


@app.post("/api/notes/{nid}/retry")
def retry(nid: str):
    # 깨진 표시 파일 노트의 '추출부터 다시'가 (YouTube 차단·한도 등으로) 기다리는 중이면 '지금 다시 시도'로 이어 간다.
    # 기다리는 중일 때만: 깨진 노트가 처리되는 건 사용자가 누른 '추출부터 다시'뿐이고, 그때 남은 extract.next.md를
    # 지우고 시작하므로 그 뒤의 파일만 있다. (깨지기 전의 덜 만든 extract.next.md로 요약하면 안 된다)
    meta = _get(nid)
    _get_idle(nid, reextracting=meta.get("status") == "waiting" and bool(meta.get("reextracting")))
    # 직접 누른 다시 시도는 YouTube 차단 자동 재시도 횟수를 처음부터 다시 센다 (스케줄러의 재시도는 이어서 셈)
    return pipeline.retry(nid, **dict.fromkeys(pipeline.RETRY_COUNTERS))


@app.post("/api/notes/{nid}/resummarize")
def resummarize(nid: str, body: PresetIn):
    _get_idle(nid)
    return pipeline.resummarize(nid, body.preset)


class ReextractIn(BaseModel):
    video_height: Literal[480, 720] | None = None   # 영상 화질을 바꿔 다시 내려받을 때


@app.post("/api/notes/{nid}/reextract")
def reextract(nid: str, body: ReextractIn | None = None):
    _get_idle(nid, reextracting=True)
    return pipeline.reextract(nid, body.video_height if body else None)


@app.post("/api/notes/{nid}/video-extras")
def video_extras(nid: str):
    """영상은 다시 받지 않고 설명란·고정 댓글만 가져와 추출본에 붙인 뒤 다시 요약한다."""
    _get_idle(nid)
    return pipeline.refresh_video_extras(nid)


@app.post("/api/notes/{nid}/cancel")
def cancel(nid: str):
    _get(nid)
    return pipeline.cancel(nid)


@app.post("/api/notes/{nid}/abort")
def abort(nid: str):
    _get(nid)
    return pipeline.abort(nid)


@app.post("/api/notes/{nid}/chat/stop")
def chat_stop(nid: str):
    _get(nid)
    return pipeline.stop_chat(nid)


@app.post("/api/notes/{nid}/chat/stream")
def chat_stream(nid: str, body: ChatIn):
    _get(nid)
    return _sse(pipeline.chat_stream(nid, _question(body), body.scope))
