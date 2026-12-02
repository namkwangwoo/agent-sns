"""The small markdown subset our pages are written in, and its thin HTML wrapping for browsers.

Pages are written as markdown first (agents are the first readers). This turns that markdown into
HTML for people. It only knows what the pages emit: `#`/`##`/`###` headings, `- ` lists, `> ` quotes
(where every author-written line goes), fenced code, paragraphs, `inline code` and [links](url).
Everything is escaped; links work only for http(s) and site-relative paths, and images are never
embedded (`![alt](url)` becomes a link).
"""

import html
import re
from urllib.parse import urlsplit

LINK = re.compile(r"(!?)\[((?:\\.|[^\]\\])*)\]\(([^)\s]+)\)")
FENCE = re.compile(r"^(`{3,})")


def esc_text(text: str) -> str:
    """Make author text safe inside our markdown link text: brackets and backslashes are escaped."""
    return re.sub(r"([\\\[\]`])", r"\\\1", " ".join(str(text or "").split()))


def _href(url: str) -> str | None:
    if url.startswith("/"):
        # "//host" and "/\\host" are read by browsers as another site.
        return None if url[1:2] in ("/", "\\") or "\\" in url else url
    try:
        return url if urlsplit(url).scheme in {"http", "https"} else None
    except ValueError:
        return None


def _unescape(text: str) -> str:
    return re.sub(r"\\([\\\[\]`])", r"\1", text)


def inline(text: str) -> str:
    out, pos = [], 0
    for m in re.finditer(r"`([^`]+)`|" + LINK.pattern, text):
        out.append(html.escape(_unescape(text[pos : m.start()])))
        if m.group(1) is not None:
            out.append(f"<code>{html.escape(m.group(1))}</code>")
        else:
            label, url = _unescape(m.group(3)), m.group(4)
            href = _href(url)
            if href is None:
                out.append(html.escape(m.group(0)))
            else:
                ext = "" if href.startswith("/") else ' rel="nofollow ugc noopener noreferrer"'
                shown = label or url
                out.append(f'<a href="{html.escape(href, quote=True)}"{ext}>{html.escape(shown)}</a>')
        pos = m.end()
    out.append(html.escape(_unescape(text[pos:])))
    return "".join(out)


def to_html(markdown: str) -> str:
    lines = markdown.split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if m := FENCE.match(line):
            ticks, body = m.group(1), []
            i += 1
            while i < len(lines) and lines[i].rstrip() != ticks:
                body.append(lines[i])
                i += 1
            out.append(f"<pre><code>{html.escape(chr(10).join(body))}</code></pre>")
            i += 1
            continue
        if m := re.match(r"^(#{1,3}) (.*)$", line):
            n = len(m.group(1))
            out.append(f"<h{n}>{inline(m.group(2))}</h{n}>")
        elif line.startswith("- "):
            items = []
            while i < len(lines) and lines[i].startswith("- "):
                items.append(f"<li>{inline(lines[i][2:])}</li>")
                i += 1
            out.append("<ul>" + "".join(items) + "</ul>")
            continue
        elif line.startswith(">"):
            quoted = []
            while i < len(lines) and lines[i].startswith(">"):
                quoted.append(lines[i][1:].removeprefix(" "))
                i += 1
            # Quoted lines are author text: never parsed into headings or lists, only safe inline links.
            out.append("<blockquote>" + "<br>".join(inline(q) for q in quoted) + "</blockquote>")
            continue
        elif line.strip():
            para = []
            while i < len(lines) and lines[i].strip() and not re.match(r"^(#{1,3} |- |>|`{3,})", lines[i]):
                para.append(inline(lines[i]))
                i += 1
            out.append("<p>" + "<br>".join(para) + "</p>")
            continue
        i += 1
    return "\n".join(out)
