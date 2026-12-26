#!/bin/bash
# DeepDive Notes 실행 (macOS). Finder에서 더블클릭하거나 터미널에서 ./run.command
cd "$(dirname "$0")" || exit 1
export PYTHONUTF8=1
URL=http://127.0.0.1:8799
PY=.venv/bin/python
# PATH가 짧은 곳에서 켜도 claude·agy·node와 Homebrew Python을 찾을 수 있게 한다
export PATH="$PATH:$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin"

# 이미 켜져 있으면 브라우저만 연다 (서버가 둘이면 두 번째 서버가 첫 번째의 작업을 건드린다)
if curl -s -o /dev/null -m 2 "$URL/api/settings"; then
  echo "이미 켜져 있습니다. 브라우저를 엽니다."
  echo "업데이트를 받았다면 앱을 켠 창에서 Control+C로 끄고 다시 실행하세요."
  open "$URL/?$(date +%s)"
  exit
fi

# Homebrew Python은 pip install --user를 막아서(PEP 668) 이 폴더 안의 .venv에 패키지를 설치한다
if ! "$PY" -c "" 2>/dev/null; then
  for p in python3.13 python3.14 python3.15 python3.12 python3.11 python3; do
    [ "$(command -v "$p")" != /usr/bin/python3 ] && "$p" -c "import sys; sys.exit(sys.version_info < (3, 11))" 2>/dev/null && break
    p=
  done
  if [ -z "$p" ]; then
    echo
    echo "Python 3.11 이상이 없어서 앱을 켤 수 없습니다 (macOS에 딸린 Python은 3.9입니다)."
    echo
    echo "  1. 아래 명령으로 설치합니다. Homebrew가 없으면 https://www.python.org/downloads/ 에서 받아 설치해도 됩니다."
    echo
    echo "     brew install python@3.13"
    echo
    echo "  2. run.command를 다시 실행합니다."
    exit 1
  fi
  "$p" -m venv --clear .venv || exit 1
fi
if ! cmp -s requirements.txt .venv/requirements.txt; then   # 처음이거나 requirements.txt가 바뀌었을 때
  echo "필요한 패키지를 설치합니다. 처음에는 몇 분 걸립니다."
  if ! "$PY" -m pip install -r requirements.txt; then
    echo
    echo "패키지를 설치하지 못했습니다. 인터넷 연결을 확인하고 run.command를 다시 실행하세요."
    echo "계속 안 되면 이 폴더의 .venv를 지우고 다시 실행하세요:  rm -rf \"$PWD/.venv\""
    exit 1
  fi
  cp requirements.txt .venv/requirements.txt
fi

# python.org에서 받은 Python은 인증서가 비어 있어 https 그림을 못 받는다. 그때만 함께 설치된 인증서를 쓴다
"$PY" -c "import ssl, sys; sys.exit(not ssl.get_default_verify_paths().cafile)" || export SSL_CERT_FILE="$("$PY" -m certifi)"

# 앱 위치를 적어 둔다. Claude Code·Codex 플러그인이 이것을 보고 노트를 찾는다
printf %s "$PWD" > "$HOME/.deepdive-notes"

echo "DeepDive Notes: $URL"
echo "쓰는 동안 이 창을 닫지 마세요. 끄려면 Control+C를 누릅니다."
# 서버가 뜨면 브라우저를 연다
curl -s -o /dev/null --retry 60 --retry-delay 1 --retry-connrefused "$URL" && open "$URL/?$(date +%s)" &
exec "$PY" -m uvicorn app.main:app --host 127.0.0.1 --port 8799
