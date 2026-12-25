"""노트 옮기기: 노트를 zip 하나로 내보내고, 다른 PC의 앱에서 가져온다. AI를 쓰지 않는다.

가져올 때 이미 있는 노트는 건드리지 않는다. 도구 창고의 내 표시(⭐·상태·메모)도 여기에 없는 것만 더한다.
"""
import json
import os
import re
import shutil
import tempfile
import uuid
import zipfile
from pathlib import Path

from . import config, pipeline as P, toolbox

# 옮기는 파일. 받아 둔 영상, 처리 중 임시 파일은 넣지 않는다
_FILE = re.compile(r"meta\.json|summary\.md|extract\.md|memo\.md|guide\.json|chat\.jsonl|source\.[a-z0-9]{1,5}")
_READY = ("done", "error", "cancelled")   # 대기·처리 중인 노트는 끝난 뒤에 옮긴다


def export_zip() -> tuple[Path, int, int]:
    """(임시 zip 파일, 넣은 노트 수, 처리 중이라 뺀 노트 수). 다 보낸 뒤 파일은 부른 쪽이 지운다."""
    fd, name = tempfile.mkstemp(prefix="deepdive-", suffix=".zip")
    path, count, skipped = Path(name), 0, 0
    try:
        with os.fdopen(fd, "wb") as f, zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED) as z:
            for m in P.list_notes():
                with P.swap_lock:   # 원문·요약을 바꾸는 도중의 어긋난 짝을 담지 않는다
                    if m["status"] not in _READY or P.swap_state(m["id"]):
                        skipped += 1
                        continue
                    for p in sorted(P.note_dir(m["id"]).iterdir()):
                        if _FILE.fullmatch(p.name):
                            z.write(p, f"{m['id']}/{p.name}")
                count += 1
            marks = config.NOTES_DIR / toolbox.USER_FILE
            if marks.exists():
                z.write(marks, toolbox.USER_FILE)
        if not count:
            raise P.UserError("내보낼 노트가 없습니다")
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path, count, skipped


def _usable(d: Path) -> bool:
    """가져온 노트 정보가 온전한지. 웹 주소가 아닌 링크는 지운다 (받은 파일의 링크를 화면에서 누를 수 있으므로)."""
    try:
        meta = P._load(d / "meta.json")
    except (OSError, ValueError):
        return False
    if not P._meta_ok(meta, d.name) or meta["status"] not in _READY:
        return False
    web = lambda u: isinstance(u, str) and u.startswith(("http://", "https://"))
    if meta.get("url") and not web(meta["url"]):
        meta["url"] = None
    if isinstance(meta.get("extra_links"), list):
        meta["extra_links"] = [x for x in meta["extra_links"] if isinstance(x, dict) and web(x.get("url"))]
    P._write_atomic(d / "meta.json", json.dumps(meta, ensure_ascii=False, indent=2))
    return True


def import_zip(file) -> dict:
    """added: 새로 넣음 · existing: 이미 있어 그대로 둠 · bad: 깨져서 뺌 · marks: 더한 도구 창고 표시."""
    out = {"added": 0, "existing": 0, "bad": 0, "marks": 0}
    try:
        z = zipfile.ZipFile(file)
    except zipfile.BadZipFile:
        raise P.UserError("zip 파일이 아닙니다. 이 앱의 '노트 내보내기'로 만든 파일을 고르세요") from None
    with z:
        notes: dict[str, dict[str, zipfile.ZipInfo]] = {}
        for info in z.infolist():
            nid, _, name = info.filename.partition("/")
            if P.NOTE_ID_RE.fullmatch(nid) and _FILE.fullmatch(name):   # 정해진 이름만 받는다 (폴더 밖에 쓰지 못하게)
                notes.setdefault(nid, {})[name] = info
        if not notes:
            raise P.UserError("노트가 들어 있지 않습니다. 이 앱의 '노트 내보내기'로 만든 파일을 고르세요")
        config.NOTES_DIR.mkdir(parents=True, exist_ok=True)
        tmp = config.NOTES_DIR / f"_import-{uuid.uuid4().hex[:8]}"   # 다 풀고 확인한 노트만 제자리로 옮긴다
        try:
            for nid, files in sorted(notes.items()):
                dst, src = config.NOTES_DIR / nid, tmp / nid
                if dst.exists():
                    out["existing"] += 1
                    continue
                src.mkdir(parents=True)
                try:
                    for name, info in files.items():
                        with z.open(info) as r, open(src / name, "wb") as w:
                            shutil.copyfileobj(r, w)
                    ok = _usable(src)
                except (zipfile.BadZipFile, EOFError, RuntimeError):
                    ok = False
                if ok:
                    P._move_dir(src, dst)
                out["added" if ok else "bad"] += 1
            if toolbox.USER_FILE in z.namelist():
                try:
                    out["marks"] = toolbox.merge_user(json.loads(z.read(toolbox.USER_FILE)))
                except (ValueError, zipfile.BadZipFile):
                    pass
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
            P.invalidate_graph()
    return out
