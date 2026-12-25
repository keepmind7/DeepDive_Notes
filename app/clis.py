"""agy / claude CLI를 subprocess로 호출한다. 구독 OAuth만 사용 (API 키 제거)."""
import json
import os
import signal
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Callable, Iterator

from . import config

OnStart = Callable[[subprocess.Popen | None], None]


class CliError(RuntimeError):
    pass


_REMOVE_ENV = (
    # 종량제(API 키) 과금 경로를 막고 구독 로그인만 쓰게 한다
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
    "GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENAI_USE_VERTEXAI",
    # Claude Code 세션 안에서 서버를 띄웠을 때의 중첩 실행 감지 회피
    "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT",
)


def _env() -> dict:
    env = os.environ.copy()
    for key in _REMOVE_ENV:
        env.pop(key, None)
    env["PYTHONUTF8"] = "1"
    # agy는 실행될 때 마지막 업데이트 확인 후 15분이 지났으면 업데이트 확인 프로세스를 따로 띄우는데,
    # 이 프로세스가 새 콘솔을 만들어 검은 창이 잠깐 떴다 사라진다 (CREATE_NO_WINDOW로도 못 막음).
    # 앱이 띄우는 agy에서는 끈다. 값은 소문자 "true"여야 한다 ("1"·"TRUE"는 무시됨, agy 1.5.26에서 확인).
    # agy 업데이트는 터미널에서 agy를 직접 실행하면 평소대로 된다.
    env.setdefault("AGY_CLI_DISABLE_AUTO_UPDATE", "true")
    return env


# Windows: 콘솔 프로그램(agy.exe·claude·taskkill)을 띄울 때 검은 콘솔 창을 만들지 않는다.
# 서버를 콘솔 없이 띄웠으면(작업 스케줄러·바로 가기·pythonw 등) 자식마다 새 콘솔 창이 잠깐 떴다 사라진다.
NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


# macOS·Linux: 터미널 창을 닫으면 오는 신호를 종료 요청으로 바꿔, 서버가 실행 중인 CLI를 정리하고 꺼지게 한다.
# CLI는 묶음(세션)이 따로라 창을 닫아도 함께 꺼지지 않고, 남으면 구독 사용량을 계속 쓴다.
if os.name != "nt" and signal.getsignal(signal.SIGHUP) == signal.SIG_DFL:
    signal.signal(signal.SIGHUP, lambda *_: signal.raise_signal(signal.SIGTERM))


def kill_tree(proc: subprocess.Popen) -> None:
    """프로세스와 그 자식들까지 종료 (agy·claude는 하위 프로세스를 띄울 수 있음)."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True,
                       creationflags=NO_WINDOW)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)   # _popen이 CLI마다 세션을 따로 만든다
        except OSError:   # 막 끝난 프로세스
            pass


def _popen(args: list[str], *, cwd: Path, stdin: bool) -> subprocess.Popen:
    try:
        return subprocess.Popen(
            args,
            cwd=cwd,
            stdin=subprocess.PIPE if stdin else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=_env(),
            creationflags=NO_WINDOW,
            start_new_session=os.name != "nt",   # macOS·Linux: 하위 프로세스까지 한 묶음으로 끝낼 수 있게
        )
    except FileNotFoundError:
        name = Path(args[0]).stem
        if args[0] in ("agy", "claude") and (now := config.find_cli(name)) != name:   # 앱을 켠 뒤에 설치했다
            setattr(config, name.upper(), now)
            return _popen([now, *args[1:]], cwd=cwd, stdin=stdin)
        raise CliError(
            f"CLI를 찾을 수 없음: {args[0]} — 설치 여부를 확인하세요. 방금 설치했다면 앱을 껐다가 다시 켜고, 그래도 못 찾으면 "
            f"환경변수 {name.upper()}_PATH에 실행 파일의 전체 경로를 지정하세요."
        )


def _run(args: list[str], *, cwd: Path, timeout: int, stdin: str | None = None,
         on_start: OnStart | None = None) -> subprocess.CompletedProcess:
    """on_start(proc)로 실행 중인 프로세스를 알려 주고(중단용), 끝나면 on_start(None)."""
    proc = _popen(args, cwd=cwd, stdin=stdin is not None)
    if on_start:
        on_start(proc)
    try:
        out, err = proc.communicate(input=stdin, timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_tree(proc)
        proc.communicate()
        raise CliError(f"{Path(args[0]).stem} 시간 초과 ({timeout}초)")
    finally:
        if on_start:
            on_start(None)
    return subprocess.CompletedProcess(args, proc.returncode, out, err)


def _parse_json(text: str) -> dict | None:
    text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                continue
    return None


def _tail(s: str, n: int = 500) -> str:
    return (s or "").strip()[-n:]


def run_agy(prompt: str, *, cwd: Path, timeout: int, on_start: OnStart | None = None) -> str:
    """agy는 stdin을 받지 않으므로 프롬프트를 인자로 넘긴다. 다른 옵션은 -p 앞에."""
    args = [config.AGY, "--output-format", "json"]
    if config.AGY_MODEL:
        args += ["--model", config.AGY_MODEL]
    args += ["-p", prompt]
    p = _run(args, cwd=cwd, timeout=timeout, on_start=on_start)
    data = _parse_json(p.stdout)
    if not data:
        raise CliError(f"agy 응답 해석 실패 (exit {p.returncode}): {_tail(p.stderr or p.stdout)}")
    response = (data.get("response") or "").strip()
    if data.get("status") != "SUCCESS" or not response:
        reason = data.get("error") or _tail(p.stderr) or "빈 응답"
        denied = data.get("denied_actions")
        if denied:
            reason += f" / 거부된 작업: {denied}"
        raise CliError(f"agy 실패: {reason}")
    return response


def _claude_args(output_format: str, system_file: Path | None) -> list[str]:
    args = [
        config.CLAUDE, "-p",
        "--output-format", output_format,
        "--tools", "",
        "--strict-mcp-config",
        "--no-session-persistence",
    ]
    if output_format == "stream-json":
        args += ["--verbose", "--include-partial-messages"]
    if config.CLAUDE_MODEL:
        args += ["--model", config.CLAUDE_MODEL]
    if system_file:
        # 여러 줄짜리 지시문을 명령줄 인자로 넘기면 claude.cmd(npm 설치) 같은 배치 래퍼에서
        # 줄바꿈·특수문자(&, |, %)가 깨진다 → 파일로 넘긴다
        args += ["--append-system-prompt-file", str(system_file)]
    return args


class _SystemFile:
    """지시문을 임시 파일로 써 두고, 끝나면 지운다."""

    def __init__(self, text: str | None):
        self.text, self.path = text, None

    def __enter__(self) -> Path | None:
        if self.text:
            fd, name = tempfile.mkstemp(prefix="deepdive-system-", suffix=".md")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(self.text)
            self.path = Path(name)
        return self.path

    def __exit__(self, *exc) -> None:
        if self.path:
            self.path.unlink(missing_ok=True)


def _claude_result(data: dict | None, err: str = "", code: int | None = None) -> str:
    """claude의 result 객체(json 출력 또는 stream-json의 마지막 이벤트)에서 답변을 꺼낸다."""
    if not data:
        raise CliError(f"claude 응답 해석 실패 (exit {code}): {_tail(err)}")
    result = (data.get("result") or "").strip()
    if data.get("is_error") or not result:
        raise CliError(f"claude 실패: {result or data.get('subtype') or _tail(err) or '빈 응답'}")
    return result


def run_claude(prompt: str, *, cwd: Path, timeout: int, system: str | None = None,
               on_start: OnStart | None = None) -> str:
    """프롬프트는 stdin으로 전달 (Windows 명령줄 길이 제한 회피). 도구는 모두 끈다."""
    with _SystemFile(system) as sf:
        p = _run(_claude_args("json", sf), cwd=cwd, timeout=timeout, stdin=prompt, on_start=on_start)
    return _claude_result(_parse_json(p.stdout), p.stderr or p.stdout, p.returncode)


def stream_claude(prompt: str, *, cwd: Path, system: str | None = None, timeout: int | None = None,
                  on_start: OnStart | None = None) -> Iterator[dict]:
    """답변을 조각({"delta": 텍스트})으로 흘려보내고, 마지막에 {"result": 전체 답변}.
    호출 측이 중간에 멈추면(브라우저 연결 끊김 등) 프로세스를 종료한다.
    timeout초가 지나도 끝나지 않으면 프로세스를 끊는다 (멈춘 claude가 영원히 남지 않도록).
    on_start(proc)로 실행 중인 프로세스를 알려 준다 (채팅 중단용)."""
    with _SystemFile(system) as sf:
        yield from _stream_claude(prompt, cwd, sf, timeout, on_start)


def _stream_claude(prompt: str, cwd: Path, system_file: Path | None, timeout: int | None,
                   on_start: OnStart | None) -> Iterator[dict]:
    proc = _popen(_claude_args("stream-json", system_file), cwd=cwd, stdin=True)
    if on_start:
        on_start(proc)
    timed_out = threading.Event()

    def on_timeout() -> None:
        timed_out.set()
        kill_tree(proc)

    timer = threading.Timer(timeout, on_timeout) if timeout else None
    if timer:
        timer.daemon = True
        timer.start()
    err_buf: list[str] = []

    def feed() -> None:
        try:
            proc.stdin.write(prompt)
            proc.stdin.close()
        except OSError:
            pass

    threading.Thread(target=feed, daemon=True).start()
    err_reader = threading.Thread(target=lambda: err_buf.append(proc.stderr.read()), daemon=True)
    err_reader.start()

    result = None
    try:
        for line in proc.stdout:
            ev = _parse_json(line) if line.lstrip().startswith("{") else None
            if not ev:
                continue
            if ev.get("type") == "stream_event":
                e = ev.get("event") or {}
                delta = e.get("delta") or {}
                if e.get("type") == "content_block_delta" and delta.get("type") == "text_delta":
                    yield {"delta": delta.get("text", "")}
            elif ev.get("type") == "result":
                result = _claude_result(ev)
        proc.wait(timeout=30)
    finally:
        if timer:
            timer.cancel()
        kill_tree(proc)
        if on_start:
            on_start(None)
    if timed_out.is_set():
        raise CliError(f"claude 시간 초과 ({timeout}초) — 답변을 끊었습니다")
    if result is None:
        err_reader.join(timeout=5)   # 바로 실패한 경우 오류 메시지를 다 읽은 뒤에 보여 준다
        raise CliError(f"claude 응답 없음 (exit {proc.returncode}): {_tail(''.join(err_buf))}")
    yield {"result": result}
