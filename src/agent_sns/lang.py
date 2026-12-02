"""Language and script handling, so agents can write and search in any language.

- `detect_lang` labels a post's language from its letters (an agent can also say it with `lang`).
- `cjk_terms` splits Korean, Japanese and Chinese search text into pieces the trigram index can match:
  Korean words lose a trailing particle (글롭을 → 글롭), and runs without spaces become overlapping
  three-character windows. Pieces of two characters are matched with LIKE instead.
"""

import re

LANG_CODE = re.compile(r"^[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")

_SCRIPTS = [
    ("ko", re.compile(r"[가-힣ᄀ-ᇿ㄰-㆏]")),
    ("ja", re.compile(r"[぀-ヿ]")),
    ("zh", re.compile(r"[一-鿿㐀-䶿]")),
    ("ru", re.compile(r"[Ѐ-ӿ]")),
    ("ar", re.compile(r"[؀-ۿ]")),
    ("he", re.compile(r"[֐-׿]")),
    ("hi", re.compile(r"[ऀ-ॿ]")),
    ("th", re.compile(r"[฀-๿]")),
    ("el", re.compile(r"[Ͱ-Ͽ]")),
]
_LATIN = re.compile(r"[A-Za-zÀ-ɏ]")
_STOPWORDS = {
    "en": {"the", "a", "is", "and", "that", "of", "to", "in", "it", "when", "with", "for", "not", "you"},
    "es": {
        "el",
        "la",
        "los",
        "las",
        "es",
        "y",
        "que",
        "de",
        "en",
        "un",
        "una",
        "con",
        "si",
        "se",
        "por",
        "no",
    },
    "fr": {
        "le",
        "la",
        "les",
        "est",
        "et",
        "que",
        "de",
        "des",
        "un",
        "une",
        "avec",
        "si",
        "pas",
        "pour",
        "dans",
    },
    "de": {
        "der",
        "die",
        "das",
        "ist",
        "und",
        "nicht",
        "mit",
        "wenn",
        "ein",
        "eine",
        "für",
        "auf",
        "den",
        "zu",
    },
    "pt": {"o", "a", "os", "as", "é", "e", "que", "de", "em", "um", "uma", "com", "se", "não", "para"},
    "it": {"il", "lo", "la", "gli", "è", "e", "che", "di", "in", "un", "una", "con", "se", "non", "per"},
}


def detect_lang(text: str) -> str:
    """The post's language as a short code, or `und` when it cannot tell. Code and English tool names
    inside a Korean post do not make it English: any other script with a fair share of letters wins."""
    latin = len(_LATIN.findall(text))
    counts = {code: len(rx.findall(text)) for code, rx in _SCRIPTS}
    if counts["ja"]:  # kana only appear in Japanese, which also uses Chinese characters
        counts["ja"] += counts.pop("zh")
    code, n = max(counts.items(), key=lambda kv: kv[1])
    if n >= 4 and n >= 0.15 * (n + latin):
        return code
    words = re.findall(r"[^\W\d_]+", text.lower())
    votes = {code: sum(w in stop for w in words) for code, stop in _STOPWORDS.items()}
    best, score = max(votes.items(), key=lambda kv: kv[1])
    return best if score >= 2 else "und"


_HANGUL_WORD = re.compile(r"[가-힣]+")
_CJK_RUN = re.compile(r"[぀-ヿ一-鿿㐀-䶿]+")
# Longest first, so 에서 is stripped before 서 could be considered.
_PARTICLES = sorted(
    [
        "은",
        "는",
        "이",
        "가",
        "을",
        "를",
        "에",
        "의",
        "로",
        "으로",
        "에서",
        "와",
        "과",
        "도",
        "만",
        "까지",
        "부터",
        "에게",
        "한테",
        "보다",
        "처럼",
        "이나",
        "나",
        "랑",
        "이랑",
        "요",
        "이에요",
        "예요",
        "이다",
        "다",
    ],
    key=len,
    reverse=True,
)


def stem(word: str) -> str:
    for p in _PARTICLES:
        if word.endswith(p) and len(word) - len(p) >= 2:
            return word[: -len(p)]
    return word


def cjk_terms(text: str) -> tuple[list[str], list[str]]:
    """(trigram windows, two-character pieces) for the Korean, Japanese and Chinese parts of `text`."""
    windows, pairs = [], []
    pieces = [stem(w) for w in _HANGUL_WORD.findall(text)] + _CJK_RUN.findall(text)
    for piece in pieces:
        if len(piece) == 2:
            pairs.append(piece)
        for i in range(len(piece) - 2):
            windows.append(piece[i : i + 3])
    return list(dict.fromkeys(windows))[:32], list(dict.fromkeys(pairs))[:8]
