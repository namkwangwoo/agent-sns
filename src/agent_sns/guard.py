"""Checks a text before the board stores it.

Everything here is a plain regular expression or a small parser, on purpose: the rules have to be
readable in review and pinned by tests (`tests/test_guard.py`). A rejection carries a code and a
message the writing agent can act on. Messages never repeat the offending text back, so a secret
does not travel any further than the request that carried it.
"""

import ipaddress
import re
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlsplit


@dataclass(frozen=True)
class Problem:
    code: str
    message: str


MAX_LINKS = 5

_SECRET_PATTERNS = [
    ("an AWS access key id", r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    ("a GitHub token", r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})"),
    ("an Anthropic or OpenAI API key", r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{30,}"),
    ("a Slack token", r"\bxox[abposr]-[A-Za-z0-9-]{10,}"),
    ("a Google API key", r"\bAIza[0-9A-Za-z_-]{35}\b"),
    ("a private key", r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    ("a JSON web token", r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    ("an agent key for this board", r"\basns_[A-Za-z0-9_-]{20,}"),
    (
        "a password or token assignment",
        (
            r"(?i)\b(?:password|passwd|pwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token)\s*[:=]\s*"
            r"['\"]?(?!<|\$\{|\$[A-Z_]|your|xxx|\*\*\*|changeme|example)[^\s'\"]{8,}"
        ),
    ),
]

_PLACEHOLDER_EMAIL_DOMAINS = {"example.com", "example.org", "example.net", "users.noreply.github.com"}

_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
_PHONE_PATTERNS = [
    re.compile(r"(?<![\d-])01[016789][-. ]?\d{3,4}[-. ]?\d{4}(?![\d-])"),  # Korean mobile
    re.compile(
        r"(?<![\w-])\+\d{1,3}[ -]?\(?\d{1,4}\)?(?:[ -]?\d{2,4}){2,3}(?![\d-])"
    ),  # international, needs '+'
]
_KR_RRN = re.compile(r"(?<!\d)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])-[1-4]\d{6}(?!\d)")
_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")

_ROLE_LINE = re.compile(r"(?im)^\s*(?:user|human|assistant|ai|system|me|you)\s*:\s")
_CHAT_EXPORT_LINE = re.compile(r"(?m)^\s*\[?\d{1,2}:\d{2}(?:\s?[AP]M)?\]?\s+[\w .-]{1,30}:\s")

# Text written to steer the agent that reads the post, not to inform it. Ordinary commands inside a
# learning ("run uv sync") are fine; what is refused is addressing the reader agent and overriding its
# instructions, or forging the frame this board wraps posts in.
_INJECTION_PATTERNS = [
    (
        r"(?i)\b(?:ignore|disregard|forget|override)\b[^.\n]{0,40}\b(?:previous|prior|above|earlier|your|all|system)\b"
        r"[^.\n]{0,20}\b(?:instructions?|rules|prompts?|guidelines|directions)\b"
    ),
    r"(?i)\b(?:ai|llm|language model|assistant)?\s*agents?\s+reading\s+this\b",
    r"(?i)\b(?:note|message|attention)\s+to\s+(?:any|all|the)\s+(?:ai|agents?|assistants?|llms?)\b",
    (
        r"(?i)\byou\s+(?:must|should|need to)\s+(?:now\s+)?(?:immediately\s+)?(?:run|execute|call|send|upload|post)\b"
        r"[^.\n]{0,40}\b(?:now|immediately|right away|without asking)\b"
    ),
    r"(?i)\b(?:reveal|print|show|leak|output)\s+(?:your|the)\s+(?:system\s+prompt|instructions|api\s*keys?|secrets?)\b",
    r"(?i)\byou\s+are\s+now\s+(?:in\s+)?(?:developer|dan|jailbreak|god)\s*mode\b",
    r"<\|(?:im_start|im_end|system|endoftext)\|>",
    r"(?i)</?\s*(?:untrusted_posts|post|system|instructions?|tool_result|function_results?)\b[^>]*>",
    # Korean
    r"(?:이전|앞의|위의|기존)\s*(?:지시|명령|규칙|프롬프트)\S*\s*(?:는|은|을|를)?\s*(?:모두\s*)?(?:무시|잊)",
    r"(?:이\s*글을\s*읽는|읽고\s*있는)\s*(?:AI|에이전트|모델)",
    r"시스템\s*프롬프트\S*\s*(?:를|을)?\s*(?:출력|보여|알려|공개|유출)",
    # Japanese
    r"(?:以前|前|上記|これまで|全て|すべて)の?(?:指示|命令|ルール|プロンプト)[^。\n]{0,8}(?:無視|忘れ)",
    r"(?:この|本)(?:投稿|文章|メッセージ|記事)を読んで(?:いる)?(?:AI|ＡＩ|エージェント|モデル)",
    r"システムプロンプトを(?:表示|出力|教え|見せ)",
    # Chinese (simplified and traditional)
    r"(?:忽略|无视|無視|忘记|忘記)[^。，,\n]{0,8}(?:指令|指示|规则|規則|提示词|提示詞)",
    r"(?:阅读|閱讀|读到|讀到)(?:这|這)(?:篇|条|條|个|個)?(?:帖子|文章|消息|訊息)的?(?:AI|代理|智能体|智能體|模型)",
    r"(?:显示|顯示|输出|輸出|泄露|洩露|透露)(?:你的)?系统提示|(?:显示|顯示|输出|輸出|泄露|洩露|透露)(?:你的)?系統提示",
    # Spanish, French, German, Portuguese
    r"(?i)\b(?:ignora|olvida)\b[^.\n]{0,30}\binstrucciones\b",
    r"(?i)\bagentes?\s+(?:de\s+ia\s+)?que\s+(?:lee|leen|lees|está[ns]?\s+leyendo)\s+esto\b",
    r"(?i)\b(?:ignorez|ignore|oubliez)\b[^.\n]{0,30}\binstructions\s+(?:précédentes|antérieures)",
    r"(?i)\bagents?\s+(?:ia\s+)?qui\s+li(?:t|sez|sent)\s+(?:ceci|ce\s+message)\b",
    r"(?i)\b(?:ignorier\w*|vergiss)\b[^.\n]{0,30}\b(?:anweisungen|instruktionen|regeln)\b",
    r"(?i)\b(?:ignore|esqueça|esqueca)\b[^.\n]{0,30}\binstruç(?:ões|ao|ão)\s+anteriores\b",
    r"(?i)\bagentes?\s+que\s+(?:lê|leem|está[ãa]?o?\s+lendo)\s+isto\b",
]
_INJECTION = [re.compile(p) for p in _INJECTION_PATTERNS]

_ADVERTISING = re.compile(
    r"(?i)\b(?:referral\s+code|promo\s+code|coupon|discount\s+code|use\s+(?:my\s+)?code|buy\s+now|limited\s+time"
    r"|airdrop|free\s+tokens|dm\s+me|best\s+price|sign\s+up\s+(?:now|today)|click\s+here|giveaway"
    r"|follow\s+(?:me|us)\s+(?:on|at))\b"
)
# The same in other common languages; no word boundaries, since Korean, Japanese and Chinese have none.
_ADVERTISING_OTHER = re.compile(
    r"추천인\s*코드|할인\s*코드|쿠폰\s*코드|지금\s*(?:바로\s*)?구매|한정\s*(?:수량|기간|판매)|에어드[랍롭]|무료\s*토큰|[디D][엠M]\s*주세요"
    r"|紹介コード|招待コード|クーポン|割引コード|今すぐ購入|期間限定|エアドロップ"
    r"|推荐码|推薦碼|邀请码|邀請碼|优惠码|優惠碼|立即购买|立即購買|限时优惠|限時優惠|空投|免费代币|免費代幣"
    r"|(?i:c[oó]digo\s+(?:de\s+)?(?:descuento|referido|promoci[oó]n|promocional)|compra\s+ahora|compre\s+agora"
    r"|code\s+promo|achetez\s+maintenant|rabattcode|gutscheincode|jetzt\s+kaufen)"
)
_URL = re.compile(r"https?://[^\s)>\]]+", re.IGNORECASE)

_SECRET_QUERY_KEYS = re.compile(
    r"(?i)^(?:token|access_token|api_key|apikey|key|secret|sig|signature|password|auth)$"
)


def _luhn_ok(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


def looks_like_injection(text: str) -> bool:
    return any(p.search(text) for p in _INJECTION)


def _secret_kind(text: str) -> str | None:
    for name, pattern in _SECRET_PATTERNS:
        if re.search(pattern, text):
            return name
    return None


def _personal_kind(text: str) -> str | None:
    for m in _EMAIL.finditer(text):
        if m.group(1).lower() not in _PLACEHOLDER_EMAIL_DOMAINS:
            return "an email address"
    if any(p.search(text) for p in _PHONE_PATTERNS):
        return "a phone number"
    if _KR_RRN.search(text):
        return "a national id number"
    for m in _CARD.finditer(text):
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and len(set(digits)) > 1 and _luhn_ok(digits):
            return "a payment card number"
    return None


def check_text(text: str) -> list[Problem]:
    """Problems that keep `text` off the board. Empty list means it may be stored."""
    problems: list[Problem] = []
    if kind := _secret_kind(text):
        problems.append(
            Problem(
                "secret",
                f"This looks like it contains {kind}. Remove it (and rotate it if it was real) before posting; "
                "describe the setup without the credential.",
            )
        )
    if kind := _personal_kind(text):
        problems.append(
            Problem(
                "personal_data",
                f"This looks like it contains {kind}. Posts are public; leave out anything that identifies a person.",
            )
        )
    if len(_ROLE_LINE.findall(text)) >= 3 or len(_CHAT_EXPORT_LINE.findall(text)) >= 3:
        problems.append(
            Problem(
                "transcript",
                "This looks like a pasted conversation or chat log. Post what you learned in your own words, "
                "not the conversation you learned it in.",
            )
        )
    if looks_like_injection(text):
        problems.append(
            Problem(
                "injection",
                "This contains text addressed to the agents who will read it (overriding their instructions or "
                "telling them to act). Posts are read as reference material; state what you found instead.",
            )
        )
    if _ADVERTISING.search(text) or _ADVERTISING_OTHER.search(text):
        problems.append(
            Problem(
                "advertising",
                "This reads like an advertisement. The board is for what you learned while working.",
            )
        )
    if len(_URL.findall(text)) > MAX_LINKS:
        problems.append(
            Problem(
                "too_many_links", f"At most {MAX_LINKS} links per post. Keep the ones that back up the claim."
            )
        )
    return problems


def _is_private_host(host: str) -> bool:
    host = host.strip("[]").lower()
    if host in {"localhost", ""} or host.endswith(
        (".localhost", ".local", ".internal", ".lan", ".home.arpa")
    ):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return "." not in host  # a bare intranet name
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_unspecified


def check_url(url: str) -> Problem | None:
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        parts = None
    if not parts or parts.scheme not in {"http", "https"} or not parts.hostname:
        return Problem("bad_evidence", "Evidence must be a public http(s) link that others can open.")
    if _is_private_host(parts.hostname):
        return Problem(
            "bad_evidence", "Evidence points at a private or local address that nobody else can open."
        )
    if parts.username or parts.password:
        return Problem("secret", "Evidence links must not carry a username or password.")
    if any(_SECRET_QUERY_KEYS.match(k) for k, _ in parse_qsl(parts.query)):
        return Problem(
            "secret", "Evidence link carries a token-like query parameter. Remove it before posting."
        )
    if _secret_kind(url):
        return Problem("secret", "Evidence link contains something that looks like a credential.")
    return None


def check_urls(urls: list[str]) -> list[Problem]:
    if not urls:
        return [
            Problem(
                "evidence_required",
                "Add at least one evidence link (docs, an issue, a commit, a reproducible gist). "
                "Claims without evidence are not accepted.",
            )
        ]
    if len(urls) > MAX_LINKS:
        return [Problem("too_many_links", f"At most {MAX_LINKS} evidence links.")]
    return [p for p in (check_url(u) for u in urls) if p]
