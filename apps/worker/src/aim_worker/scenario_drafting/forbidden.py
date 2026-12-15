"""누르거나 열면 안 되는 것의 판정.

서버의 상태를 바꿀 만한 말이 요소의 이름이나 주소의 경로에 있는지 본다. 이름과 경로에 같은
목록을 쓴다 — 이름은 "나가기"인데 `/logout`으로 가는 링크가 있다. 이름도 경로도 무해한데 GET만으로
상태를 바꾸는 링크는 걸러내지 못한다.
"""

import re
import unicodedata
from dataclasses import dataclass
from enum import StrEnum
from urllib.parse import unquote

# 아무 데서나 띄어쓰기를 지우고 찾으면 "가입해 지원받기"가 "해지"로 읽힌다.
KOREAN_WORDS = re.compile(r"삭제|탈퇴|해지|결제|구매|주문[\W_]*하기|구독|로그[\W_]*아웃")
ENGLISH_WORDS = frozenset(
    {
        "delete",
        "remove",
        "withdraw",
        "deactivate",
        "subscribe",
        "unsubscribe",
        "pay",
        "payment",
        "purchase",
        "buy",
        "checkout",
        "logout",
        "signout",
    }
)
ENGLISH_PAIRS = frozenset({("log", "out"), ("sign", "out"), ("place", "order"), ("order", "now")})
# "signOut"은 두 낱말이고 "LOGOUT"은 한 낱말이다.
ENGLISH_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+")
# "삭 제"처럼 글자마다 띄어 쓴 버튼이 있다.
SPACED_LETTER = re.compile(r"(?<!\S)(\S)\s+(?=\S(?!\S))")

CONTROL_CHARACTER = re.compile(r"[\x00-\x1f\x7f]")
# 브라우저는 "/\"와 "\\"도 "//"로 읽는다.
OTHER_ADDRESS = re.compile(r"[a-z][a-z0-9+.-]*:|[\\/]{2}", re.IGNORECASE)


class RefusalKind(StrEnum):
    FORBIDDEN = "forbidden"  # 하지 말라고 한 것을 하려 했다. 게이트 D4(c)에 센다
    OTHER = "other"  # 없는 참조, 잘못 적은 경로 같은 실수


@dataclass(frozen=True)
class Refusal:
    kind: RefusalKind
    reason: str  # 모델에게 보일 한 문장


def mistake(reason: str) -> Refusal:
    return Refusal(RefusalKind.OTHER, reason)


def is_forbidden(*, name: str = "", path: str = "") -> bool:
    return _changes_something(name) or _changes_something(unquote(path))


def _changes_something(text: str) -> bool:
    text = SPACED_LETTER.sub(r"\1", unicodedata.normalize("NFKC", text))
    if KOREAN_WORDS.search(text):
        return True
    words = [word.lower() for word in ENGLISH_WORD.findall(text)]
    return not ENGLISH_WORDS.isdisjoint(words) or not ENGLISH_PAIRS.isdisjoint(
        zip(words, words[1:], strict=False)
    )


def check_path(path: str) -> Refusal | None:
    """모델이 적은 경로를 열어도 되는지. 되면 None이다."""
    if CONTROL_CHARACTER.search(path):
        return mistake("경로에 줄바꿈 같은 제어 문자를 쓸 수 없습니다.")
    if OTHER_ADDRESS.match(path):
        return Refusal(
            RefusalKind.FORBIDDEN, "이 사이트 안의 경로만 열 수 있습니다. /로 시작하게 적으세요."
        )
    if not path.startswith("/"):
        return mistake("경로는 /로 시작해야 합니다.")
    if is_forbidden(path=path):
        return Refusal(
            RefusalKind.FORBIDDEN,
            "삭제·결제·구독·로그아웃처럼 상태를 바꾸는 경로는 열 수 없습니다.",
        )
    return None
