"""구독 사용량 조회.

- Claude: `claude -p /usage` → 텍스트 ("Current session: 13% used · resets Dec 1, 3:09am (Asia/Seoul)")
- Gemini: `agy -p /usage --output-format json` → command.data.groups[].buckets[]
둘 다 모델을 호출하지 않으므로 사용량을 소모하지 않는다.
"""
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from . import config
from .clis import CliError, _parse_json, _run

CACHE_SEC = 60
_cache: dict = {"at": 0.0, "data": None}
_lock = threading.Lock()

_CLAUDE_LINE = re.compile(
    r"^(Current [^:\n]+):\s*(\d+(?:\.\d+)?)% used(?:\s*·\s*resets\s+(.+?))?\s*$", re.M
)


def _claude_label(raw: str) -> str:
    if raw == "Current session":
        return "현재 세션 (5시간)"
    m = re.match(r"Current week \((.+)\)", raw)
    if m:
        return f"이번 주 ({'전체 모델' if m.group(1) == 'all models' else m.group(1)})"
    return raw


def _parse_reset(text: str | None) -> str | None:
    """'Dec 1, 3:09am (Asia/Seoul)' → 로컬 시각 ISO 문자열. 해석 못 하면 None."""
    if not text:
        return None
    # 괄호 속 시간대는 claude가 이 PC의 시간대로 찍어 주므로(예: Asia/Seoul) 로컬 시각으로 본다
    s = re.sub(r"\s*\(.*\)\s*$", "", text).strip()
    now = datetime.now()
    for fmt in ("%b %d, %I:%M%p", "%b %d, %I%p", "%I:%M%p", "%I%p"):
        try:
            if "%b" in fmt:
                # 연도를 붙여서 해석한다. 연도 없이 해석하면 기본 연도 1900(평년) 때문에 'Feb 29'가 오류가 난다
                dt = None
                for year in (now.year, now.year + 1):
                    try:
                        dt = datetime.strptime(f"{year} {s}", f"%Y {fmt}")
                    except ValueError:
                        continue
                    if dt >= now - timedelta(days=1):
                        break
                if dt is None:
                    raise ValueError(s)
            else:
                dt = datetime.strptime(s, fmt)
        except ValueError:
            continue
        if "%b" not in fmt:   # 시각만 있으면 오늘, 이미 지났으면 내일
            dt = now.replace(hour=dt.hour, minute=dt.minute, second=0, microsecond=0)
            if dt < now:
                dt += timedelta(days=1)
        return dt.isoformat(timespec="minutes")
    return None


def _claude_usage() -> dict:
    p = _run(
        [config.CLAUDE, "-p", "/usage", "--output-format", "json",
         "--strict-mcp-config", "--no-session-persistence"],
        cwd=config.ROOT, timeout=90,
    )
    data = _parse_json(p.stdout) or {}
    text = data.get("result") or ""
    buckets = []
    for label, used, reset in _CLAUDE_LINE.findall(text):
        used = float(used)
        buckets.append({
            "name": _claude_label(label),
            "used_pct": used,
            "remaining_pct": max(0.0, 100 - used),
            "resets_at": _parse_reset(reset),
            "resets_text": reset or None,
        })
    if not buckets:
        raise CliError(f"사용량 정보를 읽지 못함: {(text or p.stderr or p.stdout).strip()[:200]}")
    return {"buckets": buckets}


def _gemini_usage() -> dict:
    p = _run([config.AGY, "--output-format", "json", "-p", "/usage"], cwd=config.ROOT, timeout=90)
    data = _parse_json(p.stdout) or {}
    groups = ((data.get("command") or {}).get("data") or {}).get("groups") or []
    buckets = []
    for g in groups:
        if "Gemini" not in (g.get("name") or ""):
            continue  # agy에서 쓰는 Claude/GPT 그룹은 이 앱과 무관
        for b in g.get("buckets") or []:
            remaining = float(b.get("remaining_fraction", 0)) * 100
            buckets.append({
                "name": "주간 한도" if b.get("window") == "weekly" else "5시간 한도",
                "used_pct": round(100 - remaining, 1),
                "remaining_pct": round(remaining, 1),
                "resets_at": b.get("reset_time"),
            })
    if not buckets:
        raise CliError(f"사용량 정보를 읽지 못함: {(data.get('error') or p.stderr or p.stdout).strip()[:200]}")
    buckets.sort(key=lambda b: b["name"] != "5시간 한도")  # 5시간 → 주간 순
    return {"buckets": buckets}


def _safe(fn) -> dict:
    try:
        return fn()
    except Exception as e:  # 사용량 조회 실패는 화면에 사유만 보여준다
        return {"error": str(e)}


def get_usage(force: bool = False, max_age: float = CACHE_SEC) -> dict:
    """max_age초 안에 조회한 값이 있으면 그대로 쓴다 (작업 전 확인은 길게 잡아 CLI 실행을 줄인다)."""
    with _lock:
        if not force and _cache["data"] and time.time() - _cache["at"] < max_age:
            return _cache["data"]
        with ThreadPoolExecutor(2) as ex:
            claude_f = ex.submit(_safe, _claude_usage)
            gemini_f = ex.submit(_safe, _gemini_usage)
            data = {
                "claude": claude_f.result(),
                "gemini": gemini_f.result(),
                "fetched_at": datetime.now().isoformat(timespec="seconds"),
            }
        _cache.update(at=time.time(), data=data)
        return data
