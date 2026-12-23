"""비밀값(비밀번호·API 키·토큰) 가리기. 도구 창고·설치 요청문·Obsidian 창고 문서와 오류 기록이 함께 쓴다.

두 단계로 본다.
1. 글 속의 올바른 JSON은 구조를 따라가며 값만 바꾼다 (_redact_structured): 이름에 딸린 값, {"name": "API_KEY", "value": 값},
   ["--api-key", 값]. 문자열 하나를 통째로 다시 쓰므로 가린 뒤에도 올바른 JSON이다.
2. 나머지는 줄을 왼쪽부터 한 번 훑는다 (_redact_lines): 비밀값 이름을 찾고 → 그 값이 어디서 끝나는지 정하고 → 값 자리만
   바꾼다. 값이 다음 줄에 있는 모양(password: | · --token \\ · "--api-key", · value: 값)은 줄 사이에 기억해 둔다 (_opens).
(예전에는 정규식 여러 개를 차례로 돌려서, 앞 규칙이 값의 앞부분만 가리면 뒷부분이 그대로 드러났다.)

값이 끝나는 곳은 자리에 따라 다르다.
  주소 속 매개변수 (?token=값&lang=ko)   : & # 에서 끝난다
  따옴표 안 ("값", '값', `값`, \\"값\\")    : 짝이 되는 따옴표까지. \\" 는 값의 일부
  그 밖 (password=값, DB_PASSWORD: 값)  : 띄어쓰기까지. & $ ^ , ; 와 가운데 낀 따옴표도 값의 일부
어디까지가 값인지 애매하면 넓게 가린다. 반대로 '비밀번호는 …' 같은 문장에서는 임의로 만든 값처럼 보일 때(_keyish)만 가린다."""
import json
import re
from functools import lru_cache

SECRET_MARK = "<YOUR_VALUE>"   # 창고의 설치 명령은 ASCII 글자까지만 잡으므로 자리표시도 ASCII로
_QUOTES = "\"'`"

# 이 글자가 하나도 없는 줄(대부분)은 바로 넘긴다 (소문자로 견준다. 정규식 하나로 찾는 것보다 훨씬 빠르다)
_HINTS = ("key", "token", "secret", "pass", "pwd", "pw", "auth", "sig", "bearer", "curl", "//", "cookie", "credential", "session",
          "webhook", "mysql", "mariadb", "redis-cli", "mongo", "login", "7z", "zip", "pin", "otp", "http", "sid", "jwt",
          "비밀", "비번", "패스워드", "암호", "시크릿", "토큰", "키",
          "sk-", "sk_", "rk_", "ghp_", "gho_", "ghu_", "ghs_", "ghr_", "github_pat_", "glpat-", "xox", "xapp-", "akia", "asia", "aiza",
          "eyj", "hf_", "npm_", "gsk_", "pypi-", "sg.", "ya29.", "gocspx-", "dop_v1_", "shpat_", "shpca_", "shppa_", "shpss_",
          "lin_api_", "ntn_", "figd_", "sbp_", "tvly-", "pplx-", "nvapi-", "r8_", "fc-", ":aa")


def _hinted(text: str) -> bool:
    low = text.lower()
    return any(h in low for h in _HINTS)


# ---------- 이름 ----------
# 이 말로 끝나면 비밀값이 분명하다 (DB_PASSWORD, openaiApiKey, client_secret2): 값이 짧아도 가린다
_CLEAR = re.compile(r"(?:password|passwd|passphrase|passcode|pwd|secret|apikey|secretkey|accesskey|privatekey|signingkey"
                    r"|encryptionkey|accesstoken|authtoken|refreshtoken|bearertoken|authorization|accountkey"
                    r"|(?:db|pg|sql|root|admin|smtp|redis|ftp|mail|user)pass|(?:db|pg|sql|root|admin|smtp|redis|ftp|mail|user)pw"
                    r"|sharedaccesssignature)s?\d*$")
# 이 말만 들어 있으면 비밀값일 수도 있다 (TOKEN, my_key, AWS_ACCESS_KEY_ID): NAME=값처럼 붙여 쓴 때이거나 값이 키처럼 생겼을 때만
_WEAK = re.compile(r"(?:key|token|secret)s?\d*$|password|passwd|passphrase|apikey|secretkey|accesskey|privatekey"
                   r"|accesstoken|authtoken|refreshtoken")
_WEAK_WORDS = {"key", "keys", "token", "tokens", "secret", "secrets", "pass", "pwd", "pw"}
_SOFT_WORDS = {"pin", "otp", "auth", "credential", "credentials", "cookie", "webhook"}   # 임의로 만든 값처럼 보일 때만 비밀값
_ENV_WORDS = {"prod", "production", "dev", "test", "staging", "live", "local", "new", "old", "main", "backup"}
_NOT_VALUE = {"file", "path", "stdin", "name", "type", "url", "uri", "length", "len", "limit", "count", "size", "ttl",
              "expiry", "expires", "field", "policy", "error"}   # password_file, token_type …: 값이 비밀이 아님
_PARAM_ONLY = re.compile(r"(?:^|[_-])(?:sig|lsig|signature|credential|auth|jwt)$|^(?:session|sid|pass)$", re.I)   # 주소 매개변수일 때만
_KO_CLEAR = {"비밀번호", "비번", "패스워드", "암호"}
_KO_NAME = re.compile(r"(?:.*\s)?(비밀\s?번호|비번|패스워드|암호|(?:API|인증|액세스|접근|비밀|시크릿|개인|보안|라이선스)\s?키|시크릿|토큰)", re.I)


@lru_cache(maxsize=4096)
def _level(name: str) -> float:
    """2: 비밀값이 분명한 이름 · 1: 그럴 수 있는 이름 · 0.5: 값이 키처럼 생겼을 때만 (auth, pw) · 0: 아님 (keyboard, tokenizer 등)."""
    if not name.isascii():
        m = _KO_NAME.fullmatch(name)
        return 0 if m is None else 2 if m.group(1).replace(" ", "") in _KO_CLEAR else 1
    words = [w.lower() for w in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", name)]
    if not words or len(words) > 1 and words[-1] in _NOT_VALUE:
        return 0
    while len(words) > 1 and words[-1] in _ENV_WORDS:
        words.pop()
    joined = "".join(words)
    if _CLEAR.search(joined) or (len(words) > 1 and words[-1] == "pass" and name.isupper()):   # DB_PASS
        return 2
    if _WEAK.search(joined) or _WEAK_WORDS & set(words):
        return 1
    return 0.5 if _SOFT_WORDS & set(words) else 0


# 임의로 만든 값인지 볼 때 빼고 보는 낱말·단위 (sha256, base64, 128k, 32chars)
_KNOWN = re.compile(r"base(?:64|32|16)|b64|sha-?\d+|md5|utf-?\d+|oauth2?|ec2|s3|k8s|x509|h26[45]|mp[34]|ipv[46]|bcrypt2?|\d+-?chars?"
                    r"|\d+-?(?:bits?|bytes?|digits?)|\d+(?:px|ms|kb|mb|gb|[kms])\b|\bv\d+(?:\.\d+)*\b", re.I)
_NAME_LIKE = re.compile(r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+|--?[a-z][\w-]*|\S*\.(?:json|ya?ml|toml|env|txt|md|py|js|ts|sh|ini|cfg|conf|pem|key)"
                        r"|(?:~|\.{0,2})/\S*|[a-z][a-z0-9+.-]*://\S*|\S+\(.*")   # 환경변수 이름·옵션·파일·주소·함수


def _keyish(text: str, least: int = 6) -> bool:
    """영문과 숫자가 섞인 한 낱말이라 임의로 만든 값처럼 보이는지 (이름·파일·단위·낱말은 아님)."""
    if len(text) < least or not text.isascii() or re.search(r"\s", text) or _NAME_LIKE.fullmatch(text):
        return False
    rest = _KNOWN.sub("", text)
    return bool(re.search(r"\d", rest) and re.search(r"[A-Za-z]", rest))


def _random_in(text: str) -> bool:
    """자리표시 모양(<…>, $…, {…}) 안에 진짜 값이 든 것 같은지: 숫자와 영문이 두 번 넘게 번갈아 나온다 (<Zq7xTail9Kw>).
    <YOUR_KEY_1>, $apiKey2, <32chars>는 아니다."""
    rest = _KNOWN.sub("", text.strip("<>[](){}$%* "))
    return len(rest) >= 8 and not re.search(r"\s", rest) and len(re.findall(r"\d(?=[A-Za-z])", rest)) >= 2


def _placeholder(text: str) -> bool:
    return _PLACEHOLDER.fullmatch(text) is not None and not _random_in(text)


# 이름과 값 사이: = : 와 함께 := => == += ': =' 그리고 전각 ＝ ：, 굵은 글씨(**password**: 값, **password:** 값), 파이썬·TS의
# 타입 표시(api_key: str = "값"), 짧은 설명(비밀번호(필수): 값). 띄어쓰기만 있는 것은 --옵션 값 · setx/ENV 이름 값,
# 쉼표는 함수("이름", "값")와 인자 목록("--옵션", "값")일 때만 본다
_EQ = "=:＝：∶﹕﹦"
_NAME = re.compile(
    r"(?:(?P<ko>비밀\s?번호|비번|패스워드|암호|(?:API|인증|액세스|접근|비밀|시크릿|개인|보안|라이선스)\s?키|시크릿|토큰)[\"'`”’]?"
    r"|(?<![A-Za-z0-9_-])(?P<dash>-{0,2})(?P<q>\\*[\"'`]?)(?P<en>[A-Za-z_][A-Za-z0-9_-]*)(?P=q)(?:[”’]|[\"'`](?=\s*,\s*[\"'`]))?\]?\??)"
    r"(?P<sep>\*{0,3}(?:\s?\([^()\n]{1,16}\)(?=\s?[=:＝：]))?\s*[+]?[" + _EQ + r"](?:\s*[" + _EQ + r">])*(?:\*{2,3}(?=\s))?\s*(?![" + _EQ + r">])"
    r"(?:(?:Optional\[)?(?:str|string|bytes|SecretStr|any)\]?(?:\s*\|\s*\w+)?\s*=\s*)?"
    r"|\s*,\s*(?=\\*[\"'`])|\s+)", re.I)
# setx API_KEY "값", Dockerfile의 ENV API_KEY 값, aws configure set 이름 값, npm config set //주소/:_authToken 값, fish의 set -gx 이름 값
_SET_CMD = re.compile(r"(?:^|[\s`\"'(])(?:setx|ENV|ARG|config(?:ure)?(?:\s+-[\w-]+)*\s+set(?:\s+-[\w-]+)*|config(?:\s+--[\w-]+)+|set(?:\s+-\w+)+)"
                      r"\s+(?:\S*[:./])?$")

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
_AUTH_SCHEME = re.compile(r"(?:bearer|basic|token|digest|bot|api-?key|key|apikey|negotiate|signature)\s+(?=\S)", re.I)
_YAML_TAG = re.compile(r"(?:!![A-Za-z]\w*|&[A-Za-z][\w-]*)\s+(?=\S)")                       # password: !!str 값
_YAML_REF = re.compile(r"!(?:secret|env|env_var|vault|include|ref|sub|getatt|importvalue)\s+(\S+)", re.I)   # !secret 이름
_SMART = {"“": "”", "‘": "’", "「": "」", "『": "』", "«": "»", "‹": "›"}
_TEMPLATE_VALUE = re.compile(r"(?:\bdefault\(\s*|\{\{\s*|(?:\|\||\?\?)\s*)([\"'])([^\"'\n]+)\1"   # {{ x | default('값') }}, {{ "값" }}
                             r"|\$\(\s*(?:echo|printf)\s+(?:-\w+\s+)*([\"']?)([^\"'\s$()]+)\3\s*\)")      # $(echo 값)
_DESCRIBES = re.compile(r"[\u1100-\u11ff\u2010-\u2bff\u3000-\u9fff\uac00-\ud7a3\uf900-\ufaff\uff00-\uffef]")   # 한글·한자·기호로 시작하면 설명 글
# 설명 속의 수: 최소8자, 숫자8자리이상, 아래3단계를, 설정2에서
_KO_COUNT = re.compile(r"\d{1,3}(?:[~-]\d{1,3})?(?:글자|자리|자|단계|개|번|회|가지|줄|일|분|시간)(?:이상|이하|이내|미만|초과|까지|부터|씩|로|를|을|에|의|은|는|이|가)*(?![가-힣\w])"
                       r"|(?<!\d)\d(?:에서|에|의|을|를|로|부터|까지|번째)(?![가-힣\w])")
_PATH = re.compile(r"~|\.{0,2}/|[A-Za-z]:[\\/]")
_KEYLIKE = re.compile(r"(?:(?![\"'`,;:)}\]<>])[!-~])*")   # ':'에서 끊는다 (key: https://… 같은 주소를 키로 보지 않게)
_ITEM = re.compile(r"\"((?:\\.|[^\"\\])*)\"|'((?:\\.|[^'\\])*)'|`([^`]*)`")
_LIST = re.compile(r"[\[(]\s*(?:(?:" + _ITEM.pattern + r")\s*,?\s*)+[\])]")
_OBJECT = re.compile(r"\{\s*\\*([\"'`])[\w-]+\\*\1\s*:(?=\s*(?:$|\\*[\"'`]|[\w\[{<$(.-]))")   # {"이름": 값 (값이 올 수 있는 모양일 때만)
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


def _tag_end(line: str, j: int) -> bool:
    """j가 값 뒤에 붙은 닫는 태그(<code>API_KEY=값</code>)인지. 태그 뒤에 글자가 바로 이어지면(a</b>c) 값의 일부로 본다."""
    m = _TAG.match(line, j)
    while m:
        j = m.end()
        m = _TAG.match(line, j)
    c = line[j:j + 1]
    return line[j - 1:j] == ">" and (not c or c.isspace() or not c.isalnum() or ord(c) > 127)


def _ended(line: str, j: int, start: int) -> bool:
    """start에서 시작한 값이 j 바로 앞에서 온전히 끝났는지 (따옴표를 닫은 뒤·자리표시 뒤에 붙은 글자가 없는지)."""
    c, after = line[j:j + 1], line[j + 1:j + 2]
    if line.startswith("/>", j):   # <add value="값"/>
        return True
    if not c or c.isspace() or c in ",;)}]>|\\+" or ord(c) > 127 or line.startswith("&&", j) or _tag_end(line, j):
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
        if c == "<" and _TAG.match(line, j) and _tag_end(line, j) or line.startswith("**", j) and line.count("**", 0, start) % 2 \
                and _CLOSERS.match(line, j):
            return j
        j += 1
    return n


def _harmless(text: str, name: str) -> bool:
    """이름은 비밀값 같아도 값은 아닌 것: max_tokens=4096, PWD=/home/me."""
    joined = name.lower().replace("_", "").replace("-", "")
    return (joined.endswith("tokens") and re.fullmatch(r"[\d,._]+[kKmM]?", text) is not None
            or joined.endswith("pwd") and _PATH.match(text) is not None)


def _soft(text: str, name: str) -> bool:
    """auth·pin·cookie처럼 비밀값이 아닐 때가 더 많은 이름의 값: 키처럼 생겼거나, PIN·OTP의 숫자일 때만."""
    return _keyish(text, 8) or name.lower() in ("pin", "otp") and re.fullmatch(r"\d{4,8}", text) is not None


def _is_secret(text: str, level: float, tight: bool, name: str) -> bool:
    """이름(level)에 딸린 따옴표 안의 글이 비밀값인지."""
    if not text.strip() or _placeholder(text.strip()) or _harmless(text, name):
        return False
    if level == 2 or level == 1 and tight:
        return True
    if level < 1:
        return _soft(text, name)
    if SECRET_MARK in text:   # 안쪽 값만 이미 가린 글 ("key": "--token=<YOUR_VALUE>")
        return False
    return len(text) >= 8 and not re.search(r"\s", text)


def _inner(line: str, a: int, b: int) -> list[tuple[int, int]]:
    """자리표시 안에 글자 그대로 든 값: {{ x | default('값') }}, $(echo 값)."""
    out = []
    for m in _TEMPLATE_VALUE.finditer(line, a, b):
        g = 2 if m.group(2) else 4
        if not _NAME_LIKE.fullmatch(m.group(g)) and not _placeholder(m.group(g)):
            out.append(m.span(g))
    return out


def _items(line: str, a: int, b: int, level: float, name: str) -> list[tuple[int, int]]:
    """목록 안의 따옴표마다: ["값", "값"]. 이름만 적은 목록(secrets = ["API_KEY", "DB_PASSWORD"])은 둔다."""
    out = []
    for m in _ITEM.finditer(line, a, b):
        g = next(k for k in (1, 2, 3) if m.group(k) is not None)
        if not _NAME_LIKE.fullmatch(m.group(g)) and _is_secret(m.group(g), level, False, name):
            out.append(m.span(g))
    return out


def _value(line: str, i: int, level: float, tight: bool, name: str) -> list[tuple[int, int]]:
    """i에서 시작하는 값에서 가릴 자리들 (시작, 끝). 값이 아니거나 이미 자리표시면 빈 목록."""
    joined = name.lower().replace("_", "").replace("-", "")
    is_auth = joined.endswith("authorization")
    schemes = _AUTH_SCHEME if is_auth else _SCHEME
    m = _YAML_TAG.match(line, i)
    if m:
        i = m.end()
    m = _YAML_REF.match(line, i)
    if m:
        return [m.span(1)] if _keyish(m.group(1), 8) else []
    if line[i:i + 1] in _SMART and line[i:i + 1]:
        end = line.find(_SMART[line[i]], i + 1)
        if end > 0:
            return [(i + 1, end)] if _is_secret(line[i + 1:end], level, tight, name) else []

    m = _QUOTE.match(line, i)
    if m:
        q, begin = m.group(2), m.end()
        if not m.group(1) and _inside_quote(line, i, q) and _ended(line, begin, i):
            return []   # 값을 여는 따옴표가 아니라 바깥 따옴표를 닫는 것 ('password=' 를 입력)
        end = _close_quote(line, begin, len(m.group(1)), q)
        after = end + 1 if end is not None else len(line)
        stop = end - len(m.group(1)) if end is not None else len(line)   # 닫는 쪽도 \"이면 그 앞까지
        if end is not None and not _ended(line, after, i):
            return [(i, _word_end(line, after, i))] if line[begin:stop] or line[after:after + 1].strip() else []
        s = schemes.match(line, begin, stop)
        if s:
            begin, level = s.end(), 2
        if _PLACEHOLDER.fullmatch(line[begin:stop].strip()) and (inner := _inner(line, begin, stop)):
            return inner
        return [(begin, stop)] if _is_secret(line[begin:stop], level, tight, name) else []

    s = schemes.match(line, i)
    if s and (not is_auth or _SCHEME.match(line, i) or _keyish(re.match(r"\S+", line[s.end():]).group().strip("\"'`,;)"), 4)
              or not line[s.end():].strip("\"'`,;) ").count(" ")):
        i, level, tight = s.end(), 2, False
    code = _CODE.match(line, i)
    if code and (_ended(line, code.end(), i)):
        d = _CODE_DEFAULT.match(line, code.end())
        return _value(line, d.end(), level, True, name) if d else []
    hold = _PLACEHOLDER.match(line, i)
    if hold and _ended(line, hold.end(), i) and ((inner := _inner(line, i, hold.end())) or not _random_in(hold.group())):
        return inner
    lit = _LITERAL.match(line, i)
    if lit and _ended(line, lit.end(), i):
        return []
    c, nxt = line[i:i + 1], line[i + 1:i + 2]
    if not c or c.isspace():
        return []
    if _DESCRIBES.match(c) and not tight:   # 한글 설명은 두되, 비밀번호 이름 뒤에 숫자가 섞인 값은 가린다
        word = re.match(r"\S+", line[i:]).group()
        return [(i, i + len(word))] if level == 2 and re.search(r"\d", _KO_COUNT.sub("", word)) else []
    if c in "[{(" and (not nxt or nxt.isspace()) or _OBJECT.match(line, i):   # 여러 줄 목록, {"이름": …} 객체의 시작
        return []
    whole = _LIST.match(line, i)
    if whole and _ended(line, whole.end(), i):   # passwords: ["값", "값"], password = ("값")
        return _items(line, i, whole.end(), level, name)
    if re.match(r"(?://|#)(?:\s|$)", line[i:i + 3]):   # 값 없이 주석만
        return []
    if re.match(r"[|>][+-]?\d*\s*$", line[i:]):   # YAML의 여러 줄 글: 다음 줄부터가 값이다 (_opens)
        return []
    if not tight:
        head = _KEYLIKE.match(line, i).group()
        if level <= 1 and not _soft(head, name) and (len(head) < 8 or not re.search(r"\d", head)):   # token: 128k, key: https://…
            return []
        if not name.isascii() and not re.fullmatch(r"\d{4,}|(?=.*\d)(?=.*[A-Za-z]).{4,}", head) \
                and not (level == 2 and re.fullmatch(r"[!-~]{4,}[`*_\"']*\s*", line[i:])):   # 비밀번호: 8자 이상
            return []
    end = _word_end(line, i, i)
    if end <= i or _harmless(line[i:end], name) or level < 1 and not _soft(line[i:end].strip("\"'`"), name) \
            or level <= 1 and not tight and SECRET_MARK in line[i:end]:
        return []
    return [(i, end)]


# ---------- 이름 없이도 알아볼 수 있는 값 ----------
# 흔한 키 모양: OpenAI·Anthropic sk-, Stripe, GitHub, GitLab, Slack, AWS, Google, Hugging Face, npm, PyPI, Groq, 텔레그램 봇, JWT 등
_RAW = re.compile(r"(?<![\w-])(?:sk-[\w-]{16,}|(?:sk|rk)_(?:live|test)_\w{10,}|gh[pousr]_\w{20,}|github_pat_\w{20,}"
                  r"|glpat-[\w-]{16,}|xox[abeoprs]-[\w-]{10,}|xapp-[\w-]{20,}|A(?:KIA|SIA)[0-9A-Z]{16}|AIza[\w-]{30,}|hf_\w{20,}|npm_\w{30,}"
                  r"|gsk_\w{20,}|pypi-[\w-]{30,}|SG\.[\w-]{16,}\.[\w-]{16,}|ya29\.[\w-]{20,}|GOCSPX-[\w-]{20,}|dop_v1_\w{30,}"
                  r"|shp(?:at|ca|pa|ss)_\w{20,}|lin_api_\w{20,}|ntn_\w{30,}|secret_\w{30,}|figd_[\w-]{20,}|sbp_\w{30,}|tvly-[\w-]{16,}"
                  r"|pplx-\w{30,}|nvapi-[\w-]{30,}|r8_\w{30,}|fc-[0-9a-f]{32}|ctx7sk-[\w-]{20,}|\d{8,10}:[A-Za-z0-9_-]{35}(?![\w-])"
                  r"|eyJ[\w-]{8,}\.[\w-]{8,}(?:\.[\w-]*)?)")
_BEARER = re.compile(r"\bbearer\s+((?=[\w.~+/-]*\d)[\w.~+/-]{16,}=*)", re.I | re.A)
_URL = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s\"'`<>]*")
_KEY_LINE = r"[A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----"   # PRIVATE KEY, RSA PRIVATE KEY, PGP PRIVATE KEY BLOCK
# 끝 줄(END)까지가 키다. 암호화된 키·PGP 키는 머리글(Proc-Type:, Version:) 뒤에 빈 줄이 있다. 끝 줄이 없으면(잘린 글) 다음 빈 줄까지
_PEM = re.compile(r"(-----BEGIN " + _KEY_LINE + r")(?:(?:(?!-----BEGIN ).)*?(\n?-----END " + _KEY_LINE + r")"
                  r"|(?:[ \t\r]*\n(?:[A-Za-z][\w-]*:[^\n]*\n)+\s*)?.*?(?=\n\s*\n|\Z))", re.S)
_Q = r"(?:\"([^\"\n]+)\"|'([^'\n]+)'|`([^`\n]+)`|([^\s\"'`|;&]+))"   # 명령의 인자 하나 (따옴표가 있어도 없어도)
_REST = r"[^|;&\n]*?"
# 인증 옵션이 두 개 이상일 수 있다 (curl의 서버·프록시 인증). -p와 -u의 뜻은 명령마다 다르다.
_LOGIN_USER = r"(?P<outer>[\"'`])?(?(outer)[^:\"'`]+|[^\s:\"'`]+):"
_LOGIN_OPTIONS = (
    (re.compile(r"\bcurl(?:\.exe)?\b", re.I), re.compile(r"\s(?:-[uU]|--(?:proxy-)?user[ =])\s*" + _LOGIN_USER)),
    (re.compile(r"\bhttps?(?=\s)"), re.compile(r"\s-a\s*" + _LOGIN_USER)),
    (re.compile(r"\b(?:mysql|mariadb)(?:dump|admin|import)?\b", re.I), re.compile(r"\s-p(?=\S)")),
)


# 명령이 끝나는 자리 (따옴표 밖의 | || && ; &). 주소의 a=1&b=2처럼 붙여 쓴 것은 아니다
_COMMAND_END = re.compile(r"\\.|\"(?:\\.|[^\"\\])*\"|'[^']*'|(?P<end>(?:\|\|?|&&?|;)(?=\s|$)|(?<=\s)\|)")
_PORTS = re.compile(r"(?:[\d.]+:)?\d{1,5}:\d{1,5}(?:/\w+)?")   # -p3306:3306 (docker의 포트 연결)


def _login_spans(line: str) -> list[tuple[int, int]]:
    """curl -u "사용자:값", curl -u 사용자:"값", mysql -p"값"에서 따옴표 안의 공백도 값이다."""
    out = []
    for command, option in _LOGIN_OPTIONS:
        for cmd in command.finditer(line):
            stop = next((m.start() for m in _COMMAND_END.finditer(line, cmd.end()) if m.group("end")), len(line))
            for m in option.finditer(line, cmd.end()):
                if m.start() >= stop:
                    break
                start, quote = m.end(), m.groupdict().get("outer")
                if not quote and start < len(line) and line[start] in _QUOTES:
                    quote = line[start]
                    start += 1
                end = _close_quote(line, start, 0, quote) if quote else _word_end(line, start, start)
                if end is None:
                    end = len(line)
                if start < end and not _placeholder(line[start:end]) and not _PORTS.fullmatch(line, start, end):
                    out.append((start, end))
    return out


# 주소의 // (https:// 또는 프로토콜을 뺀 //). file:///C:/…, //C:/…, a/b//c 같은 파일 경로의 //는 아니다
_HOST_AT = r"//(?:(?<=://)|(?<![/\w:]//)(?![A-Za-z]:[\\/]))"   # 찾기가 빠르도록 //를 맨 앞에 둔다
# 자리만 보고 비밀값인 줄 아는 것. 묶음(group)이 모두 가릴 자리다
_PLACES = [re.compile(p, f) for p, f in (
    (_HOST_AT + r"(?:[^\s/@:\"'`<>]*:([^\s/\"'`<>]+)|([^\s/@:\"'`<>]{16,}))@", 0),   # https:// 및 //아이디:비밀번호@주소
    (_HOST_AT + r"[^\s/@:\"'`<>]*:(?!\d{1,5}[/?#])([^\s@<>]+)@(?=[\w.-]+(?:[:/?\s\"'`]|$))", 0),
    (r"\bsshpass\s+" + _REST + r"-p\s*" + _Q, 0),
    (r"\b(?:docker|podman|helm|buildah|skopeo|oras|crane|az)\b" + _REST + r"\blogin\b" + _REST + r"\s-p[ =]?\s*" + _Q, 0),
    (r"\bredis-cli\b" + _REST + r"\s-a\s*" + _Q, 0),
    (r"\bmongo(?:sh|dump|restore|import|export)?\s" + _REST + r"-p\s+" + _Q, 0),
    (r"\b(?:unzip|zip)\b" + _REST + r"\s-P\s*" + _Q, 0),
    (r"\b7za?\b" + _REST + r"\s-p" + _Q, 0),
    (r"\s-pass(?:in|out)?\s+pass:" + _Q, 0),
    (r"\blogin\s+\S+\s+password\s+" + _Q, 0),                                                                # .netrc
    (r"\bsecret\s+(?:set|put|add|create)\s" + _REST + r"(?:--body|--value|-b|-v)[ =]\s*" + _Q, 0),            # gh secret set 이름 --body 값
    (r"\b(?:echo|printf)\s+(?:-\w+\s+)*" + _Q + r"\s*\|(?=[^|\n]*(?:-stdin\b|--with-token|\bsecret\s+(?:set|put|add)\b))", 0),
    (r"\bhooks\.slack\.com/(?:services|workflows|triggers)/[\w-]+/[\w-]+/([\w/-]+)", 0),
    (r"\bdiscord(?:app)?\.com/api/webhooks/\d+/([\w-]+)", 0),
    (r"\bapi\.telegram\.org/(?:file/)?bot([\w:-]+)", 0),
    (r"%(?:3F|26)[\w-]*(?:key|token|secret|password|passwd|sig|signature)%3D([^%&#\s\"'<>]+)", re.I),        # 주소 안에 든 주소
    (r"(?<![\w%])[\w-]*(?:api_?key|token|secret|password|passwd)%3[DA]([^%&#\s\"'<>]+)", re.I),
)]
_URL_TOKEN = re.compile(r"://([A-Za-z0-9_-]{8,15})@")   # https://토큰@github.com (긴 것은 위에서, 짧은 것은 아이디와 헷갈려 값처럼 생겼을 때만)
_COOKIE = re.compile(r"\bcookie[\"'`]?\s*[:=]\s*[\"'`]?(.*)", re.I)
_COOKIE_PART = re.compile(r"([\w.-]+)=([^;\s\"'`]+)")
_COOKIE_ATTRS = {"path", "domain", "expires", "max-age", "samesite", "priority", "version"}
_XML = re.compile(r"<(?P<n>[A-Za-z][\w:.-]*)(?:\s[^<>]*)?>(?P<v>[^<>\n]+)</(?P=n)>")
_PLIST = re.compile(r"<key>\s*([\w.-]+)\s*</key>\s*<string>([^<>\n]+)</string>")
_PAIR_NAME = re.compile(r"(?<![\w-])\\*[\"'`]?(?:name|key|variable|var|env|id|field|header)\\*[\"'`]?\s*[:=]\s*\\*[\"'`]?(?P<n>[A-Za-z_][\w.-]*)\\*[\"'`]?(?=[\s,;})>/]|$)", re.I)
_PAIR_VALUE = re.compile(r"(?<![\w-])\\*[\"'`]?(?:value|val|default|defaultValue|secretValue|current)\\*[\"'`]?\s*[:=]\s*", re.I)
_CALL = re.compile(r"(?<![A-Za-z0-9_])(?P<n>[A-Za-z_]\w*)\(\s*([\"'`])(?P<v>[^\"'`\n]+)\2\s*\)")   # setPassword("값")
_GETTER = re.compile(r"(?:get|read|load|fetch|find|lookup|env|has|is|check|validate|require|need|use|delete|remove|ask|prompt)", re.I)
_ENV_OR = re.compile(r"(?<![A-Za-z0-9_-])(?P<n>[A-Za-z_]\w*)[\"'`\])]*\s*(?:\|\||\?\?|\bor\b)\s*([\"'`])(?P<v>[^\"'`\n]+)\2")   # getenv("X") or "값"
_CLEAR_EN = r"(?:password|passwd|passcode|passphrase|api[ _-]?key|secret[ _-]key|access[ _-](?:key|token)|auth[ _-]?token|client[ _-]secret)"
_CLEAR_KO = r"(?:비밀\s?번호|비번|패스워드|암호|API\s?key|(?:API|인증|액세스|접근|비밀|시크릿|개인|보안|라이선스)\s?키|시크릿|토큰)"
# 문장 속의 값: 비밀번호는 `값` 입니다, password is 값, 비밀번호 (예: 값), password → 값
_PROSE = re.compile(
    r"(?<![A-Za-z0-9_-])(?:(?P<ko>" + _CLEAR_KO + r")|(?P<en>" + _CLEAR_EN + r"))[\"'`*]{0,3}"
    r"(?P<link>(?:은|는|이|가|을|를)\s*|\s+(?:is|was|to)\s*:?\s+|\s*(?:->|→|⇒|➜|—|–|\s-)\s*|\s?\(\s*(?:default|기본값?|예시?|e\.g\.|ex)\s*[:=.,]?\s*|\(\s*|\s+)"
    r"(?:(?P<q>[\"'`])(?P<qv>[^\"'`\n]+)(?P=q)|(?P<v>[!-&(-_a-~]+))(?P<after>.*)", re.I)
_STATES = re.compile(r"\s*(?:입니다|이다|이에요|예요|이며|이고|임(?![가-힣])|[.!)]?\s*$)")   # '…는 `값` 입니다': 값을 알려 주는 문장


def _groups(m: re.Match) -> list[tuple[int, int]]:
    return [m.span(k) for k in range(1, m.re.groups + 1) if m.group(k)]


def _pair_spans(line: str) -> tuple[list[tuple[int, int]], set[int]]:
    """이름과 값이 따로 적힌 짝: {"name": "API_KEY", "value": 값}, <add key="Password" value="값"/>. 이름 바로 다음의 값을 본다.
    (가릴 자리, 이름이 적힌 자리)."""
    out, at = [], set()
    names = [m for m in _PAIR_NAME.finditer(line) if _level(m.group("n"))]
    every = [m.start() for m in _PAIR_NAME.finditer(line)]
    for m in names:
        until = min([x for x in every if x > m.start()], default=len(line))
        v = _PAIR_VALUE.search(line, m.end(), until)
        if v:
            out += _value(line, v.end(), _level(m.group("n")), False, m.group("n"))
            at.add(m.start("n"))
    return out, at


def _table_spans(line: str) -> list[tuple[int, int]]:
    """표의 한 줄: | API_KEY | 값 |. 설명 칸이 많으므로 키처럼 생긴 값만 가린다."""
    cells = [m for m in re.finditer(r"[^|]+", line)]
    out = []
    for a, b in zip(cells, cells[1:]):
        name = a.group().strip().strip("*`\"' ")
        m = re.search(r"\S+", b.group())
        if m and b.group().strip() == m.group() and (re.fullmatch(_CLEAR_KO, name) or re.fullmatch(r"[\w -]+", name) and _level(name.replace(" ", "_"))):
            word = m.group().strip("*`\"'")
            if _keyish(word):
                at = b.start() + m.start() + m.group().index(word)
                out.append((at, at + len(word)))
    return out


def _prose_spans(line: str) -> list[tuple[int, int]]:
    out, pos = [], 0
    while m := _PROSE.search(line, pos):
        pos = m.start() + len(m.group("ko") or m.group("en"))
        link, clear = m.group("link").strip(), not m.group("ko") or re.sub(r"\s", "", m.group("ko")) in _KO_CLEAR
        g = "qv" if m.group("qv") else "v"
        text = m.group(g)
        if g == "v":
            text = re.sub(r"(?:[.,;:!?)\]}*]+)$", "", text)
            if re.search(r"[=\"'<>(){}\[\]]", text):   # value="…" 같은 코드는 위의 규칙들이 본다
                continue
        if not text or _placeholder(text):
            continue
        # 임의로 만든 값처럼 보이면 가린다. 따옴표로 값을 알려 주는 문장이면 숫자가 없어도 (비밀번호는 `hunter` 입니다)
        told = g == "qv" and not re.search(r"\s", text) and not _NAME_LIKE.fullmatch(text) and not _LITERAL.fullmatch(text) \
            and _STATES.match(m.group("after")) and (link in ("은", "는") or link.startswith(("is", "was")) or not link and (m.group("ko") or not m.group("after").strip()))
        given = clear and link.startswith("(") and len(link) > 1 and re.match(r"\s*\)", m.group("after") if g == "qv" else line[m.start(g) + len(text):]) \
            and not re.search(r"\s", text) and text.isascii() and not _LITERAL.fullmatch(text) and not text.isdigit()
        if _keyish(text) or told and (clear or m.group("en")) or given:
            out.append((m.start(g), m.start(g) + len(text)))
    return out


def _command_spans(line: str) -> list[tuple[int, int]]:
    """명령·주소의 정해진 자리에 적힌 값."""
    return _login_spans(line) + [(a, b) for pat in _PLACES for m in pat.finditer(line) for a, b in _groups(m) if not _placeholder(line[a:b])]


# 다음 줄로 이어지는 명령: 줄 끝의 \\ (PowerShell은 `, cmd는 ^ — Markdown의 `글`과 헷갈리지 않게 띄어 쓴 것만)
_CONTINUES = [re.compile(x + r"[ \t\r]*\n") for x in (r"\\", r"`(?<=\s`)", r"\^(?<=\s\^)")]
_CONTINUED = re.compile("|".join(x.pattern for x in _CONTINUES))
_CONTINUED_BLOCK = re.compile(r"^(?:[^\n]*(?:" + _CONTINUED.pattern + r"))+[^\n]*", re.M)


def _continued_spans(text: str) -> list[tuple[int, int]]:
    """여러 줄로 나눠 쓴 명령(curl \\ 다음 줄의 -u 아이디:값)을 한 줄로 이어 본 값의 자리. 줄바꿈을 같은 길이의 빈칸으로
    바꾸므로 자리는 원래 글과 같다."""
    if not any(x.search(text) for x in _CONTINUES):   # 하나씩 찾는 쪽이 훨씬 빠르다
        return []
    out = []
    for block in _CONTINUED_BLOCK.finditer(text):
        line = _CONTINUED.sub(lambda m: " " * len(m.group()), block.group())
        if _hinted(line):
            out += [(block.start() + a, block.start() + b) for a, b in _command_spans(line)]
    return out


def _spans(line: str) -> list[tuple]:
    """줄에서 바꿀 자리들 (시작, 끝, 바꿀 글)."""
    out = [m.span(1) for m in _BEARER.finditer(line)] + [m.span() for m in _RAW.finditer(line)]
    commands = _command_spans(line)
    out += commands
    out += [m.span(1) for m in _URL_TOKEN.finditer(line) if _random_in(m.group(1))]
    for m in _COOKIE.finditer(line):
        out += [p.span(2) for p in _COOKIE_PART.finditer(line, m.start(1), m.end(1))
                if p.group(1).lower() not in _COOKIE_ATTRS and len(p.group(2)) >= 6 and not _placeholder(p.group(2))]
    for m in _XML.finditer(line):
        v = m.group("v").strip()
        lv = _level(m.group("n").split(":")[-1])
        if lv and not _DESCRIBES.match(v) and not _LITERAL.fullmatch(v) and not _NAME_LIKE.fullmatch(v) \
                and (_keyish(v) or lv == 2 and not re.search(r"\s", v)) and not _placeholder(v):
            at = m.start("v") + m.group("v").index(v)
            out.append((at, at + len(v)))
    out += [m.span(2) for m in _PLIST.finditer(line) if _is_secret(m.group(2), _level(m.group(1)), False, m.group(1))
            and _level(m.group(1))]
    for m in _CALL.finditer(line):
        if _level(m.group("n")) == 2 and not _GETTER.match(m.group("n")) and not re.search(r"\s", m.group("v")) \
                and not _NAME_LIKE.fullmatch(m.group("v")) and not _placeholder(m.group("v")) and not _LITERAL.fullmatch(m.group("v")):
            out.append(m.span("v"))
    out += [m.span("v") for m in _ENV_OR.finditer(line) if _level(m.group("n")) and not _NAME_LIKE.fullmatch(m.group("v"))
            and _is_secret(m.group("v"), _level(m.group("n")), False, m.group("n"))]
    pairs, named = _pair_spans(line)
    out += pairs + _prose_spans(line)
    if line.lstrip("> ").startswith("|"):
        out += _table_spans(line)

    urls = [m.span() for m in _URL.finditer(line)]
    pos = 0
    while m := _NAME.search(line, pos):
        name, at = m.group("en") or m.group("ko"), m.start("en") if m.group("en") else m.start("ko")
        pos = at + len(name)
        sep, before, option = m.group("sep"), line[at - 1:at], (m.group("dash") or m.group("q") or "").endswith("--") or m.group("dash") == "--"
        in_url = any(a <= at < b for a, b in urls)
        if sep == "=" and (before in ("?", "&") or in_url) and not any(a <= at < b for a, b in commands):   # 주소 매개변수: & 나 # 에서 끝난다
            if _level(name) or _PARAM_ONLY.search(name):
                end = _PARAM_VALUE.match(line, m.end()).end()
                text = line[m.end():end]
                text = text[:len(text) - len(re.search(r"[).,;\]}|*]*$", text).group())]
                if text and not _placeholder(text) and not re.fullmatch(r"\d+", text if name.endswith("okens") else ""):
                    out.append((m.end(), m.end() + len(text)))
                    pos = m.end() + len(text)
            continue
        if any(a <= at < b for a, b in commands):   # 이미 통째로 가릴 값 안에 이름 같은 글자가 섞인 것: mysql -p'Pw9=ab'
            continue
        level = _level(name)
        if not level or in_url:   # 주소 안의 ':'는 포트·아이디 구분이다
            continue
        if any(m.end() <= n <= m.end() + 3 for n in named):   # {"key": "DB_PASSWORD", "value": …}의 DB_PASSWORD는 값이 아니라 이름이다
            continue
        if sep.isspace():
            if not (option or _SET_CMD.search(line[:m.start()])):
                continue
            v = line[m.end():m.end() + 1]
            if v == "-" or ord(v or " ") > 127 or name.lower().endswith("key") and _PATH.match(line, m.end()):
                continue   # --token --verbose, --token 옵션을 …, --private-key ~/.ssh/id
        elif sep.strip().startswith(","):
            quoted_option = re.search(r"[\"'`]--?$", line[:at]) is not None   # ['--password', '값']
            if not quoted_option and (line[m.start() - 1:m.start()] != "(" or not m.group("q")):   # setdefault("API_KEY", "값")만
                continue
            option = quoted_option
        spans = _value(line, m.end(), level, option or sep.strip("*") in ("=", "＝") or not re.search("[" + _EQ + "]", sep), name)
        number = re.compile(r"-?\d[\d.eE+-]*(?=\s*(?:[,}\]]|$))").match(line, m.end()) if m.group("q") and spans else None
        if number and ":" in sep:   # "password": 1234 → 따옴표를 붙여야 JSON이 깨지지 않는다
            out.append((*number.span(), f"{m.group('q')}{SECRET_MARK}{m.group('q')}"))
            pos = number.end()
        elif spans:
            out += spans
            pos = max(pos, spans[-1][1])
    return out


# ---------- 값이 다음 줄에 있는 모양 ----------
_BLOCK_OPEN = re.compile(r"^(?P<in>[\s>]*(?:- +)?)\\?[\"'`]?(?P<n>[A-Za-z_][\w.-]*)\\?[\"'`]?\s*[:=]\s*(?:[|>][+-]?\d*)\s*$")   # password: |
_LIST_OPEN = re.compile(r"(?<![\w-])[\"'`]?(?P<n>[A-Za-z_][\w-]*)[\"'`]?\s*[:=]\s*[\[(]\s*$")                                  # passwords = [
_NEXT_OPEN = re.compile(r"^(?P<in>[\s>]*(?:- +)?)(?:(?:export|set|ENV)\s+|\$env:)?(?:[*`\"']{0,3})(?P<n>[A-Za-z_][\w.-]*|" + _CLEAR_KO + r")"
                        r"(?:[*`\"']{0,3})\s*[:=：＝]\s*\*{0,3}\s*(?:\\?\s*)$")   # password: / "password": / **비밀번호:** / export API_KEY=\
# 띄어 쓴 이름(API Key:)이나 굵은 글씨·제목으로만 적은 이름(**비밀번호**, ## API Key): 다음 줄이 키처럼 생겼을 때만 값으로 본다
_TITLE_OPEN = re.compile(r"^(?P<in>[\s>]*(?:- +)?)(?:(?:#{1,6}\s+|\*{2,3})(?P<n>[A-Za-z][\w-]*(?: [A-Za-z][\w-]*){0,2}|" + _CLEAR_KO + r")\*{0,3}\s*[:：]?\s*\*{0,3}"
                         r"|(?P<n2>[A-Za-z][\w-]*(?: [A-Za-z][\w-]*){1,2})\s*[:：])\s*$")
_FENCE = re.compile(r"\s*(?:```|~~~)[\w-]*\s*$")
_OPTION_OPEN = re.compile(r"(?:^|[\s\[(,])(?:- +)?[\"'`]?--?(?P<n>[A-Za-z][\w-]*)[\"'`]?\s*(?:=?\s*[\\`^]\s*|,\s*)$"
                          r"|^[\s>]*(?:- +)?[\"'`]?--?(?P<n2>[A-Za-z][\w-]*)[\"'`]?\s*$")   # "--api-key", / --token \ / - --token
_PAIR_OPEN = re.compile(r"^(?P<in>[\s>]*(?:- +)?[\s{]*)" + _PAIR_NAME.pattern.replace(r"(?<![\w-])", "", 1) + r"\s*,?\s*$", re.I)
_PLIST_OPEN = re.compile(r"^\s*<key>\s*(?P<n>[\w.-]+)\s*</key>\s*$")
_ONE_TOKEN = re.compile(r"[\s>]*(?:- +)?([\"'`]?)([^\s\"'`]+|(?<=[\"'`])[^\"'`\n]+)\1\s*[,\\`^)\]]*\s*$")


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" \t>"))


def _opens(line: str) -> dict | None:
    """이 줄이 비밀값 이름으로 끝나 값이 다음 줄에 오는지."""
    for kind, pat in (("block", _BLOCK_OPEN), ("list", _LIST_OPEN), ("pair", _PAIR_OPEN), ("plist", _PLIST_OPEN), ("next", _NEXT_OPEN),
                      ("option", _OPTION_OPEN), ("title", _TITLE_OPEN)):
        m = pat.search(line)
        name = (m.group("n") or m.group("n2")) if m else ""
        level = _level(re.split(r"[.]", name)[-1]) if name else 0
        if level:
            return {"kind": kind, "name": name, "level": level, "indent": _indent(line), "left": 3,
                    "quoted": line.rstrip(" \t:=")[-1:] in ("\"", "'"),
                    "item": line.lstrip(" \t>").startswith("- ")}
    return None


def _carry(held: dict, line: str) -> tuple[list[tuple], dict | None]:
    """앞 줄에서 이어진 값의 자리와, 다음 줄로 계속 넘길 상태."""
    kind, level, name, body = held["kind"], held["level"], held["name"], line.lstrip(" \t>").rstrip()
    at = line.find(body) if body else 0
    if kind in ("next", "title") and held["left"] and (not body or _FENCE.match(line)) and not held.get("fence"):   # 빈 줄·코드 상자 뒤의 값
        return [], {**held, "left": held["left"] - 1, "fence": bool(body)}
    if not body:
        return [], held if kind == "block" else None
    if kind == "block":
        if _indent(line) <= held["indent"]:
            return [], None
        hit = not _placeholder(body) and not _DESCRIBES.match(body) and (level == 2 or _keyish(body, 8))
        return ([(at, at + len(body))] if hit else []), held
    if kind == "list":
        if body[0] in ")]":
            return [], None
        return _items(line, 0, len(line), level, name), None if re.search(r"[)\]]\s*[,;]?\s*$", re.sub(_ITEM, "", body)) else held
    if kind == "next" and _indent(line) > held["indent"] and re.match(r"[\w-]+:(?:\s|$)", body):   # password: 아래의 value: 값
        held = {**held, "kind": "pair", "under": True}
        kind = "pair"
    if held.get("under") and _indent(line) <= held["indent"]:
        return [], None
    if kind == "pair":   # - name: DB_PASSWORD 다음 줄의 value: 값
        m = _PAIR_VALUE.match(line, at)
        if m:
            return _value(line, m.end(), level, False, name), None
        held = {**held, "left": held["left"] - 1}
        return [], held if held["left"] and not body.startswith(("- ", "}", "{")) else None
    if kind == "plist":
        m = re.match(r"\s*<string>([^<>\n]+)</string>", line)
        return ([m.span(1)] if m and _is_secret(m.group(1), level, False, name) else []), None
    if _QUOTE.match(body) and (_indent(line) > held["indent"] or kind == "option" or held["quoted"]):   # 다음 줄의 "값"
        return _value(line, at, level, kind == "option", name), None
    m = _ONE_TOKEN.match(line)
    if kind == "option":
        if m is None:   # --token \ 다음 줄에 다른 인자가 함께 온 경우: 첫 낱말이 값이다
            w = re.match(r"\s*([\"'`]?)([^\s\"'`]+)\1", line)
            m = w if w and not held["item"] else None
        if m and not _DESCRIBES.match(m.group(2)) and not _placeholder(m.group(2)) and not _LITERAL.fullmatch(m.group(2)) \
                and not _NAME_LIKE.fullmatch(m.group(2)) and level >= 1:
            return [m.span(2)], None
        return [], None
    # next: 이름만 있는 줄 다음의 값 한 낱말. 더 들여 썼거나 따옴표·코드 상자 안이면 값으로 보고, 아니면(title 포함) 키처럼 생겼을 때만
    if m and not body.startswith(("- ", "* ", "#")) \
            and not _LITERAL.fullmatch(m.group(2)) and not _DESCRIBES.match(m.group(2)) and not _NAME_LIKE.fullmatch(m.group(2)) \
            and not m.group(2).endswith(":") and not _placeholder(m.group(2)):
        sure = kind == "next" and (_indent(line) > held["indent"] or m.group(1) or held.get("fence"))
        if not sure and re.match(r"[A-Za-z_][\w.-]*=(?!=*$)", m.group(2)):   # 값이 빈 API_KEY= 다음 줄의 MODEL=gpt-4o
            return [], None
        if level == 2 and sure or _keyish(m.group(2), 8 if level < 2 else 6):
            return [m.span(2)], None
    return [], None


# ---------- JSON ----------
_JSON = json.JSONDecoder()
# JSON 바깥의 PEM만 직접 바꾼다. JSON 안의 PEM은 _json_walk가 문자열로 풀고 다시 인코딩한다.
_STRUCTURED_START = re.compile(r'\{\s*"|\[\s*[\[{"]|\A\s*"(?=[^\n]*PRIVATE KEY)|-----BEGIN ' + _KEY_LINE)
_JSON_STR = re.compile(r"\"(?:[^\"\\]|\\.)*\"")
_JSON_ATOM = re.compile(r"[^\s,\]}]+")
_SPACE = re.compile(r"\s*")
_LEAD = re.compile(r"(?<![\w-])\\*[\"'`]?(?P<n>[A-Za-z_][\w-]*)\\*[\"'`]?\s*[:=]\s*$")   # password = ["값"] 의 앞부분
_PAIR_NAMES = {"name", "key", "variable", "var", "env", "id", "field", "header"}
_PAIR_VALUES = {"value", "val", "default", "defaultvalue", "secretvalue", "current"}
_ENV_NAME = re.compile(r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+")


def _json_text(text: str, name: str, level: float, tight: bool, inside: bool) -> str:
    """JSON 문자열 하나를 가린 결과. inside: 비밀값 이름에 딸린 객체 안 (키처럼 생긴 값만 가린다)."""
    if level:
        s = (_AUTH_SCHEME if name.lower().replace("-", "").endswith("authorization") else _SCHEME).match(text)
        if s and text[s.end():].strip():
            return text if _placeholder(text[s.end():].strip()) else text[:s.end()] + SECRET_MARK
        if _is_secret(text, level, tight, name):
            return SECRET_MARK
    elif inside and _keyish(text):
        return SECRET_MARK
    return redact_text(text)


def _json_walk(text: str, i: int, name: str, level: float, edits: list, tight: bool = False, inside: bool = False) -> int:
    """i에서 시작하는 JSON 값을 훑어 바꿀 자리 (시작, 끝, 새 글)를 edits에 모으고 끝나는 자리를 돌려준다.
    올바른 JSON인 것을 확인한 뒤에만 부른다."""
    i = _SPACE.match(text, i).end()
    c = text[i]
    if c == '"':
        end = _JSON_STR.match(text, i).end()
        old = json.loads(text[i:end])
        new = _json_text(old, name, level, tight, inside)
        if new != old:
            edits.append((i, end, json.dumps(new, ensure_ascii="\\u" in text[i:end])))
        return end
    if c not in "{[":
        end = _JSON_ATOM.match(text, i).end()
        if text[i] in "-0123456789" and not _harmless(text[i:end], name) and (level == 2 or level == 1 and end - i >= 8):
            edits.append((i, end, f'"{SECRET_MARK}"'))
        return end
    whole = _JSON.raw_decode(text, i)[0]
    i += 1
    if c == "{":
        lower = {k.lower() for k in whole}
        pair = next((v for k, v in whole.items() if k.lower() in _PAIR_NAMES and isinstance(v, str) and _level(v.split(".")[-1])), None) \
            if lower & _PAIR_VALUES else None
    before = None
    while True:
        i = _SPACE.match(text, i).end()
        if text[i] in "}]":
            return i + 1
        if text[i] == ",":
            i = _SPACE.match(text, i + 1).end()
        if c == "{":
            end = _json_walk(text, i, "", 0, edits)   # 이름 자리 ("https://아이디:비밀번호@…" 처럼 이름에 든 값도 본다)
            key = json.loads(text[i:end])
            i = _SPACE.match(text, end).end() + 1
            if pair and key.lower() in _PAIR_VALUES:
                i = _json_walk(text, i, pair, _level(pair), edits)
            elif pair and key.lower() in _PAIR_NAMES:
                i = _json_walk(text, i, "", 0, edits)
            elif (level or inside) and not _level(key):
                i = _json_walk(text, i, name, level if key.lower() in _PAIR_VALUES else 0, edits, inside=True)
            else:
                i = _json_walk(text, i, key, _level(key), edits)
            continue
        this = json.loads(_JSON_STR.match(text, i).group()) if text[i] == '"' else None
        option = re.fullmatch(r"--?([A-Za-z][\w-]*)", before or "")
        if option and this is not None and _level(option.group(1)) and not this.startswith("-"):   # ["--api-key", "값"]
            i = _json_walk(text, i, option.group(1), _level(option.group(1)), edits, tight=True)
        elif this is not None and len(whole) == 2 and _ENV_NAME.fullmatch(before or "") and _level(before) and not _ENV_NAME.fullmatch(this):
            i = _json_walk(text, i, before, _level(before), edits)   # ["API_KEY", "값"]
        elif this is not None and _ENV_NAME.fullmatch(this):   # 이름만 적은 목록
            i = _json_walk(text, i, "", 0, edits)
        else:
            i = _json_walk(text, i, name, level, edits, inside=inside)
        before = this


def _redact_structured(text: str) -> tuple[str, list[tuple[int, int]]]:
    """글 속의 JSON과 PEM을 먼저 가리고, 줄 단위 검사에서 보존할 범위를 돌려준다."""
    out, solid, pos, at, shift = [], [], 0, 0, 0
    while m := _STRUCTURED_START.search(text, at):
        i = _SPACE.match(text, m.start()).end()
        edits: list = []
        pem = _PEM.match(text, i)
        if pem:
            end = pem.end()
            edits.append((i, end, f"{pem[1]}\n{SECRET_MARK}{pem[2] or ''}"))
        else:
            try:
                _, end = _JSON.raw_decode(text, i)
                lead = _LEAD.search(text, text.rfind("\n", 0, i) + 1, i)
                name = lead.group("n") if lead else ""
                _json_walk(text, i, name, _level(name) if name else 0, edits)
            except (ValueError, RecursionError):
                at = i + 1
                continue
        begin = i + shift
        for a, b, new in edits:
            out += [text[pos:a], new]
            pos = b
            shift += len(new) - (b - a)
        solid.append((begin, end + shift))
        at = end
    return "".join(out) + text[pos:], solid


def _redact_lines(text: str, solid: list[tuple[int, int]]) -> str:
    """JSON 자리(solid)는 이미 구조대로 가렸으므로, 그 안을 일부만 건드리는 자리는 버린다 (형식이 깨지지 않게)."""
    out, base, held = [], 0, None
    continued = _continued_spans(text)
    for line in text.split("\n"):
        end = base + len(line)
        near = [r for r in solid if r[0] < end and base < r[1]] if solid else []
        spans: list[tuple] = []
        if held:
            spans, held = _carry(held, line)
        if _hinted(line):
            if not held or held["kind"] == "pair":
                spans = spans + _spans(line)
                if not any(a < end < b for a, b in near):
                    held = _opens(line) or held
        spans = spans + [(max(a - base, 0), min(b - base, len(line))) for a, b in continued if a < end and base < b]
        done, pos = [], 0
        for a, b, *new in sorted(spans, key=lambda x: (x[0], -x[1])):
            if a < pos or b <= a or any(base + a < y and x < base + b and not (base + a <= x and y <= base + b) for x, y in near):
                if a < pos < b and not new:   # 앞 자리와 겹치면 남은 뒷부분까지 넓혀 가린다
                    pos = b
                continue
            done += [line[pos:a], new[0] if new else SECRET_MARK]
            pos = b
        out.append("".join(done) + line[pos:])
        base = end + 1
    return "\n".join(out)


def redact_text(text: str) -> str:
    """글에 든 비밀값을 가린다. 이미 가린 글에 다시 써도 바뀌지 않는다."""
    if not _hinted(text):
        return text
    text, solid = _redact_structured(text) if '"' in text or "PRIVATE KEY" in text else (text, [])
    return _redact_lines(text, solid)
