"""DeepDive Notes 로컬 웹 서버.

실행: py -m uvicorn app.main:app --port 8799
"""
import json
import re
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel

from . import pipeline, usage

STATIC = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    pipeline.start_worker()
    yield


app = FastAPI(title="DeepDive Notes", lifespan=lifespan)


@app.exception_handler(pipeline.UserError)
async def _user_error(_req: Request, e: pipeline.UserError):
    return JSONResponse({"detail": str(e)}, status_code=400)


@app.exception_handler(pipeline.NotCancellable)
async def _conflict(_req: Request, e: pipeline.NotCancellable):
    return JSONResponse({"detail": str(e)}, status_code=409)


class UrlIn(BaseModel):
    url: str
    video_height: int | None = None
    force: bool = False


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


class PresetIn(BaseModel):
    preset: str


class ChatIn(BaseModel):
    message: str


def _get(nid: str) -> dict:
    try:
        return pipeline.read_meta(nid)
    except (KeyError, FileNotFoundError):
        raise HTTPException(404, "노트를 찾을 수 없습니다")


def _get_idle(nid: str) -> dict:
    meta = _get(nid)
    if meta["status"] in ("queued", "running"):
        raise HTTPException(409, "이미 처리 중입니다")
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


@app.get("/api/notes")
def notes(q: str = "", tag: str = ""):
    return pipeline.search_notes(q, tag)


# ---------- 생성 ----------

@app.post("/api/notes")
def create(body: UrlIn):
    url = body.url.strip()
    if not re.match(r"^https?://\S+$", url):
        raise HTTPException(400, "http(s)로 시작하는 URL을 입력하세요")
    try:
        return pipeline.create_url_note(url, video_height=body.video_height, force=body.force)
    except pipeline.Duplicate as e:
        m = e.meta
        raise HTTPException(409, {"message": "이미 등록된 콘텐츠입니다",
                                  "existing": {"id": m["id"], "title": m.get("title"), "status": m.get("status")}})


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
    meta = _get(nid)
    return {
        **meta,
        "video_id": pipeline.youtube_id(meta["url"]) if meta.get("kind") == "video" else None,
        "queue_position": pipeline.queue_position(nid),
        "summary": pipeline.read_text(nid, "summary.md"),
        "extract": pipeline.read_text(nid, "extract.md"),
        "chat": pipeline.read_chat(nid),
    }


@app.patch("/api/notes/{nid}")
def rename(nid: str, body: TitleIn):
    _get(nid)
    return pipeline.rename_note(nid, body.title)


@app.delete("/api/notes/{nid}")
def delete(nid: str):
    _get(nid)
    return pipeline.delete_note(nid)


@app.post("/api/notes/{nid}/retry")
def retry(nid: str):
    _get_idle(nid)
    return pipeline.retry(nid)


@app.post("/api/notes/{nid}/resummarize")
def resummarize(nid: str, body: PresetIn):
    _get_idle(nid)
    return pipeline.resummarize(nid, body.preset)


@app.post("/api/notes/{nid}/cancel")
def cancel(nid: str):
    _get(nid)
    return pipeline.cancel(nid)


@app.post("/api/notes/{nid}/abort")
def abort(nid: str):
    _get(nid)
    return pipeline.abort(nid)


@app.post("/api/notes/{nid}/chat/stream")
def chat_stream(nid: str, body: ChatIn):
    """Server-Sent Events: data: {"delta"} … data: {"done", "content"} 또는 data: {"error"}"""
    _get(nid)
    msg = body.message.strip()
    if not msg:
        raise HTTPException(400, "질문을 입력하세요")

    def events():
        try:
            for ev in pipeline.chat_stream(nid, msg):
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
        except Exception as e:
            yield f"data: {json.dumps({'error': str(e)}, ensure_ascii=False)}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
