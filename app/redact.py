"""비밀값(비밀번호·API 키·토큰) 가리기. 도구 창고·설치 요청문·Obsidian 창고 문서와 오류 기록이 함께 쓴다.

한 줄을 왼쪽부터 한 번만 훑는다: 비밀값 이름을 찾고 → 그 값이 어디서 끝나는지 정하고 → 값 자리만 바꾼다.
(예전에는 정규식 여러 개를 차례로 돌려서, 앞 규칙이 값의 앞부분만 가리면 뒷부분이 그대로 드러났다.)

값이 끝나는 곳은 자리에 따라 다르다.
  주소 속 매개변수 (?token=값&lang=ko)   : & # 에서 끝난다
  따옴표 안 ("값", '값', `값`, \\"값\\")    : 짝이 되는 따옴표까지. \\" 는 값의 일부
  그 밖 (password=값, DB_PASSWORD: 값)  : 띄어쓰기까지. & $ ^ , ; 와 가운데 낀 따옴표도 값의 일부
어디까지가 값인지 애매하면 넓게 가린다."""
import re
from functools import lru_cache

SECRET_MARK = "<YOUR_VALUE>"   # 창고의 설치 명령은 ASCII 글자까지만 잡으므로 자리표시도 ASCII로
_QUOTES = "\"'`"

# 이 낱말이 없는 줄(대부분)은 바로 넘긴다
_HINT = re.compile(r"key|token|secret|pass|pwd|auth|sig|bearer|curl|://|sk[-_]|gh[pousr]_|github_pat_|glpat-|xox|AKIA|AIza"
                   r"|eyJ|hf_|npm_|gsk_|비밀번호|비번|패스워드|시크릿|토큰|키", re.I)

# ---------- 이름 ----------
# 이 말로 끝나면 비밀값이 분명하다 (DB_PASSWORD, openaiApiKey, client_secret2): 값이 짧아도 가린다
_CLEAR = re.compile(r"(?:password|passwd|passphrase|passcode|pwd|secret|apikey|secretkey|accesskey|privatekey|signingkey"
                    r"|encryptionkey|accesstoken|authtoken|refreshtoken|bearertoken|authorization)s?\d*$")
# 이 말만 들어 있으면 비밀값일 수도 있다 (TOKEN, my_key, AWS_ACCESS_KEY_ID): NAME=값처럼 붙여 쓴 때이거나 값이 키처럼 생겼을 때만
_WEAK = re.compile(r"(?:key|token|secret)s?\d*$|password|passwd|passphrase|apikey|secretkey|accesskey|privatekey"
                   r"|accesstoken|authtoken|refreshtoken")
_WEAK_WORDS = {"key", "keys", "token", "tokens", "secret", "secrets", "pass", "pwd"}
_ENV_WORDS = {"prod", "production", "dev", "test", "staging", "live", "local", "new", "old", "main", "backup"}
_NOT_VALUE = {"file", "path", "stdin", "name", "type", "url", "uri", "length", "len", "limit", "count", "size", "ttl",
              "expiry", "expires", "field", "policy", "error"}   # password_file, token_type …: 값이 비밀이 아님
_PARAM_ONLY = re.compile(r"(?:^|[_-])(?:sig|lsig|signature|credential|auth|jwt)$|^(?:session|sid|pass)$", re.I)   # 주소 매개변수일 때만
_KO_CLEAR = {"비밀번호", "비번", "패스워드"}


@lru_cache(maxsize=4096)
def _level(name: str) -> int:
    """2: 비밀값이 분명한 이름 · 1: 그럴 수 있는 이름 · 0: 아님 (keyboard, tokenizer, secretary 등)."""
    if not name.isascii():
        return 2 if name in _KO_CLEAR else 1
    words = [w.lower() for w in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", name)]
    if not words or len(words) > 1 and words[-1] in _NOT_VALUE:
        return 0
    while len(words) > 1 and words[-1] in _ENV_WORDS:
        words.pop()
    joined = "".join(words)
    if _CLEAR.search(joined) or (len(words) > 1 and words[-1] == "pass" and name.isupper()):   # DB_PASS
        return 2
    return 1 if _WEAK.search(joined) or _WEAK_WORDS & set(words) else 0


# 이름과 값 사이: = : 와 함께 := => == ': =' 그리고 전각 ＝ ：, 굵은 글씨(**password**: 값, **password:** 값), 파이썬·TS의
# 타입 표시(api_key: str = "값"). 띄어쓰기만 있는 것은 --옵션 값 · setx/ENV 이름 값, 쉼표는 함수("이름", "값")일 때만 본다
_NAME = re.compile(
    r"(?:(?P<ko>비밀번호|비번|패스워드|시크릿|토큰|(?:API|인증|액세스|접근|비밀)\s?키)[\"'`]?"
    r"|(?<![A-Za-z0-9_-])(?P<dash>-{0,2})(?P<q>\\*[\"'`]?)(?P<en>[A-Za-z_][A-Za-z0-9_-]*)(?P=q)\]?\??)"
    r"(?P<sep>\*{0,3}\s*[:=＝：](?:\s*[:=＝：>])*(?:\*{2,3}(?=\s))?\s*(?![:=>＝：])"
    r"(?:(?:Optional\[)?(?:str|string|bytes|SecretStr|any)\]?(?:\s*\|\s*\w+)?\s*=\s*)?"
    r"|\s*,\s*(?=[\"'`])|\s+)", re.I)
_SET_CMD = re.compile(r"(?:^|[\s`\"'(])(?:setx|ENV|ARG)\s+$")   # setx API_KEY "값", Dockerfile의 ENV API_KEY 값

# ---------- 값 ----------
# 이미 가려졌거나 값이 아닌 것. 값 전체가 이 모양일 때만 그대로 둔다 (<ab, $ab^cd 처럼 시작만 같은 진짜 값은 가린다)
_PLACEHOLDER = re.compile(
    r"<[^<>\n]{1,80}>"                                                             # <YOUR_KEY>
    r"|(?:\$\{\{[^{}\n]*\}\}|\{\{[^{}\n]*\}\}|\$\{[\w.]+\}|\$\([^()\n]*\)|\$env:\w+|\$[A-Za-z_]\w*|\$\d|%[A-Za-z_]\w*%)+"
    r"(?:/[\w./-]*)?"                                                              # $VAR, ${VAR}, {{ secrets.KEY }}, %VAR%
    r"|\{[\w.]*\}|[\[(][^\[\]()\"'`\d\n]*[\])]"                                    # {token}, [여기에 입력], (선택)
    r"|\.{3,}|\*{3,}", re.A)
_LITERAL = re.compile(r"(?:none|null|nil|undefined|true|false|str|string|int|integer|number|bool|boolean|bytes|any|lambda"
                      r"|required|optional)(?![A-Za-z0-9_])", re.I)
# 환경변수 읽기: process.env.X, os.environ["X"], os.getenv("X")
_CODE = re.compile(r"(?:process\.env|import\.meta\.env|os\.environ|os\.getenv|System\.getenv|getenv|Deno\.env|st\.secrets"
                   r"|secrets|env)(?:\.\w+|\[\s*[\"'`]?\w+[\"'`]?\s*\]|\(\s*[\"'`]?\w*[\"'`]?\s*(?=[,)])\)?)+", re.A)
_CODE_DEFAULT = re.compile(r"\s*(?:\|\||\?\?|\bor\b)\s*(?=[\"'`])")                # process.env.X || "값"
_SCHEME = re.compile(r"bearer\s+", re.I)
_AUTH_SCHEME = re.compile(r"(?:bearer|basic|token|digest|bot)\s+", re.I)
_PATH = re.compile(r"~|\.{0,2}/|[A-Za-z]:[\\/]")
_KEYLIKE = re.compile(r"(?:(?![\"'`,;:)}\]<>])[!-~])*")   # ':'에서 끊는다 (key: https://… 같은 주소를 키로 보지 않게)
_LIST = re.compile(r"[\[(]\s*(?:(?:\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|`[^`]*`)\s*,?\s*)+[\])]")
_OBJECT = re.compile(r"\{\s*\\*([\"'`])[\w-]+\\*\1\s*:")
_QUOTE = re.compile(r"(\\*)([\"'`])")
_TAG = re.compile(r"</[A-Za-z]\w*\s*>|<br\s*/?>", re.I)   # <code>API_KEY=값</code>
_CLOSERS = re.compile(r"[)\]}>,;.:|\"'`*]*(?:\s|$|[^\x00-\x7f])")
_PARAM_VALUE = re.compile(r"[^\s\"'`<>&#]*")


def _inside_quote(line: str, i: int, q: str) -> bool:
    """i 자리가 q로 연 따옴표 안인지 (앞에 짝이 안 맞는 q가 있음). don't 같은 줄임표는 따옴표로 세지 않는다."""
    before = re.sub(r"\\.", "", line[:i])
    if q == "'":
        before = re.sub(r"(?<=[A-Za-z0-9])'(?=[A-Za-z])", "", before)
    return before.count(q) % 2 == 1


def _ended(line: str, j: int, start: int) -> bool:
    """start에서 시작한 값이 j 바로 앞에서 온전히 끝났는지 (따옴표를 닫은 뒤·자리표시 뒤에 붙은 글자가 없는지)."""
    c, after = line[j:j + 1], line[j + 1:j + 2]
    if not c or c.isspace() or c in ",;)}]>|\\+" or ord(c) > 127 or line.startswith("&&", j) or _TAG.match(line, j):
        return True
    if c in _QUOTES:
        return _inside_quote(line, start, c)
    return c in ".:?!*" and (not after or after.isspace() or after in ",;)}]>|\\<*\"'`" or ord(after) > 127)


def _close_quote(line: str, i: int, slashes: int, q: str) -> int | None:
    """i부터 찾아 짝이 되는 닫는 따옴표의 자리. 따옴표를 \\"로 열었으면 (글 속에 든 JSON) 같은 깊이의 \\"가 짝이다."""
    j = line.find(q, i)
    while j >= 0:
        n = 0
        while j - n - 1 >= i and line[j - n - 1] == "\\":
            n += 1
        if n % (2 * (slashes + 1)) == slashes:   # 값 끝의 \\는 깊이마다 두 배로 적힌다
            return j
        j = line.find(q, j + 1)
    return None


def _word_end(line: str, j: int, start: int) -> int:
    """따옴표 없이 쓴 값(start에서 시작)의 끝. 띄어쓰기까지가 값이고, 문장·코드의 마무리 기호만 뺀다."""
    n = len(line)
    while j < n:
        c, nxt = line[j], line[j + 1:j + 2]
        last = not nxt or nxt.isspace()
        if c.isspace() or c in ",;|" and last or line.startswith("&&", j) and not line[j + 2:j + 3].strip():
            return j
        if c == "\\":
            if not nxt or nxt in _QUOTES and line[:start].count("\\" + nxt) % 2 and _ended(line, j + 2, start):
                return j
            j += 2   # 뒤 글자와 한 몸 (띄어쓰기 앞의 \ 포함)
            continue
        if c in _QUOTES:
            if _inside_quote(line, start, c) and (last or nxt in ",;)}]|.:?!>\\*" + _QUOTES or ord(nxt) > 127):
                return j
            k = _close_quote(line, j + 1, 0, c)   # ab"cd ef"gh 처럼 가운데 낀 따옴표
            j = j + 1 if k is None else k + 1
            continue
        if c in ")]}>" and _CLOSERS.match(line, j):
            opener = {")": "(", "]": "[", "}": "{", ">": "<"}[c]
            if line.count(opener, 0, start) > line.count(c, 0, start):
                return j
        if c == "<" and _TAG.match(line, j) or line.startswith("**", j) and line.count("**", 0, start) % 2 \
                and _CLOSERS.match(line, j):
            return j
        j += 1
    return n


def _value(line: str, i: int, level: int, tight: bool, name: str) -> tuple[int, int] | None:
    """i에서 시작하는 값에서 가릴 자리(시작, 끝). 값이 아니거나 이미 자리표시면 None."""
    joined = name.lower().replace("_", "").replace("-", "")
    schemes = _AUTH_SCHEME if joined.endswith("authorization") else _SCHEME

    def leave(text: str) -> bool:   # 따옴표를 뺀 값이 비밀이 아닌 모양
        return (joined.endswith("tokens") and re.fullmatch(r"[\d,._]+[kKmM]?", text) is not None   # max_tokens=4096
                or joined.endswith("pwd") and _PATH.match(text) is not None)                       # PWD=/home/me

    m = _QUOTE.match(line, i)
    if m:
        q, begin = m.group(2), m.end()
        if not m.group(1) and _inside_quote(line, i, q) and _ended(line, begin, i):
            return None   # 값을 여는 따옴표가 아니라 바깥 따옴표를 닫는 것 ('password=' 를 입력)
        end = _close_quote(line, begin, len(m.group(1)), q)
        after = end + 1 if end is not None else len(line)
        stop = end - len(m.group(1)) if end is not None else len(line)   # 닫는 쪽도 \"이면 그 앞까지
        if end is not None and not _ended(line, after, i):
            return (i, _word_end(line, after, i)) if line[begin:stop] or line[after:after + 1].strip() else None
        s = schemes.match(line, begin, stop)
        if s:
            begin, level = s.end(), 2
        text = line[begin:stop]
        if not text.strip() or _PLACEHOLDER.fullmatch(text.strip()) or leave(text):
            return None
        if level == 1 and not tight and (len(text) < 8 or re.search(r"\s", text)):
            return None
        return begin, stop

    s = schemes.match(line, i)
    if s:
        i, level, tight = s.end(), 2, False
    code = _CODE.match(line, i)
    if code and (_ended(line, code.end(), i)):
        d = _CODE_DEFAULT.match(line, code.end())
        return _value(line, d.end(), level, True, name) if d else None
    hold = _PLACEHOLDER.match(line, i)
    if hold and _ended(line, hold.end(), i):
        return None
    lit = _LITERAL.match(line, i)
    if lit and _ended(line, lit.end(), i):
        return None
    c, nxt = line[i:i + 1], line[i + 1:i + 2]
    if not c or c.isspace() or ord(c) > 127 and not tight:   # 한글 설명 (password: 비밀번호를 넣으세요)
        return None
    if c in "[{(" and (not nxt or nxt.isspace()) or _OBJECT.match(line, i):   # 여러 줄 목록, {"이름": …} 객체의 시작
        return None
    whole = _LIST.match(line, i)
    if whole and _ended(line, whole.end(), i):   # passwords: ["값", "값"], password = ("값")
        return (i + 1, whole.end() - 1) if level == 2 else None
    if re.match(r"(?://|#)(?:\s|$)", line[i:i + 3]):   # 값 없이 주석만
        return None
    if not tight:
        head = _KEYLIKE.match(line, i).group()
        if level == 1 and (len(head) < 8 or not re.search(r"\d", head)):   # token: 128k, key: https://…
            return None
        if not name.isascii() and not re.fullmatch(r"\d{4,}|(?=.*\d)(?=.*[A-Za-z]).{4,}", head):   # 비밀번호: 8자 이상
            return None
    end = _word_end(line, i, i)
    return (i, end) if end > i and not leave(line[i:end]) else None


# ---------- 이름 없이도 알아볼 수 있는 값 ----------
# 흔한 키 모양: OpenAI·Anthropic sk-, Stripe, GitHub, GitLab, Slack, AWS, Google, Hugging Face, npm, Groq, JWT
_RAW = re.compile(r"(?<![\w-])(?:sk-[\w-]{16,}|(?:sk|rk)_(?:live|test)_\w{10,}|gh[pousr]_\w{20,}|github_pat_\w{20,}"
                  r"|glpat-[\w-]{16,}|xox[abpors]-[\w-]{10,}|AKIA[0-9A-Z]{16}|AIza[\w-]{30,}|hf_\w{20,}|npm_\w{30,}"
                  r"|gsk_\w{20,}|eyJ[\w-]{8,}\.[\w-]{8,}(?:\.[\w-]*)?)")
_BEARER = re.compile(r"\bbearer\s+((?=[\w.~+/-]*\d)[\w.~+/-]{16,}=*)", re.I | re.A)
_URL = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s\"'`<>]*")
_URL_LOGIN = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://(?:[^\s/@:\"'`<>]*:([^\s/\"'`<>]+)|([^\s/@:\"'`<>]{16,}))@")   # //아이디:비밀번호@
_CURL_LOGIN = re.compile(r"\bcurl\b.*?\s(?:-u|--user)[ =]?\s*[\"']?[^\s:\"'<$]+:([^\s\"'`]+)")
_PEM = re.compile(r"(-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----).*?(\n?-----END [A-Z0-9 ]*PRIVATE KEY-----|(?=\n\s*\n)|\Z)", re.S)


def _spans(line: str) -> list[tuple[int, int]]:
    out = [m.span(1) for m in _BEARER.finditer(line)] + [m.span() for m in _RAW.finditer(line)]
    for pat in (_URL_LOGIN, _CURL_LOGIN):
        for m in pat.finditer(line):
            g = next(k for k in range(1, pat.groups + 1) if m.group(k) is not None)
            if not _PLACEHOLDER.fullmatch(m.group(g)):
                out.append(m.span(g))
    urls = [m.span() for m in _URL.finditer(line)]
    pos = 0
    while m := _NAME.search(line, pos):
        name, at = m.group("en") or m.group("ko"), m.start("en") if m.group("en") else m.start("ko")
        pos = at + len(name)
        sep, before, option = m.group("sep"), line[at - 1:at], m.group("dash") == "--"
        in_url = any(a <= at < b for a, b in urls)
        if sep == "=" and (before in ("?", "&") or in_url):   # 주소 매개변수: & 나 # 에서 끝난다
            if _level(name) or _PARAM_ONLY.search(name):
                end = _PARAM_VALUE.match(line, m.end()).end()
                text = line[m.end():end]
                text = text[:len(text) - len(re.search(r"[).,;\]}|*]*$", text).group())]
                if text and not _PLACEHOLDER.fullmatch(text) and not re.fullmatch(r"\d+", text if name.endswith("okens") else ""):
                    out.append((m.end(), m.end() + len(text)))
                    pos = m.end() + len(text)
            continue
        level = _level(name)
        if not level or in_url:   # 주소 안의 ':'는 포트·아이디 구분이다
            continue
        if sep.isspace():
            if not (option or _SET_CMD.search(line[:m.start()])):
                continue
            v = line[m.end():m.end() + 1]
            if v == "-" or ord(v or " ") > 127 or name.lower().endswith("key") and _PATH.match(line, m.end()):
                continue   # --token --verbose, --token 옵션을 …, --private-key ~/.ssh/id
        elif sep.strip().startswith(","):
            if line[m.start() - 1:m.start()] != "(" or not m.group("q"):   # setdefault("API_KEY", "값")만
                continue
        span = _value(line, m.end(), level, option or sep.strip("*") in ("=", "＝") or not re.search(r"[:=＝：]", sep), name)
        if span:
            out.append(span)
            pos = max(pos, span[1])
    return sorted(out, key=lambda s: (s[0], -s[1]))


def _redact_line(line: str) -> str:
    if not _HINT.search(line):
        return line
    out, pos = [], 0
    for a, b in _spans(line):
        if a >= pos:   # 이미 가린 자리 안에 든 것은 건너뛴다
            out += [line[pos:a], SECRET_MARK]
            pos = b
    return "".join(out) + line[pos:]


def redact_text(text: str) -> str:
    """글에 든 비밀값을 가린다. 이미 가린 글에 다시 써도 바뀌지 않는다."""
    if "PRIVATE KEY-----" in text:
        text = _PEM.sub(rf"\1\n{SECRET_MARK}\2", text)
    return "\n".join(_redact_line(line) for line in text.split("\n"))
