# 개발 안내

개발과 검수 범위는 [AGENTS.md](../AGENTS.md), 다음 계획은 [프로젝트_NEXT.md](../프로젝트_NEXT.md)에 있다. 동작을 하나하나 적은 예전 설명과 검증 기록은 [이전 README](https://github.com/keepmind7/DeepDive_Notes/blob/e3f50b6/README.md)에 남아 있다.

## 구조

```mermaid
flowchart LR
    UI["브라우저 화면<br>app/static"] <--> API["FastAPI<br>app/main.py"]
    API --> Q["작업 큐 (하나씩)<br>app/pipeline.py"]
    Q --> D["받기<br>yt-dlp · trafilatura · pypdf"]
    D --> X["옮겨 적기<br>agy -p"] --> S["요약<br>claude -p"]
    D --> S
    S --> N[("notes/")]
    API --> CHAT["채팅<br>claude -p, 스트리밍"] --> N
    N --> T["도구 창고<br>app/toolbox.py"]
    T --> M["mcp_server.py"] --> P["plugin/<br>Claude Code · Codex"]
```

| 파일 | 하는 일 |
|---|---|
| `app/main.py` | HTTP 주소와 채팅 스트리밍 |
| `app/pipeline.py` | 작업 큐, 받기·추출·요약, 검색, 그래프, 채팅, 휴지통 |
| `app/clis.py` | agy·claude 실행과 종료 |
| `app/config.py` | 설정, CLI 위치 찾기 |
| `app/toolbox.py` | 요약에서 도구 모으기, 검색, 설치 요청문 |
| `app/guide.py` | 사용법: 명령과 요령 뽑기 |
| `app/village.py` / `app/installed.py` | 마을 규칙 / 이 컴퓨터에 설치한 도구 읽기 (읽기만 함) |
| `app/voyage.py` | 탐험선: GitHub 검색으로 새 도구 후보를 모으고 Claude가 하나 고름 |
| `app/export_obsidian.py` / `app/transfer.py` | Obsidian 내보내기 / zip 옮기기 |
| `app/sync.py` | 노트 동기화: `notes/`를 비공개 GitHub 저장소와 합침 |
| `app/usage.py` / `app/redact.py` | 남은 사용량 / 기본 키·토큰 가리기 |
| `app/static/` | 화면. `index.html`, `app.css`, `guide.js`, `village.js`와 함께 넣어 둔 라이브러리 |
| `mcp_server.py` / `plugin/` | 노트와 창고에서 찾고 새로 고른 도구를 넣는 MCP / 플러그인과 `find-my-skills` 스킬 |
| `app/recall.py` | 노트 찾기·읽기, 채팅에 함께 보낼 노트와 도구 고르기 |
| `plugin/hooks/` | 내 노트 자동 연결 (Claude Code mod): 채팅마다 `search_notes`의 `attach`로 찾은 목록을 함께 보냄. Codex는 이 형식을 읽지 못해 `.codex-plugin/plugin.json`의 빈 `hooks`로 건너뛰게 한다 |
| `prompts/` | agy·claude 지시문 |

## 노트 저장

노트 하나가 `notes/<날짜-시각-ID>/` 폴더 하나다. 데이터베이스는 없고 요청할 때마다 파일을 읽는다. `notes/`는 이 저장소에 올라가지 않는다.

| 파일 | 내용 |
|---|---|
| `meta.json` | 주소, 제목, 상태, 태그 등 |
| `extract.md` / `summary.md` | 원문 추출본 / 요약 |
| `memo.md` / `chat.jsonl` / `guide.json` | 내 메모 / 채팅 / 사용법에서 뽑은 것 |
| `source.*` | 직접 넣은 글과 파일 |

`notes/` 바로 아래의 `_toolbox.json`(즐겨찾기·메모, 밖에서 찾은 도구), `_village.json`(마을), `_graph_chat.jsonl`(노트 전체 채팅)은 모든 노트가 함께 쓴다. 앱과 MCP가 함께 고치는 `_toolbox.json`은 `_toolbox.lock`을 잠그고 쓴다. `_toolbox.cache.json`은 새 대화가 바로 찾도록 남겨 둔 도구 목록이라 지워도 다시 만들어진다.

## CLI를 부를 때 주의할 점

**agy**
- `-p`는 바로 뒤의 값을 지시문으로 받는다. 다른 옵션은 모두 `-p` 앞에 둔다.
- 유튜브 주소를 직접 주면 영상을 보지 못한다. 내려받은 mp4를 읽게 한다.
- 파일은 100MB까지만 읽는다. 넘어도 `SUCCESS`와 설명문을 돌려주므로, 먼저 나누고 `EXTRACT_FAILED`로 실패를 알아낸다.
- 무인 실행에서는 노트 폴더 안의 파일만 읽을 수 있고 명령 실행은 거부된다.
- 자동 업데이트가 검은 창을 띄우므로 `AGY_CLI_DISABLE_AUTO_UPDATE=true`(소문자)를 넣는다.

**claude**
- 지시문은 stdin으로 넣는다. Windows의 명령줄 길이 제한을 피한다.
- `--tools ""`, `--strict-mcp-config`, `--no-session-persistence`를 함께 쓴다.
- `ANTHROPIC_API_KEY`와 `CLAUDECODE`는 자식 프로세스 환경에서 뺀다. 구독으로 쓰고, Claude Code 안에서 앱을 켜도 막히지 않게 한다.

**Windows**
- 콘솔 기본 인코딩이 cp949라서 `encoding="utf-8"`과 `PYTHONUTF8=1`을 쓴다.
- 중단할 때는 `taskkill /T /F`로 자식 프로세스까지 끝낸다.

## 고칠 때

- `app/*.py`를 고치면 서버를 다시 켠다. `app/static/`과 `prompts/`는 새로고침만 하면 된다.
- `app.css`, `icons.js`, `guide.js`, `village.js`를 고치면 `index.html`에서 부르는 주소의 `?v=` 숫자를 올린다. `village.css`와 마을 그림의 숫자는 `village.js`에 있다.
- 스크린샷은 예시 노트로만 찍는다.

## 테스트

실제 agy, claude, 네트워크는 쓰지 않는다.
```bash
# Windows
py -m pip install --user -r requirements-dev.txt
py -m pytest -q

# Mac
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
```
