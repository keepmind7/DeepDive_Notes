"""설정값. 모두 환경변수로 덮어쓸 수 있다."""
import os
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NOTES_DIR = Path(os.environ.get("NOTES_DIR", ROOT / "notes"))
PROMPTS_DIR = ROOT / "prompts"

# 이 서버에 접속을 허용할 호스트 이름. 다른 이름(예: DNS 리바인딩에 쓰인 외부 도메인)으로 들어온 요청은 거부한다.
# 다른 PC에서 접속하게 하려면 쉼표로 추가 (예: ALLOWED_HOSTS=127.0.0.1,localhost,192.168.0.10)
ALLOWED_HOSTS = {h.strip().lower() for h in
                 os.environ.get("ALLOWED_HOSTS", "127.0.0.1,localhost,::1").split(",") if h.strip()}

# CLI 경로: 환경변수 → PATH → 알려진 설치 위치 순으로 찾는다.
# (서버를 띄운 터미널의 PATH에 설치 폴더가 빠져 있어도 동작하도록)
_HOME = Path.home()
_LOCALAPPDATA = Path(os.environ.get("LOCALAPPDATA", _HOME / "AppData" / "Local"))
_APPDATA = Path(os.environ.get("APPDATA", _HOME / "AppData" / "Roaming"))


_CLI_PLACES = {
    "agy": [
        _LOCALAPPDATA / "agy" / "bin" / "agy.exe",
        _HOME / ".local" / "bin" / "agy",          # macOS·Linux
    ],
    "claude": [
        _HOME / ".local" / "bin" / "claude.exe",   # 네이티브 설치
        _APPDATA / "npm" / "claude.cmd",           # npm 전역 설치
        _HOME / ".local" / "bin" / "claude",       # macOS·Linux 네이티브 설치
        Path("/opt/homebrew/bin/claude"),          # Homebrew·npm (Apple 칩)
        Path("/usr/local/bin/claude"),             # Homebrew·npm (Intel Mac)
    ],
}


def find_cli(name: str) -> str:
    found = os.environ.get(f"{name.upper()}_PATH") or shutil.which(name)
    if found:
        return found
    for c in _CLI_PLACES[name]:
        if c.is_file():
            return str(c)
    return name  # 못 찾으면 이름 그대로 (실행할 때 다시 찾아 보고, 그래도 없으면 'CLI를 찾을 수 없음' 오류)


AGY = find_cli("agy")
CLAUDE = find_cli("claude")

# 모델 (비워두면 각 CLI의 기본 모델)
AGY_MODEL = os.environ.get("AGY_MODEL", "")
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "")

# 영상 다운로드 해상도 상한 (화면 속 코드를 읽으려면 너무 낮으면 안 됨)
VIDEO_MAX_HEIGHT = int(os.environ.get("VIDEO_MAX_HEIGHT", "480"))
KEEP_VIDEO = os.environ.get("KEEP_VIDEO") == "1"
# 유튜브 설명란·고정 댓글도 가져와 추출본 끝에 붙인다 (0이면 끔). 댓글은 인기순 위쪽 N개 중에서
# 고정 댓글과 채널 주인이 쓴 댓글만 고른다
VIDEO_EXTRAS = os.environ.get("VIDEO_EXTRAS", "1") != "0"
VIDEO_COMMENTS = int(os.environ.get("VIDEO_COMMENTS", "20"))

# 타임아웃(초)
EXTRACT_TIMEOUT = int(os.environ.get("EXTRACT_TIMEOUT", "3600"))
CLAUDE_TIMEOUT = int(os.environ.get("CLAUDE_TIMEOUT", "900"))

# 채팅 시 함께 보낼 이전 대화 수
CHAT_HISTORY_TURNS = int(os.environ.get("CHAT_HISTORY_TURNS", "10"))
# 노트 채팅: 추출본이 이 글자 수보다 길면 질문과 관련된 문단(+ 앞뒤 문단·머리글)만 골라 보낸다 (0 = 항상 전체).
# 질문마다 긴 추출본 전체를 다시 보내면 구독 사용량이 빨리 준다. 요약은 늘 함께 보낸다
NOTE_CHAT_MAX_CHARS = int(os.environ.get("NOTE_CHAT_MAX_CHARS", "40000"))

# 긴 영상 분할: SPLIT_MIN분보다 길면 CHUNK_MIN분 단위로 나눠 추출
SPLIT_MIN = float(os.environ.get("SPLIT_MIN", "40"))
CHUNK_MIN = float(os.environ.get("CHUNK_MIN", "20"))
# agy의 파일 읽기 도구는 100MB를 넘는 파일을 읽지 못한다. 영상이 이보다 크면 길이와 상관없이 나눈다
# (구간은 이 값의 80% 안팎이 되도록 잡는다)
AGY_FILE_MAX_MB = float(os.environ.get("AGY_FILE_MAX_MB", "95"))

# 남은 사용량이 이 비율(%) 이하이면 작업을 시작하지 않고 초기화 시각까지 대기
LIMIT_PAUSE_PCT = float(os.environ.get("LIMIT_PAUSE_PCT", "3"))

# YouTube가 막으면(봇 확인·403·429) 이만큼(분) 기다렸다 자동으로 다시 시도, 최대 횟수
YT_BLOCK_WAIT_MIN = float(os.environ.get("YT_BLOCK_WAIT_MIN", "20"))
YT_BLOCK_RETRIES = int(os.environ.get("YT_BLOCK_RETRIES", "3"))
# 영상 파일을 받다가 처음 403으로 거부되면 이만큼(초)만 기다렸다 다시 해 본다 (보통 금방 풀림). 그다음부터는 위의 분 단위
YT_403_FIRST_WAIT_SEC = float(os.environ.get("YT_403_FIRST_WAIT_SEC", "90"))
# 영상·글을 받는 도중 연결이 끊기면(WinError 10054 등) 이만큼(분) 기다렸다 자동으로 다시 시도, 최대 횟수
NET_RETRY_WAIT_MIN = float(os.environ.get("NET_RETRY_WAIT_MIN", "2"))
NET_RETRIES = int(os.environ.get("NET_RETRIES", "3"))

# 그래프 채팅: 질문마다 관련 노트를 최대 GRAPH_CHAT_NOTES개 골라, 합쳐서 GRAPH_CHAT_MAX_CHARS자 안에서
# 요약 → (남으면) 원문 추출본 순으로 Claude에게 보낸다
GRAPH_CHAT_NOTES = int(os.environ.get("GRAPH_CHAT_NOTES", "6"))
GRAPH_CHAT_MAX_CHARS = int(os.environ.get("GRAPH_CHAT_MAX_CHARS", "80000"))

# 묶음 노트(비교·리포트)에 넣을 원문 최대 글자 수. 넘으면 추출본 대신 요약본 사용
BUNDLE_MAX_CHARS = int(os.environ.get("BUNDLE_MAX_CHARS", "400000"))

# 삭제한 노트는 notes/_trash/로 옮겨 두었다가 이 일수가 지나면 서버를 켤 때 지운다 (0이면 자동으로 지우지 않음)
TRASH_DAYS = int(os.environ.get("TRASH_DAYS", "30"))

# 직접 올리는 파일 최대 크기(MB)
UPLOAD_MAX_MB = int(os.environ.get("UPLOAD_MAX_MB", "30"))
