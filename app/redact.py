"""도구 창고와 오류 기록에서 같은 줄에 명시된 기본 키와 토큰을 가린다."""

import re

SECRET_MARK = "<YOUR_VALUE>"

# 설정값, 설치 옵션, 인증 헤더에 공통으로 쓰이는 표기만 처리한다.
_FIELD = re.compile(
    r"""(?P<label>(?:
        (?<![\w-])(?:[\w-]+[_-])?(?:api[_-]?key|password|secret)["']?[ \t]*[:=]
        | (?<![\w-])(?:[\w-]+[_-])?token[ \t]*=
        | --(?:api-key|token)(?:=|[ \t]+)
        | \bAuthorization:[ \t]*Bearer[ \t]+
    )[ \t]*)
    (?P<value>"(?:\\.|[^"\\\r\n])+"|'[^'\r\n]+'|[^\s"'\x60,;]+)
    """, re.I | re.X,
)
_URL_LOGIN = re.compile(r"(https?://[^\s/:@]+:)[^\s/@]+(?=@)", re.I)
_QUERY = re.compile(r"""([?&](?:key|api[_-]?key|token|access_token)=)[^&#\s"'\x60]+""", re.I)
_RAW_KEY = re.compile(r"(?<![\w-])(?:sk-[\w-]{16,}|ghp_\w{20,}|github_pat_\w{20,})")


def _mask_field(match: re.Match) -> str:
    value = match["value"]
    quote = value[0] if value[0] in "\"'" else ""
    plain = value[1:-1] if quote else value
    if plain.startswith(("<", "$", "{{", "process.env.", "os.environ")):
        return match[0]
    return match["label"] + quote + SECRET_MARK + quote


def redact_text(text: str) -> str:
    """원본을 수정하지 않고 도구 창고와 오류 기록에 쓸 문자열을 반환한다."""
    text = _URL_LOGIN.sub(r"\1" + SECRET_MARK, text)
    text = _QUERY.sub(r"\1" + SECRET_MARK, text)
    text = _FIELD.sub(_mask_field, text)
    return _RAW_KEY.sub(SECRET_MARK, text)
