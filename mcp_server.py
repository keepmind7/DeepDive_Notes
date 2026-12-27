"""노트와 도구 창고 MCP 서버. Claude Code·Codex가 표준 입출력으로 띄운다. 8799 서버가 꺼져 있어도 된다.
쓰는 것은 save_tool뿐이다 (밖에서 찾아 쓰기로 한 도구를 notes/_toolbox.json에 넣는다).

등록: claude mcp add -s user deepdive -- py <이 파일의 전체 경로>
플러그인(plugin/)으로 등록하면 plugin/bridge.py가 도구를 부를 때마다 이 파일을 띄운다.
"""
import json
import sys

from app import config, installed, recall, toolbox
from app.redact import redact_text

# 도구 설명은 플러그인과 한 벌이다 (플러그인은 앱 폴더가 없을 때도 이것으로 답한다)
SPEC = json.loads((config.ROOT / "plugin" / "tools.json").read_text("utf-8"))


def _brief(it: dict) -> dict:
    out = {"key": it["key"], "name": it["name"], "type": it["type"], "theme": it["theme"], "url": it["url"],
           "desc": it["desc"], "status": it["status"], "star": it["star"], "memo": it["memo"], "notes": len(it["sources"]),
           "installed": it["installed"], "found_outside": it["found"][-1]["date"] if it["found"] else ""}
    return {k: v for k, v in out.items() if v}


def search_tools(query: str, type: str = "", limit: int = 8) -> dict:
    items = installed.mark(toolbox.collect())
    searched = sum(1 for i in items if not type or i["type"] == type)
    ranked = toolbox.search(query, items)
    found = [_brief(i) for i in ranked if not type or i["type"] == type][:max(1, min(int(limit), 20))]
    # 종류를 정해 찾았는데 다른 종류가 더 잘 맞으면 그것도 알린다 ('브라우저 자동화 스킬'을 찾는데 창고에는 MCP로 있는 경우)
    others = [_brief(i) for i in ranked[:3] if type and i["type"] != type]
    if others:
        todo = (f"{type}만 찾았지만 other_types에 있는 다른 종류의 도구가 더 잘 맞는다. 함께 보고, 하려는 일에 맞으면 종류가 다르다고 알리며 추천한다. "
                "자세한 것은 get_tool로 본다.")
    elif found:
        todo = ("맞는 것을 get_tool로 자세히 본다. 둘 이상이면 저장소를 열어 비교하고 하나를 골라 이유와 함께 추천한다. "
                "맞는 것이 없으면 웹에서 찾고, 사용자가 쓰기로 한 것은 save_tool로 창고에 넣는다.")
    elif not items:
        todo = "창고가 아직 비어 있다. DeepDive Notes 앱에 영상이나 기사를 넣으면 거기 나온 도구가 쌓인다고 사용자에게 알리고, 이번에는 웹에서 찾는다. 쓰기로 한 것은 save_tool로 창고에 넣는다."
    elif not searched:
        todo = f"창고에 도구 {len(items)}개가 있지만 {type} 종류는 없다. type을 빼고 다시 찾고, 그래도 없으면 웹에서 찾는다."
    else:
        todo = "이 낱말로는 나오지 않았다. 같은 뜻의 다른 말(예: 일정→캘린더 할일)로 바꿔 한 번 더 찾고, 그래도 없으면 웹에서 찾는다. 웹에서 찾아 쓰기로 한 것은 save_tool로 창고에 넣는다."
    return {"items": found, **({"other_types": others} if others else {}), "searched": searched, "next": todo}


def get_tool(key: str) -> dict:
    it = next((i for i in installed.mark(toolbox.collect()) if i["key"].lower() == key.lower()), None)
    if not it:
        raise ValueError(f"창고에 없는 key: {key}")
    return {**_brief(it), "about": toolbox.about(it["key"]), "installs": it["installs"], "notes": [{k: s[k] for k in ("title", "date", "line")} for s in it["sources"]],
            "found": it["found"]}


def search_notes(query: str, limit: int = 5, attach: bool = False, skip: list = ()) -> dict:
    """attach·skip: 채팅마다 함께 보낼 목록을 찾는다. 자동 연결(plugin/hooks/register.ts)만 쓰므로 tools.json에는 적지 않는다."""
    return recall.attach(query, skip) if attach else recall.search(query, limit)


def get_note(id: str, query: str = "") -> dict:
    return recall.read(id, query)


def save_tool(name: str, type: str, theme: str, url: str, desc: str, install: str = "", why: str = "") -> dict:
    saved = toolbox.save_found(name, type, theme, url, desc, install, why)
    return {**saved, "next": "창고에 넣었다고 사용자에게 한 줄로 알린다." if saved["new"] else "이미 창고에 있던 저장소라 고른 기록만 붙였다고 한 줄로 알린다."}


def handle(msg: dict) -> dict | None:
    """요청 하나 → 응답 하나. 알림(id 없음)에는 답하지 않는다."""
    if msg.get("id") is None:
        return None
    params, reply = msg.get("params") or {}, {"jsonrpc": "2.0", "id": msg["id"]}
    match msg.get("method"):
        case "initialize":
            asked = params.get("protocolVersion")
            result = {"protocolVersion": asked if asked in SPEC["versions"] else SPEC["versions"][0], "capabilities": {"tools": {}},
                      "serverInfo": {"name": "deepdive-notes", "version": "1.0.0"}, "instructions": SPEC["instructions"]}
        case "ping":
            result = {}
        case "tools/list":
            result = {"tools": SPEC["tools"]}
        case "tools/call":
            try:
                run = {f.__name__: f for f in (search_notes, get_note, search_tools, get_tool, save_tool)}[params.get("name")]
                text, failed = json.dumps(run(**(params.get("arguments") or {})), ensure_ascii=False, indent=1), False
            except Exception as e:
                text, failed = f"{type(e).__name__}: {e}", True
            result = {"content": [{"type": "text", "text": redact_text(text)}], "isError": failed}
        case other:
            return {**reply, "error": {"code": -32601, "message": f"Method not found: {other}"}}
    return {**reply, "result": result}


def main() -> None:
    out, sys.stdout = sys.stdout.buffer, sys.stderr   # 표준 출력에는 응답만 나가야 한다
    for line in sys.stdin.buffer:
        if line.strip():
            reply = handle(json.loads(line))
            if reply:
                out.write(json.dumps(reply, ensure_ascii=False).encode("utf-8") + b"\n")
                out.flush()


if __name__ == "__main__":
    main()
