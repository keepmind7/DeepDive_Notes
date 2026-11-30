"""agy / claude CLI를 subprocess로 호출한다. 구독 OAuth만 사용 (API 키 제거)."""
import json
import os
import subprocess
from pathlib import Path

from . import config


class CliError(RuntimeError):
    pass


def _env() -> dict:
    env = os.environ.copy()
    # 종량제 과금 방지 + Claude Code 세션 안에서 실행될 때의 중첩 감지 회피
    for key in ("ANTHROPIC_API_KEY", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT"):
        env.pop(key, None)
    env["PYTHONUTF8"] = "1"
    return env


def _run(args: list[str], *, cwd: Path, timeout: int, stdin: str | None = None):
    try:
        return subprocess.run(
            args,
            cwd=cwd,
            input=stdin,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=_env(),
        )
    except subprocess.TimeoutExpired:
        raise CliError(f"{Path(args[0]).stem} 시간 초과 ({timeout}초)")
    except FileNotFoundError:
        name = Path(args[0]).stem.upper()
        raise CliError(
            f"CLI를 찾을 수 없음: {args[0]} — 설치 여부를 확인하거나, "
            f"환경변수 {name}_PATH에 실행 파일의 전체 경로를 지정하세요."
        )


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


def run_agy(prompt: str, *, cwd: Path, timeout: int) -> str:
    """agy는 stdin을 받지 않으므로 프롬프트를 인자로 넘긴다. 다른 옵션은 -p 앞에."""
    args = [config.AGY, "--output-format", "json"]
    if config.AGY_MODEL:
        args += ["--model", config.AGY_MODEL]
    args += ["-p", prompt]
    p = _run(args, cwd=cwd, timeout=timeout)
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


def run_claude(prompt: str, *, cwd: Path, timeout: int, system: str | None = None) -> str:
    """프롬프트는 stdin으로 전달 (Windows 명령줄 길이 제한 회피). 도구는 모두 끈다."""
    args = [
        config.CLAUDE, "-p",
        "--output-format", "json",
        "--tools", "",
        "--strict-mcp-config",
        "--no-session-persistence",
    ]
    if config.CLAUDE_MODEL:
        args += ["--model", config.CLAUDE_MODEL]
    if system:
        args += ["--append-system-prompt", system]
    p = _run(args, cwd=cwd, timeout=timeout, stdin=prompt)
    data = _parse_json(p.stdout)
    if not data:
        raise CliError(f"claude 응답 해석 실패 (exit {p.returncode}): {_tail(p.stderr or p.stdout)}")
    result = (data.get("result") or "").strip()
    if data.get("is_error") or not result:
        raise CliError(f"claude 실패: {result or data.get('subtype') or _tail(p.stderr) or '빈 응답'}")
    return result
