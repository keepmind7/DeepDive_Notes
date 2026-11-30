"""DeepDive Notes 로컬 웹 서버.

실행: py -m uvicorn app.main:app --port 8799
"""
import re
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from . import pipeline, usage
from .clis import CliError

STATIC = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    pipeline.start_worker()
    yield


app = FastAPI(title="DeepDive Notes", lifespan=lifespan)


class UrlIn(BaseModel):
    url: str


class ChatIn(BaseModel):
    message: str


def _get(nid: str) -> dict:
    try:
        return pipeline.read_meta(nid)
    except (KeyError, FileNotFoundError):
        raise HTTPException(404, "노트를 찾을 수 없습니다")


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/usage")
def usage_info(refresh: bool = False):
    return usage.get_usage(force=refresh)


@app.get("/api/notes")
def notes():
    return pipeline.list_notes()


@app.post("/api/notes")
def create(body: UrlIn):
    url = body.url.strip()
    if not re.match(r"^https?://\S+$", url):
        raise HTTPException(400, "http(s)로 시작하는 URL을 입력하세요")
    return pipeline.create_note(url)


@app.get("/api/notes/{nid}")
def detail(nid: str):
    meta = _get(nid)
    return {
        **meta,
        "queue_position": pipeline.queue_position(nid),
        "summary": pipeline.read_text(nid, "summary.md"),
        "extract": pipeline.read_text(nid, "extract.md"),
        "chat": pipeline.read_chat(nid),
    }


@app.post("/api/notes/{nid}/retry")
def retry(nid: str):
    meta = _get(nid)
    if meta["status"] in ("queued", "running"):
        raise HTTPException(409, "이미 처리 중입니다")
    return pipeline.retry(nid)


@app.post("/api/notes/{nid}/cancel")
def cancel(nid: str):
    _get(nid)
    try:
        return pipeline.cancel(nid)
    except pipeline.NotCancellable as e:
        raise HTTPException(409, str(e))


@app.post("/api/notes/{nid}/chat")
def chat(nid: str, body: ChatIn):
    _get(nid)
    msg = body.message.strip()
    if not msg:
        raise HTTPException(400, "질문을 입력하세요")
    try:
        return pipeline.chat(nid, msg)
    except (CliError, RuntimeError) as e:
        raise HTTPException(502, str(e))
