<div align="center">

<img src="docs/logo.svg" width="88" alt="">

# DeepDive Notes

**유튜브, 기사, PDF를 넣으면 AI가 읽고 정리합니다.<br>거기 나온 도구는 Claude Code와 Codex에서 바로 꺼내 씁니다.**

![Windows · Mac](https://img.shields.io/badge/Windows%20%C2%B7%20Mac-17402f)
![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-1b7a53)
![API 키 필요 없음](https://img.shields.io/badge/API%20%ED%82%A4-%ED%95%84%EC%9A%94%20%EC%97%86%EC%9D%8C-1b7a53)
[![MIT](https://img.shields.io/badge/license-MIT-777)](LICENSE)

[설치와 실행](#설치와-실행) · [플러그인 연결](#플러그인-연결) · [노트 보관](#노트-보관) · [막힐 때](#막힐-때) · [사용 안내](docs/guide.md)

</div>

![노트를 연 화면: 왼쪽은 노트 목록, 가운데는 요약, 오른쪽은 이 노트에 질문하는 채팅](docs/screenshots/main.png)

```mermaid
flowchart LR
    A["유튜브 · 기사 · PDF"] -->|영상 · 이미지| B["Gemini가<br>옮겨 적기"]
    B --> C["Claude가<br>요약 · 정리"]
    A -->|글 · 기사| C
    C --> D[("내 노트")]
    D --> E["질문 · 검색 · 그래프"]
    D --> F["도구 창고"]
    F -->|플러그인| G["Claude Code · Codex"]
```

- **내 구독으로 씁니다.** Claude Code와 Gemini(Antigravity CLI)에 로그인만 하면 됩니다.
- **노트는 내 컴퓨터에 저장됩니다.** 분석하거나 질문할 때 필요한 내용만 Gemini와 Claude에 보냅니다.

## 할 수 있는 일

| 모아 둔 노트에 질문하기 | 도구 창고에서 골라 쓰기 |
|---|---|
| ![노트 화면: 노트 전체에 질문하는 채팅](docs/screenshots/notes.png) | ![도구 창고: 도구를 고르면 오른쪽에 설치 요청문이 만들어짐](docs/screenshots/tools.png) |
| 답변에 나온 노트를 누르면 바로 열립니다. 노트 하나에만 물을 수도 있습니다. | 노트에 나온 스킬, 플러그인, MCP, 오픈소스가 저절로 모입니다. |
| **AI 사용법 모아 보기** | **픽셀 마을에서 둘러보기** |
| ![사용법: 노트에서 뽑은 명령과 잘 쓰는 법](docs/screenshots/guide.png) | ![픽셀 마을: 설치한 도구는 건물, 설치하지 않은 도구는 빈 터](docs/screenshots/village.png) |
| Claude, GPT, Gemini로 나누어 어디에 무엇을 입력하면 되는지 보여 줍니다. | 설치한 도구는 건물, 아직 설치하지 않은 도구는 빈 터입니다. 쓸수록 코인이 모입니다. |

쇼츠를 넣으면 원본 영상까지 찾아 분석하고, 요약 속 `▸12:30`을 누르면 유튜브가 그 시점부터 열립니다. 태그, 메모, 그래프, 주간 리포트, Obsidian 내보내기는 [사용 안내](docs/guide.md)에 있습니다.

## 설치와 실행

### 1. 준비물

| 필요한 것 | 하는 일 |
|---|---|
| [Python 3.11 이상](https://www.python.org/downloads/) | 앱을 실행합니다. Mac에 원래 있는 Python은 3.9라서 새로 받아야 합니다 |
| [Git](https://git-scm.com/downloads) | 앱을 내려받고 업데이트합니다. Mac은 `git`을 처음 쓸 때 뜨는 창에서 설치해도 됩니다 |
| [Claude Code](https://code.claude.com/docs/en/setup) | 요약하고 질문에 답합니다. **유료 구독**(Pro, Max 등)이 필요합니다 |
| [Antigravity CLI](https://antigravity.google/docs/cli/install) (`agy`) | Gemini로 영상과 이미지를 읽습니다. Google 계정으로 로그인합니다 |
| [Node.js](https://nodejs.org/) (권장) | 유튜브 영상을 더 안정적으로 받습니다 |

Claude Code와 agy는 터미널에 한 줄씩 붙여 넣어 설치합니다. Windows는 시작 메뉴에서 **PowerShell**, Mac은 Spotlight(⌘+Space)에서 **터미널**을 찾아 엽니다.

```powershell
# Windows (PowerShell)
irm https://claude.ai/install.ps1 | iex
irm https://antigravity.google/cli/install.ps1 | iex
```
```bash
# Mac (터미널)
curl -fsSL https://claude.ai/install.sh | bash
curl -fsSL https://antigravity.google/cli/install.sh | bash
```

설치가 끝나면 터미널을 새로 열고 `claude`와 `agy`를 **한 번씩 실행해 로그인**합니다.

### 2. 받아서 켜기

**Windows**: PowerShell에서 아래를 실행합니다. 내 사용자 폴더에 `DeepDive_Notes`가 생기면 그 안의 `run.bat`을 더블클릭합니다.
```powershell
git clone https://github.com/keepmind7/DeepDive_Notes.git
cd DeepDive_Notes
py -m pip install --user -r requirements.txt
```

**Mac**: 필요한 패키지는 처음 켤 때 저절로 설치됩니다.
```bash
git clone https://github.com/keepmind7/DeepDive_Notes.git
cd DeepDive_Notes
./run.command
```

브라우저에 http://127.0.0.1:8799 가 열리면 됩니다. 다음부터는 `run.bat`이나 `run.command`만 더블클릭하세요. 함께 열리는 검은 창(터미널)을 닫으면 앱도 꺼집니다.

### 3. 첫 노트 만들기

홈에 유튜브나 기사 주소를 붙여 넣고 **분석하기**를 누릅니다. 10분짜리 영상은 3~5분쯤 걸립니다.

## 플러그인 연결

연결해 두면 Claude Code나 Codex가 답하거나 도구를 추천할 때 **내 노트와 도구 창고에서 먼저 찾고, 맞는 것이 없을 때만 밖에서** 찾습니다.

**1. 등록하기.** 앱을 한 번 켠 컴퓨터에서, Claude Code나 Codex 대화창에 붙여 넣습니다. ChatGPT를 쓴다면 같은 계정으로 쓰는 Codex에 등록하면 됩니다.

> https://github.com/keepmind7/DeepDive_Notes 플러그인으로 등록해 줘

명령으로 직접 등록해도 됩니다.
```bash
# Claude Code
claude plugin install deepdive --marketplace keepmind7/DeepDive_Notes

# Codex
codex plugin marketplace add keepmind7/DeepDive_Notes
codex plugin add deepdive@deepdive
```

**2. 물어보기.** 새 대화를 열고 평소처럼 묻습니다.

> 영상 편집에 쓸 만한 도구 있어?

답에 **내 창고**라고 나오면 연결된 것입니다. 밖에서 찾은 것은 **외부**라고 나옵니다. 비슷한 도구가 여럿이면 저장소를 열어 비교하고 하나를 골라 이유와 함께 추천합니다. 설치는 물어본 뒤에 합니다.

밖에서 찾아 쓰기로 한 도구는 **내 창고에 저장**되어 다음부터 먼저 나옵니다.

**노트 내용도 물어볼 수 있습니다.** "서브에이전트는 언제 쓰는 게 좋아?"처럼 물으면 내 노트를 찾아 읽고, 어느 노트에서 봤는지 제목과 함께 답합니다.

**`/`를 치지 않아도 씁니다.** Claude Code에서는 평소처럼 채팅만 치면, 그 일에 맞을 만한 노트와 도구를 찾아 Claude에게 함께 보냅니다.

> 로고 하나 디자인해 줘

- 설치한 도구가 맞으면 바로 씁니다. 설치하지 않은 도구가 맞으면 **설치해서 할지 한 번 묻습니다**.
- 노트에 방법이 있으면 그 방법을 쓰고 노트 제목을 알려 줍니다.
- 찾는 일은 이 컴퓨터에서 하고 AI를 쓰지 않습니다. 찾은 노트의 제목과 한 줄(보통 500자 안팎)이 말에 붙는 만큼 토큰을 조금 더 씁니다. "커밋해"처럼 하던 일을 시키는 말에는 붙이지 않습니다.
- 끄려면 `/plugin configure deepdive@deepdive`를 실행해 **내 노트 자동 연결**을 끕니다. Codex에서는 자동으로 붙지 않고, 물어볼 때 찾습니다.

**3. 업데이트하기.** 앱을 업데이트했으면 플러그인도 업데이트하고 새 대화를 엽니다.
```bash
# 앱: 끄고 앱 폴더에서 실행한 뒤 다시 켭니다
git pull

# Claude Code (두 줄을 차례로. 윗줄을 빼면 예전 버전인데도 최신이라고 나옵니다)
claude plugin marketplace update deepdive
claude plugin update deepdive@deepdive

# Codex
codex plugin marketplace upgrade deepdive
```

- 플러그인은 **그 컴퓨터의 `notes/` 폴더**를 읽습니다. 노트를 쌓아야 찾을 것이 생기고, 새 노트는 바로 반영됩니다.
- 등록은 컴퓨터마다 한 번만 합니다. 그 뒤로는 앱이 꺼져 있어도 찾습니다.
- 내 컴퓨터의 폴더를 읽는 방식이라 웹이나 휴대폰의 Claude, ChatGPT에서는 쓸 수 없습니다.

## 노트 보관

앱은 이 **공개 저장소**에서 받고, 쌓인 노트는 **내 비공개 저장소**에 올려 나만의 지식으로 모으세요. 노트에는 원문이 거의 그대로 들어 있으니 꼭 **Private**으로 만들어야 합니다. 앱 저장소에는 노트가 올라가지 않습니다.

<details>
<summary><b>처음 올리기</b></summary>

[github.com/new](https://github.com/new)에서 **Private**으로 빈 저장소를 만든 뒤, 앱 폴더에서 실행합니다. `내아이디`와 저장소 이름은 내 것으로 바꿉니다.
```
cp docs/notes-repo/.git* notes/
cd notes
git init -b main
git add .
git commit -m "내 노트"
git remote add origin https://github.com/내아이디/my-deepdive-notes.git
git push -u origin main
```
git을 처음 쓰는 컴퓨터라면 커밋할 때 이름과 메일을 적으라고 나옵니다. 화면에 나온 `git config` 명령 두 줄을 내 것으로 바꿔 실행하고 이어서 하세요.
</details>

<details>
<summary><b>노트가 늘었을 때 동기화하기</b></summary>

홈 오른쪽의 **노트 동기화**를 누릅니다. 이 컴퓨터에서 바뀐 노트는 올리고, 다른 컴퓨터에서 바뀐 노트는 받습니다. 저장소에 연결한 뒤에 나오는 버튼입니다.

- 양쪽에서 같은 노트를 고쳤으면 메모와 채팅은 둘 다 남기고, 요약은 나중에 만든 것을 씁니다. 예전 것도 저장소 기록에 남습니다.
- 다른 컴퓨터에서 지운 노트는 휴지통으로 옮깁니다.
- 처리 중인 노트는 빼고 올립니다. 끝난 뒤에 다시 누르세요.
- 저장소가 공개되어 있으면 올리지 않고 알려 줍니다.
</details>

<details>
<summary><b>다른 컴퓨터에서 이어 쓰기</b></summary>

**앱을 처음 켜기 전에** 노트까지 받습니다.
```
git clone https://github.com/keepmind7/DeepDive_Notes.git
cd DeepDive_Notes
git clone https://github.com/내아이디/my-deepdive-notes.git notes
```
- 앱을 이미 켜서 `notes` 폴더가 있으면, 앱을 끄고 그 폴더의 이름을 바꾼 뒤 받습니다.
- 번갈아 쓸 때는 쓰기 전과 쓴 뒤에 홈의 **노트 동기화**를 누릅니다.
- 비밀번호를 물으면 [GitHub CLI](https://cli.github.com/)를 설치하고 `gh auth login`으로 로그인합니다.
</details>

GitHub 없이 파일 하나로 옮기는 방법은 [사용 안내](docs/guide.md#옮기기와-내보내기)에 있습니다.

## 막힐 때

| 증상 | 해결 |
|---|---|
| "앱이 꺼져 있습니다" | `run.bat`(Mac은 `run.command`)을 다시 실행합니다. 화면은 저절로 이어집니다 |
| "로그인이 필요합니다" | 터미널에서 `claude`나 `agy`를 실행해 로그인하고 **다시 확인**을 누릅니다 |
| "설치되어 있지 않습니다" | [준비물](#1-준비물)을 설치하고 앱을 다시 켭니다 |
| 기사를 가져오지 못함 | 본문을 복사해 **글·파일** 탭에 붙여 넣습니다 |
| 플러그인이 창고에 연결하지 못함 | 앱을 한 번 켭니다. 앱 폴더를 옮긴 뒤에도 한 번 켜야 합니다 |

다른 증상은 [문제 해결](docs/guide.md#문제-해결)에 있습니다.

---

[사용 안내](docs/guide.md) · [개발 안내](docs/development.md) · [MIT 라이선스](LICENSE)

`find-my-skills` 스킬은 [vercel-labs/skills](https://github.com/vercel-labs/skills)의 `find-skills`(MIT)를 바탕으로 했습니다. 글꼴은 [Pretendard](https://github.com/orioncactus/pretendard)([OFL 1.1](app/static/vendor/Pretendard-LICENSE.txt))이고, 픽셀 마을 그림은 이 프로젝트를 위해 Codex로 만들었습니다.
