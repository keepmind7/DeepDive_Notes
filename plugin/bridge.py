"""도구 창고 MCP 연결. start(.cmd)가 띄우고, 도구 호출만 앱 폴더의 mcp_server.py에 넘긴다.

앱을 켠 적이 없거나 앱 폴더를 옮겼어도 연결은 된다. 연결에 실패하면 Claude Code가 15분 동안 다시 붙지 않고
까닭도 보여 주지 않아서, 도구를 부를 때 무엇을 해야 하는지 답한다.
앱 위치는 부를 때마다 다시 보므로, 앱을 한 번 켜면 다시 연결하지 않아도 된다.
macOS에 딸린 Python 3.9로도 뜨도록 표준 라이브러리와 옛 문법만 쓴다.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

SPEC = json.loads((Path(__file__).parent / "tools.json").read_text("utf-8"))
START = "run.bat" if os.name == "nt" else "run.command"
app = app_root = None   # 띄워 둔 mcp_server.py와 그 앱 폴더


def call_app(line):
    """요청 한 줄을 앱의 mcp_server.py에 넘기고 그 응답을 돌려준다. 한 번 띄운 것은 이어서 쓴다."""
    global app, app_root
    try:
        root = Path((Path.home() / ".deepdive-notes").read_text("utf-8").strip())   # run.bat·run.command가 적어 둔다
    except OSError:
        raise RuntimeError("DeepDive Notes 앱을 아직 켠 적이 없다.")
    if not (root / "mcp_server.py").is_file():
        raise RuntimeError(f"앱 폴더가 없다: {root}")
    if not app or app.poll() is not None or app_root != root:
        python = root / ".venv" / "bin" / "python"   # run.command가 만든다
        if not python.exists():
            if sys.version_info < (3, 11):
                raise RuntimeError("Python 3.11 이상이 필요하다.")
            python = sys.executable
        app_root = root
        app = subprocess.Popen([str(python), "-X", "utf8", str(root / "mcp_server.py")], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               cwd=str(root), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    app.stdin.write(line.strip() + b"\n")
    app.stdin.flush()
    reply = app.stdout.readline()
    if not reply:
        raise RuntimeError("앱이 답하지 않았다.")
    return json.loads(reply)


def handle(line):
    """요청 하나 → 응답 하나. 알림(id 없음)에는 답하지 않는다."""
    msg = json.loads(line)
    if msg.get("id") is None:
        return None
    method, reply = msg.get("method"), {"jsonrpc": "2.0", "id": msg["id"]}
    if method == "initialize":
        asked = (msg.get("params") or {}).get("protocolVersion")
        return {**reply, "result": {"protocolVersion": asked if asked in SPEC["versions"] else SPEC["versions"][0],
                                    "capabilities": {"tools": {}}, "serverInfo": {"name": "deepdive-notes", "version": "1.0.0"},
                                    "instructions": SPEC["instructions"]}}
    if method == "ping":
        return {**reply, "result": {}}
    if method == "tools/list":
        return {**reply, "result": {"tools": SPEC["tools"]}}
    if method == "tools/call":
        try:
            return call_app(line)
        except Exception as e:
            text = (f"도구 창고에 연결하지 못했다. {e}\n사용자에게 이렇게 알린다: DeepDive Notes 앱 폴더의 {START}을(를) 한 번 실행하면 "
                    "이 대화에서 바로 다시 찾을 수 있다. 지금은 창고 없이 외부에서 찾는다.")
            return {**reply, "result": {"content": [{"type": "text", "text": text}], "isError": True}}
    return {**reply, "error": {"code": -32601, "message": f"Method not found: {method}"}}


def main():
    for line in sys.stdin.buffer:
        if line.strip():
            reply = handle(line)
            if reply:
                sys.stdout.buffer.write(json.dumps(reply, ensure_ascii=False).encode("utf-8") + b"\n")
                sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
