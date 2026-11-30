"""agy / claude CLI를 subprocess로 호출한다. 구독 OAuth만 사용 (API 키 제거)."""
import json
import os
import subprocess
import threading
from pathlib import Path
from typing import Callable, Iterator

from . import config

OnStart = Callable[[subprocess.Popen | None], None]


class CliError(RuntimeError):
    pass


def _env() -> dict:
    env = os.environ.copy()
    # 종량제 과금 방지 + Claude Code 세션 안에서 실행될 때의 중첩 감지 회피
    for key in ("ANTHROPIC_API_KEY", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT"):
        env.pop(key, None)
    env["PYTHONUTF8"] = "1"
    return env


def kill_tree(proc: subprocess.Popen) -> None:
    """프로세스와 그 자식들까지 종료 (agy·claude는 하위 프로세스를 띄울 수 있음)."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
    else:
        proc.kill()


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
        )
    except FileNotFoundError:
        name = Path(args[0]).stem.upper()
        raise CliError(
            f"CLI를 찾을 수 없음: {args[0]} — 설치 여부를 확인하거나, "
            f"환경변수 {name}_PATH에 실행 파일의 전체 경로를 지정하세요."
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


def _claude_args(output_format: str, system: str | None) -> list[str]:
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
    if system:
        args += ["--append-system-prompt", system]
    return args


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
    p = _run(_claude_args("json", system), cwd=cwd, timeout=timeout, stdin=prompt, on_start=on_start)
    return _claude_result(_parse_json(p.stdout), p.stderr or p.stdout, p.returncode)


def stream_claude(prompt: str, *, cwd: Path, system: str | None = None) -> Iterator[dict]:
    """답변을 조각({"delta": 텍스트})으로 흘려보내고, 마지막에 {"result": 전체 답변}.
    호출 측이 중간에 멈추면(브라우저 연결 끊김 등) 프로세스를 종료한다."""
    proc = _popen(_claude_args("stream-json", system), cwd=cwd, stdin=True)
    err_buf: list[str] = []

    def feed() -> None:
        try:
            proc.stdin.write(prompt)
            proc.stdin.close()
        except OSError:
            pass

    threading.Thread(target=feed, daemon=True).start()
    threading.Thread(target=lambda: err_buf.append(proc.stderr.read()), daemon=True).start()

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
        kill_tree(proc)
    if result is None:
        raise CliError(f"claude 응답 없음 (exit {proc.returncode}): {_tail(''.join(err_buf))}")
    yield {"result": result}
