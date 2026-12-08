"""Obsidian 내보내기: 노트를 Obsidian 보관함(vault) 폴더에 Markdown 파일로 쓴다 (한 방향).

<폴더>/<하위 폴더>/<제목>.md            노트 1개 = 파일 1개 (태그는 frontmatter, 메모 링크는 [[파일 이름|제목]])
<폴더>/<하위 폴더>/00 DeepDive 총괄.md   전체 목록·연결·태그별 묶음을 모은 총괄 문서 (고를 때만)
<폴더>/<하위 폴더>/원문/<제목> (원문).md   원문 추출본 (고를 때만)
<폴더>/<하위 폴더>/노트 전체 채팅.md     그래프 화면의 채팅 (고를 때만)
하위 폴더는 처음에 "DeepDive"이고, 비우면 고른 폴더에 바로 쓴다.

내보낸 파일은 frontmatter의 deepdive_id로 알아본다. 다시 내보내면 이 파일들만 덮어쓰거나(내용이 같으면 그대로 둠)
지우고, 사용자가 보관함에 직접 만든 파일은 건드리지 않는다. 내보내는 폴더 바로 아래와 원문/ 폴더만 살핀다.
"""
import json
import os
import re
import subprocess
import sys
import threading
import uuid
from datetime import datetime
from pathlib import Path

from . import config, pipeline as P

SUBDIR = "DeepDive"
EXTRACT_SUBDIR = "원문"
GRAPH_CHAT_NAME = "노트 전체 채팅"
INDEX_NAME = "00 DeepDive 총괄"   # 00: 파일 목록 맨 위에 오도록
_busy = threading.Lock()
_picking = threading.Lock()
SETTINGS_FILE = "_export.json"   # 마지막으로 쓴 폴더·선택 (notes/ 안)
MERMAID_MAX = 60   # 관계도에 그릴 노트 수 상한 (넘으면 그림은 빼고 목록만)
KIND_LABEL = {"video": "영상", "article": "기사", "pdf": "PDF", "image": "이미지", "text": "글", "bundle": "묶음"}
NAME_MAX = 80
_ID_LINE = re.compile(r'^deepdive_id:\s*"?([^"\r\n]+)"?\s*$', re.M)
_BAD_NAME = re.compile(r'[\\/:*?"<>|#^\[\]\x00-\x1f]')
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
_WIKI = re.compile(r"\[\[([^\[\]|\n]+?)(?:\|([^\[\]\n]*))?\]\]")
_TS = re.compile(r"(?<![\[!])\[((?:\d{1,2}:)?\d{1,2}:\d{2})(?:\s*[~–\-]\s*(?:\d{1,2}:)?\d{1,2}:\d{2})?\](?!\()")


# ---------- 설정 ----------

def default_dir() -> str:
    env = os.environ.get("OBSIDIAN_DIR")
    return env or str(Path.home() / "Documents" / "DeepDive Vault")


def settings() -> dict:
    s = {"dir": default_dir(), "sub": SUBDIR, "index": True, "extract": True, "note_chat": False, "graph_chat": False,
         "last": None}
    try:
        s.update(json.loads((config.NOTES_DIR / SETTINGS_FILE).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    return s


def _check_dir(raw: str) -> Path:
    raw = (raw or "").strip().strip('"')
    if not raw:
        raise P.UserError("내보낼 폴더를 입력하세요")
    dest = Path(os.path.expandvars(os.path.expanduser(raw)))
    if not dest.is_absolute():
        raise P.UserError("폴더는 C:\\ 로 시작하는 전체 경로로 입력하세요")
    dest = dest.resolve()
    for inside, why in ((config.ROOT.resolve(), "앱 폴더 안에는 내보낼 수 없습니다 (GitHub에 노트 내용이 올라갈 수 있음)"),
                        (config.NOTES_DIR.resolve(), "notes 폴더 안에는 내보낼 수 없습니다")):
        if dest == inside or inside in dest.parents:
            raise P.UserError(why)
    if dest.exists() and not dest.is_dir():
        raise P.UserError("같은 이름의 파일이 있습니다. 폴더 경로를 입력하세요")
    return dest


def _check_sub(raw: str | None) -> str:
    """하위 폴더 이름 ("DeepDive", "자료/DeepDive", 빈 값 = 고른 폴더에 바로)."""
    parts = [x.strip() for x in (raw or "").replace("\\", "/").split("/") if x.strip()]
    for x in parts:
        if (x in (".", "..") or _BAD_NAME.search(x) or len(x) > NAME_MAX or x.rstrip(" .") != x
                or x.split(".")[0].lower() in _RESERVED):
            raise P.UserError(f"하위 폴더 이름에 쓸 수 없는 글자가 있습니다: {x}")
    return "/".join(parts)


def target_folder(dir_: str, sub: str | None) -> tuple[Path, Path, str]:
    """(고른 폴더, 실제로 파일을 쓰는 폴더, 정리한 하위 폴더 이름)."""
    dest, sub = _check_dir(dir_), _check_sub(sub)
    root = dest / sub if sub else dest
    if root.parent == root:
        raise P.UserError("드라이브 맨 위에는 바로 쓸 수 없습니다. 하위 폴더 이름을 넣으세요")
    if root.exists() and not root.is_dir():
        raise P.UserError("하위 폴더 이름과 같은 파일이 있습니다")
    return dest, root, sub


# 폴더 고르기: 서버가 이 컴퓨터(localhost)에서 돌기 때문에 Windows 폴더 선택 창을 띄울 수 있다.
# 브라우저의 폴더 선택은 전체 경로를 알려 주지 않는다. tkinter는 서버 스레드에서 띄우면 불안정해서 따로 실행한다.
_PICK_SCRIPT = r"""
import json, sys, tkinter as tk
from tkinter import filedialog
r = tk.Tk(); r.withdraw(); r.attributes("-topmost", True); r.update()
p = filedialog.askdirectory(parent=r, initialdir=sys.argv[1] or None, title=sys.argv[2], mustexist=False)
print(json.dumps(p or ""))
"""


def pick_folder(initial: str = "") -> str | None:
    """폴더 선택 창을 띄워 고른 경로를 돌려준다. 취소하면 None."""
    if not _picking.acquire(blocking=False):
        raise P.UserError("폴더 선택 창이 이미 열려 있습니다. 작업 표시줄을 확인하세요")
    try:
        start = Path(os.path.expandvars(os.path.expanduser((initial or "").strip().strip('"') or default_dir())))
        while start.is_absolute() and not start.is_dir() and start.parent != start:
            start = start.parent
        try:
            r = subprocess.run([sys.executable, "-c", _PICK_SCRIPT, str(start) if start.is_dir() else "",
                                "Obsidian으로 내보낼 폴더 고르기"],
                               capture_output=True, text=True, encoding="utf-8", timeout=600)
        except (OSError, subprocess.TimeoutExpired):
            raise P.UserError("폴더 선택 창을 열 수 없습니다. 경로를 직접 입력하세요")
        if r.returncode:
            raise P.UserError("폴더 선택 창을 열 수 없습니다. 경로를 직접 입력하세요")
        try:
            picked = json.loads((r.stdout or "").strip().splitlines()[-1])
        except (ValueError, IndexError):
            picked = ""
        return str(Path(picked)) if picked else None
    finally:
        _picking.release()


# ---------- 변환 도우미 ----------

def safe_name(title: str, fallback: str) -> str:
    name = re.sub(r"\s+", " ", _BAD_NAME.sub(" ", title or "")).strip().lstrip(".")
    name = name[:NAME_MAX].rstrip(" .")
    if not name:
        name = fallback
    if name.split(".")[0].lower() in _RESERVED:
        name += "_"
    return name


def obsidian_tag(tag: str) -> str:
    """Obsidian 태그에는 글자·숫자·_·-·/만 쓸 수 있고 숫자만으로는 안 된다. 띄어쓰기는 _로, 나머지는 -로 바꾼다."""
    t = re.sub(r"\s+", "_", tag.strip().lstrip("#"))
    t = re.sub(r"[^\w/\-]", "-", t)
    t = re.sub(r"/+", "/", t).strip("/")
    if t and t.replace("/", "").isdigit():
        t = "_" + t
    return t


def _q(v) -> str:
    return json.dumps(v, ensure_ascii=False)   # JSON 문자열은 YAML에서도 그대로 읽힌다


def _frontmatter(fields: dict) -> str:
    lines = ["---"]
    for k, v in fields.items():
        if v in (None, "", []):
            continue
        if isinstance(v, list):
            lines.append(f"{k}:")
            lines += [f"  - {_q(x)}" for x in v]
        else:
            lines.append(f"{k}: {_q(v)}")
    lines.append("---")
    return "\n".join(lines) + "\n"


def _duration(sec) -> str | None:
    if not isinstance(sec, (int, float)) or sec <= 0:
        return None
    sec = int(sec)
    h, m, s = sec // 3600, sec // 60 % 60, sec % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _callout(kind: str, title: str, body: str, folded: bool = False) -> str:
    lines = [f"> [!{kind}]{'-' if folded else ''} {title}"]
    lines += [f"> {l}".rstrip() for l in body.strip("\n").split("\n")]
    return "\n".join(lines)


class _Linker:
    """[[노트ID|글자]] → [[파일 이름|글자]], 유튜브 [mm:ss] → 해당 시점 링크."""

    def __init__(self, names: dict[str, str], metas: list[dict]):
        self.names = names
        self.by_title = {}
        for m in reversed(metas):   # 제목이 같으면 최신 노트 (앱의 그래프와 같은 규칙)
            self.by_title[(m.get("title") or "").strip().lower()] = m["id"]

    def _resolve(self, target: str) -> str | None:
        target = target.strip()
        nid = target if target in self.names else self.by_title.get(target.lower())
        return self.names.get(nid) if nid else None

    def convert(self, text: str, vid: str | None = None) -> str:
        out, in_code = [], False
        for line in text.split("\n"):
            if line.lstrip().startswith(("```", "~~~")):
                in_code = not in_code
                out.append(line)
                continue
            if not in_code:
                table = line.lstrip().startswith("|")

                def wiki(m):
                    name = self._resolve(m.group(1))
                    label = (m.group(2) or "").strip().replace("|", "｜")   # 링크 글자 안의 |는 Obsidian에서 깨진다
                    if not name:
                        return label or m.group(1).strip()   # 내보내지 않은(지운) 노트는 글자만
                    if not label or label == name:
                        return f"[[{name}]]"
                    return f"[[{name}\\|{label}]]" if table else f"[[{name}|{label}]]"   # 표 안에서는 |를 이스케이프
                line = _WIKI.sub(wiki, line)
                if vid:
                    def ts(m):
                        sec = 0
                        for x in m.group(1).split(":"):
                            sec = sec * 60 + int(x)
                        return f"[{m.group(0)[1:-1]}](https://www.youtube.com/watch?v={vid}&t={sec}s)"
                    line = _TS.sub(ts, line)
            out.append(line)
        return "\n".join(out)


def _chat_md(msgs: list[dict], linker: _Linker, vid: str | None) -> str:
    parts = []
    for m in msgs:
        when = (m.get("at") or "").replace("T", " ")[:16]
        who = "🙋 질문" if m["role"] == "user" else "🤖 답변"
        parts.append(f"**{who}**{f' · {when}' if when else ''}\n\n{linker.convert(m['content'].strip(), vid)}")
    return "\n\n".join(parts)


# ---------- 파일 쓰기 ----------

def _managed(root: Path) -> dict[Path, str]:
    """이전에 내보낸 파일(frontmatter에 deepdive_id) → id. 내보내는 폴더 바로 아래와 원문/만 본다
    (하위 폴더를 비워 큰 폴더에 바로 쓸 때 그 아래를 다 뒤지지 않도록)."""
    out = {}
    if not root.exists():
        return out
    for p in [*root.glob("*.md"), *(root / EXTRACT_SUBDIR).glob("*.md")]:
        try:
            head = p.read_text(encoding="utf-8", errors="replace")[:600]
        except OSError:
            continue
        if head.startswith("---"):
            m = _ID_LINE.search(head.split("\n---", 1)[0])
            if m:
                out[p] = m.group(1)
    return out


def _write(path: Path, text: str) -> bool:
    """내용이 같으면 쓰지 않는다 (Obsidian·동기화 프로그램이 바뀐 파일만 보도록). 바꿨으면 True."""
    data = text.encode("utf-8")
    try:
        if path.read_bytes() == data:
            return False
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_bytes(data)
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return True


def _assign(base: str, used: set[str], folder: Path, managed: dict[Path, str]) -> str:
    """같은 이름이 있으면 (2), (3)… 을 붙인다. 사용자가 직접 만든 같은 이름 파일도 피한다."""
    name, i = base, 1
    while True:
        p = folder / f"{name}.md"
        if name.lower() not in used and (not p.exists() or p in managed):
            used.add(name.lower())
            return name
        i += 1
        name = f"{base} ({i})"


def export(dir_: str, sub: str | None = SUBDIR, extract: bool = True, note_chat: bool = False,
           graph_chat: bool = False, index: bool = True) -> dict:
    dest, root, sub = target_folder(dir_, sub)
    if not _busy.acquire(blocking=False):
        raise P.UserError("이미 내보내는 중입니다. 끝난 뒤 다시 누르세요")
    try:
        prev = (settings().get("last") or {}).get("folder")
        r = _export(root, extract, note_chat, graph_chat, index)
        if prev and Path(prev) != root and Path(prev).exists():
            r["prev_folder"] = prev   # 예전 위치의 파일은 지우지 않는다 (화면에서 알려 줌)
        result = {**r, "dir": str(dest), "sub": sub}
        try:
            P._write_atomic(config.NOTES_DIR / SETTINGS_FILE, json.dumps(
                {"dir": str(dest), "sub": sub, "index": index, "extract": extract, "note_chat": note_chat,
                 "graph_chat": graph_chat, "last": result}, ensure_ascii=False, indent=2))
        except OSError:
            pass
        return result
    finally:
        _busy.release()


def _export(root: Path, extract: bool, note_chat: bool, graph_chat: bool, index: bool) -> dict:
    managed = _managed(root)
    metas = sorted((m for m in P.list_notes() if (config.NOTES_DIR / m["id"] / "summary.md").exists()),
                   key=lambda m: (m.get("created_at") or "", m["id"]))
    used: set[str] = {GRAPH_CHAT_NAME.lower(), INDEX_NAME.lower()}
    names = {m["id"]: _assign(safe_name(m.get("title"), m["id"]), used, root, managed) for m in metas}
    linker = _Linker(names, metas)
    ext_used: set[str] = set()
    graph = P.link_graph()
    refs: dict[str, list[str]] = {}
    for l in graph["links"]:
        if l["type"] == "ref":
            refs.setdefault(l["source"], []).append(l["target"])

    keep: set[Path] = set()
    stats = {"notes": 0, "extracts": 0, "chats": 0, "graph_chat": False, "written": 0, "removed": 0}

    def put(path: Path, text: str) -> None:
        keep.add(path)
        if _write(path, text):
            stats["written"] += 1

    for m in metas:
        nid, name = m["id"], names[m["id"]]
        vid = P.youtube_id(m["url"]) if m.get("kind") == "video" and m.get("url") else None
        summary = P.read_text(nid, "summary.md") or ""
        memo = (P.read_text(nid, "memo.md") or "").strip()
        ext_text = P.read_text(nid, "extract.md") if extract else None
        ext_name = None
        if ext_text:
            ext_name = _assign(f"{name} (원문)", ext_used, root / EXTRACT_SUBDIR, managed)

        title = m.get("title") or name
        tags = []
        for t in m.get("tags") or []:
            ot = obsidian_tag(t)
            if ot and ot.lower() not in {x.lower() for x in tags}:
                tags.append(ot)
        preset = P.PRESETS.get(m.get("preset") or "", {}).get("label")
        fm = _frontmatter({
            "deepdive_id": nid, "title": title, "aliases": [title] if title != name else [],
            "source": m.get("url") or m.get("source"), "kind": m.get("kind"), "channel": m.get("channel"),
            "duration": _duration(m.get("duration")), "created": (m.get("created_at") or "")[:10],
            "summarized": (m.get("summarized_at") or "")[:10], "preset": preset, "tags": tags,
        })
        src = m.get("url")
        info = [f"[원본 열기]({src})" if src else (m.get("source") or ""),
                m.get("channel") and f"채널 {m['channel']}", _duration(m.get("duration")) and f"길이 {_duration(m.get('duration'))}",
                preset and f"요약 관점: {preset}", f"등록 {(m.get('created_at') or '')[:10]}",
                ext_name and f"[[{ext_name}|원문 추출본]]"]
        body = [fm, f"# {title}", "", _callout("info", "출처", " · ".join(x for x in info if x)), ""]
        if memo:
            body += [_callout("note", "✍️ 내 메모", linker.convert(memo, vid)), ""]
        body += [linker.convert(summary.strip(), vid), ""]
        conn = []
        bundled = [names[x] for x in m.get("note_ids") or [] if x in names]
        if bundled:
            conn.append("- 묶은 노트: " + " · ".join(f"[[{x}]]" for x in bundled))
        made = [names[x] for x in refs.get(nid, []) if x in names]
        if made:
            conn.append("- 설명·댓글 링크로 만든 노트: " + " · ".join(f"[[{x}]]" for x in made))
        if conn:
            body += ["## 🔗 연결", *conn, ""]
        if note_chat:
            msgs = P.read_chat(nid)
            if msgs:
                q = sum(1 for x in msgs if x["role"] == "user")
                body += [_callout("quote", f"💬 채팅 기록 (질문 {q}개)", _chat_md(msgs, linker, vid), folded=True), ""]
                stats["chats"] += 1
        put(root / f"{name}.md", "\n".join(body).rstrip() + "\n")
        stats["notes"] += 1

        if ext_name:
            efm = _frontmatter({"deepdive_id": f"{nid}/extract", "source": m.get("url") or m.get("source")})
            put(root / EXTRACT_SUBDIR / f"{ext_name}.md",
                f"{efm}> 원문 추출본 · 노트: [[{name}]]\n\n{linker.convert(ext_text.strip(), vid)}\n")
            stats["extracts"] += 1

    if graph_chat:
        msgs = P.read_graph_chat()
        if msgs:
            parts = []
            for x in msgs:
                when = (x.get("at") or "").replace("T", " ")[:16]
                if x["role"] == "user":
                    parts.append(_callout("question", f"질문{f' · {when}' if when else ''}", linker.convert(x["content"].strip())))
                else:
                    parts.append(linker.convert(x["content"].strip()) + "\n\n---")
            put(root / f"{GRAPH_CHAT_NAME}.md",
                _frontmatter({"deepdive_id": "graph-chat"}) + f"# 💬 {GRAPH_CHAT_NAME}\n\n" + "\n\n".join(parts) + "\n")
            stats["graph_chat"] = True

    stats["index"] = False
    if index and metas:
        put(root / f"{INDEX_NAME}.md", _index_md(metas, names, graph, stats["graph_chat"]))
        stats["index"] = True

    for p in managed:   # 이번에 쓰지 않은 예전 파일 = 지운 노트·바뀐 제목·끈 항목
        if p not in keep:
            try:
                p.unlink()
                stats["removed"] += 1
            except OSError:
                pass
    ext_dir = root / EXTRACT_SUBDIR
    if ext_dir.exists() and not any(ext_dir.iterdir()):
        ext_dir.rmdir()

    return {**stats, "folder": str(root), "at": datetime.now().isoformat(timespec="seconds")}


# ---------- 총괄 문서 ----------

def _cell(s: str) -> str:
    return (s or "").replace("|", "｜").replace("\n", " ")


def _index_md(metas: list[dict], names: dict[str, str], graph: dict, graph_chat: bool) -> str:
    """전체 노트 목록, 직접 연결(묶음·메모 링크·설명/댓글 링크), 태그별 묶음, 연결 없는 노트를 한 문서에 모은다."""
    links = [l for l in graph["links"] if l["source"] in names and l["target"] in names]
    tag_notes: dict[str, list[str]] = {}
    tag_label: dict[str, str] = {}
    for m in metas:
        for t in m.get("tags") or []:
            ot = obsidian_tag(t)
            if not ot:
                continue
            k = ot.lower()
            tag_label.setdefault(k, ot)
            if m["id"] not in tag_notes.setdefault(k, []):
                tag_notes[k].append(m["id"])
    shared = sorted(((k, ids) for k, ids in tag_notes.items() if len(ids) >= 2),
                    key=lambda x: (-len(x[1]), tag_label[x[0]].lower()))
    single = sorted((tag_label[k] for k, ids in tag_notes.items() if len(ids) == 1), key=str.lower)
    linked = {l["source"] for l in links} | {l["target"] for l in links}
    in_shared = {nid for _, ids in shared for nid in ids}
    alone = [m["id"] for m in metas if m["id"] not in linked and m["id"] not in in_shared]
    w = lambda nid: f"[[{names[nid]}]]"   # noqa: E731

    # 날짜는 넣지 않는다: 노트가 그대로면 다시 내보내도 이 파일이 바뀌지 않도록
    out = [_frontmatter({"deepdive_id": "index"}), "# 🗂️ DeepDive 총괄", "",
           f"노트 {len(metas)}개 · 직접 연결 {len(links)}개 · 태그 {len(tag_notes)}개", "",
           _callout("info", "이 문서", "DeepDive Notes에서 내보낼 때마다 새로 만들어집니다. 여기서 고친 내용은 다음 내보내기 때 덮어써집니다.\n"
                    "Obsidian 그래프에서 이 문서가 모든 노트와 이어져 보이는 게 거슬리면 그래프 필터에 `-file:총괄`을 넣으세요."), ""]
    if graph_chat:
        out += [f"노트 전체에 대해 나눈 채팅: [[{GRAPH_CHAT_NAME}]]", ""]

    # 관계도: 직접 연결이 있는 노트만. Obsidian은 internal-link 클래스를 붙인 노드를 눌러 그 노트로 간다
    out += ["## 🗺️ 관계도", ""]
    if not links:
        out += ["아직 직접 연결된 노트가 없습니다. 앱에서 메모에 `[[노트 제목]]`을 쓰거나 노트를 묶으면 여기에 그려집니다.", ""]
    elif len(linked) > MERMAID_MAX:
        out += [f"연결된 노트가 {len(linked)}개라 그림은 빼고 아래 목록만 둡니다.", ""]
    else:
        ids = {nid: f"n{i}" for i, nid in enumerate(m["id"] for m in metas if m["id"] in linked)}
        edge = {"bundle": "묶음", "memo": "메모", "ref": "설명·댓글"}
        lines = ["```mermaid", "graph LR"]
        lines += [f'  {ids[nid]}["{names[nid]}"]' for nid in ids]
        lines += [f'  {ids[l["source"]]} -->|{edge.get(l["type"], l["type"])}| {ids[l["target"]]}' for l in links]
        lines += [f"  class {','.join(ids.values())} internal-link;", "```"]
        out += lines + ["", "화살표: 묶음 → 묶은 노트, 메모를 쓴 노트 → 메모에서 링크한 노트, 영상 노트 → 설명·댓글 링크로 만든 노트", ""]

    out += ["## 🔗 직접 연결", ""]
    sections = [("bundle", "### 📚 묶음 (비교·주간 리포트)", "묶은 노트"),
                ("memo", "### ✍️ 메모 링크", "메모에서 링크"),
                ("ref", "### 💬 영상 설명·댓글 링크로 만든 노트", "만든 노트")]
    any_link = False
    for kind, head, what in sections:
        grouped: dict[str, list[str]] = {}
        for l in links:
            if l["type"] == kind:
                grouped.setdefault(l["source"], []).append(l["target"])
        if not grouped:
            continue
        any_link = True
        out += [head, ""]
        for src in sorted(grouped, key=lambda x: names[x].lower()):
            out.append(f"- {w(src)} → {what}: " + " · ".join(w(x) for x in grouped[src]))
        out.append("")
    if not any_link:
        out += ["없음", ""]

    out += ["## 🏷️ 태그로 이어진 노트", "", "같은 태그를 단 노트끼리 묶었습니다 (노트가 많은 태그부터).", ""]
    if shared:
        for k, ids in shared:
            out.append(f"- #{tag_label[k]} ({len(ids)}) — " + " · ".join(w(x) for x in ids))
    else:
        out.append("두 노트 이상이 함께 쓰는 태그가 없습니다.")
    out.append("")
    if single:
        out += ["한 노트에만 있는 태그: " + " ".join(f"#{t}" for t in single), ""]
    # 노트별 관계: 직접 연결(나가는 것·들어오는 것)과 비슷한 노트(같은 태그, 드문 태그일수록 앞; 앱의 관련 노트와 같은 규칙)
    via = {"bundle": "묶음", "memo": "메모", "ref": "설명·댓글"}
    rows = []
    for m in sorted(metas, key=lambda m: (m.get("created_at") or "", m["id"]), reverse=True):
        nl = P.note_links(m["id"], graph)
        conn = [f"→ {w(x['id'])} ({via.get(x['via'], x['via'])})" for x in nl["out"] if x["id"] in names]
        conn += [f"← {w(x['id'])} ({via.get(x['via'], x['via'])})" for x in nl["back"] if x["id"] in names]
        sim = [f"{w(x['id'])} ({' '.join('#' + obsidian_tag(t) for t in x['tags'] if obsidian_tag(t))})"
               for x in nl["related"] if x["id"] in names][:3]
        if conn or sim:
            rows.append(f"- {w(m['id'])}")
            if conn:
                rows.append("  - 연결: " + " · ".join(conn))
            if sim:
                rows.append("  - 비슷한 노트: " + " · ".join(sim))
    if rows:
        out += ["## 🧭 노트별 관계", "", "→ 이 노트가 가리키는 노트, ← 이 노트를 가리키는 노트. 비슷한 노트는 같은 태그가 많고 드문 태그일수록 앞에 옵니다 (최대 3개).", "",
                *rows, ""]
    if alone:
        out += ["## 🧩 아직 다른 노트와 이어지지 않은 노트", "", " · ".join(w(x) for x in alone), ""]

    out += ["## 📚 전체 노트", "", "| 노트 | 종류 | 채널·출처 | 등록 | 태그 |", "| --- | --- | --- | --- | --- |"]
    for m in sorted(metas, key=lambda m: (m.get("created_at") or "", m["id"]), reverse=True):
        src = m.get("channel") or (m.get("source") if m.get("kind") not in ("video", "article") else "")
        if not src and m.get("url"):
            src = re.sub(r"^https?://(www\.)?", "", m["url"]).split("/")[0]
        tags = " ".join(f"#{obsidian_tag(t)}" for t in m.get("tags") or [] if obsidian_tag(t))
        out.append(f"| {w(m['id'])} | {KIND_LABEL.get(m.get('kind'), m.get('kind') or '')} | {_cell(src or '')} "
                   f"| {(m.get('created_at') or '')[:10]} | {tags} |")
    return "\n".join(out).rstrip() + "\n"
