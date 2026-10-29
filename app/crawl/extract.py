"""Extract structured facts and visible text from an HTML page (stdlib parser only)."""

import html
import json
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any, cast
from urllib.parse import urljoin

_SKIP = {"script", "style", "noscript", "template", "svg", "iframe"}
_BLOCK = {
    "p",
    "div",
    "li",
    "br",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "tr",
    "section",
    "article",
    "header",
    "footer",
    "nav",
    "td",
    "address",
}
_VOID = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "source",
    "track",
    "wbr",
}
_REGION_TAGS = {"header": "header", "footer": "footer", "nav": "nav"}
_REGION_HINT = re.compile(r"\b(footer|header|social|socials|follow|nav)\b|social", re.I)
MAX_TEXT_CHARS = 100_000
_HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
CONTEXT_CHARS = 60

Region = str  # "header" | "footer" | "nav" | "social" | "body"


@dataclass(frozen=True, slots=True)
class Link:
    url: str
    text: str
    region: Region = "body"
    embed: bool = False
    context: str = ""  # visible text just before the link, e.g. "Website designed by"


@dataclass
class PageFacts:
    title: str | None = None
    meta: dict[str, str] = field(default_factory=dict[str, str])  # name/property -> content
    json_ld: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    links: list[Link] = field(default_factory=list[Link])
    text: str = ""
    # The same visible text with headings (#) and list items (-) kept, for reading and for
    # crawl output. `text` stays plain: quotes are checked against it.
    markdown: str = ""

    @property
    def site_names(self) -> list[str]:
        """Names the site gives itself, strongest first."""
        names: list[str] = []
        for item in self.json_ld:
            if _is_org(item) and isinstance(item.get("name"), str):
                names.append(item["name"])
        for key in ("og:site_name", "application-name", "og:title"):
            if self.meta.get(key):
                names.append(self.meta[key])
        if self.title:
            names.append(self.title)
        # Some sites escape twice ("Forty-Seven &amp;amp; Fifth" in JSON-LD): decode what's left.
        return [html.unescape(n).strip() for n in names if n.strip()]

    @property
    def same_as(self) -> list[str]:
        urls: list[str] = []
        for item in self.json_ld:
            value: Any = item.get("sameAs")
            values: list[Any] = cast(list[Any], value) if isinstance(value, list) else [value]
            urls.extend(v for v in values if isinstance(v, str))
        return urls


def _is_org(item: dict[str, Any]) -> bool:
    kind: Any = item.get("@type")
    kinds: list[Any] = cast(list[Any], kind) if isinstance(kind, list) else [kind]
    return any(isinstance(k, str) and k in _ORG_TYPES for k in kinds)


def _dicts(value: Any) -> list[dict[str, Any]]:
    """JSON-LD values may be an object or a list of objects; keep only the objects."""
    values: list[Any] = cast(list[Any], value) if isinstance(value, list) else [value]
    return [cast(dict[str, Any], v) for v in values if isinstance(v, dict)]


_ORG_TYPES = frozenset(
    {
        "Organization",
        "LocalBusiness",
        "Store",
        "JewelryStore",
        "Corporation",
        "OnlineStore",
        "WebSite",
    }
)


class _Parser(HTMLParser):
    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.facts = PageFacts()
        self._skip_depth = 0
        self._in_title = False
        self._title_parts: list[str] = []
        self._text: list[str] = []
        self._text_len = 0
        self._md: list[str] = []
        self._ld: list[str] | None = None
        self._link: tuple[str, list[str], str] | None = None
        # Open elements as (tag, region-or-None), to know whether a link is in a footer etc.
        self._stack: list[tuple[str, Region | None]] = []

    def _region(self) -> Region:
        for _tag, region in reversed(self._stack):
            if region is not None:
                return region
        return "body"

    def _context(self) -> str:
        tail = "".join(self._text[-8:])[-CONTEXT_CHARS:]
        return " ".join(tail.split())

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "script" and a.get("type", "").lower() == "application/ld+json":
            self._ld = []
            return
        if tag == "iframe" and a.get("src"):  # embedded feeds and videos
            src = urljoin(self.base_url, a["src"].strip())
            self.facts.links.append(Link(src, "", self._region(), embed=True))
        if tag in _SKIP:
            self._skip_depth += 1
            return
        if tag not in _VOID:
            hint = f"{a.get('class', '')} {a.get('id', '')} {a.get('role', '')}"
            region = _REGION_TAGS.get(tag)
            if region is None and _REGION_HINT.search(hint):
                region = (
                    "social"
                    if "social" in hint.lower() or "follow" in hint.lower()
                    else ("footer" if "footer" in hint.lower() else "header")
                )
            if region is None and a.get("role", "").lower() == "contentinfo":
                region = "footer"
            self._stack.append((tag, region))
        if tag == "title":
            self._in_title = True
        elif tag == "meta":
            key = (a.get("property") or a.get("name") or "").lower()
            if key and a.get("content"):
                self.facts.meta.setdefault(key, a["content"].strip())
        elif tag == "a" and a.get("href"):
            self._link = (urljoin(self.base_url, a["href"].strip()), [], self._context())
        elif tag == "link" and a.get("rel", "").lower() == "me" and a.get("href"):
            self.facts.links.append(Link(urljoin(self.base_url, a["href"].strip()), "", "header"))
        if tag in _BLOCK:
            self._emit("\n")
        if tag in _HEADINGS:
            self._md.append("\n\n" + "#" * int(tag[1]) + " ")
        elif tag == "li":
            self._md.append("\n- ")

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._ld is not None:
            self._parse_ld("".join(self._ld))
            self._ld = None
            return
        if tag in _SKIP:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        elif tag == "title":
            self._in_title = False
        elif tag == "a" and self._link is not None:
            url, parts, context = self._link
            text = " ".join("".join(parts).split())
            self.facts.links.append(Link(url, text, self._region(), context=context))
            self._link = None
        # Pop back to the matching open tag; tolerates unclosed children.
        for index in range(len(self._stack) - 1, -1, -1):
            if self._stack[index][0] == tag:
                del self._stack[index:]
                break
        if tag in _BLOCK:
            self._emit("\n")

    def handle_data(self, data: str) -> None:
        if self._ld is not None:
            self._ld.append(data)
            return
        if self._skip_depth:
            return
        if self._in_title:
            self._title_parts.append(data)
            return
        if self._link is not None:
            self._link[1].append(data)
        self._emit(data)

    def _emit(self, text: str) -> None:
        if self._text_len < MAX_TEXT_CHARS:
            self._text.append(text)
            self._md.append(text)
            self._text_len += len(text)

    def _parse_ld(self, raw: str) -> None:
        try:
            data: Any = json.loads(raw)
        except ValueError:
            return
        for item in _dicts(data):
            graph = _dicts(item.get("@graph"))
            self.facts.json_ld.extend(graph or [item])

    def result(self) -> PageFacts:
        title = " ".join("".join(self._title_parts).split())
        self.facts.title = title or None
        text = "".join(self._text)
        lines = (" ".join(line.split()) for line in text.splitlines())
        self.facts.text = "\n".join(line for line in lines if line)[:MAX_TEXT_CHARS]
        md_lines = (" ".join(line.split()) for line in "".join(self._md).splitlines())
        kept = [line for line in md_lines if line and line.strip("#- ")]
        self.facts.markdown = "\n".join(kept)[: MAX_TEXT_CHARS * 2]
        return self.facts


def extract(html: str, base_url: str) -> PageFacts:
    parser = _Parser(base_url)
    try:
        parser.feed(html)
        parser.close()
    except AssertionError:  # html.parser can assert on pathological markup
        pass
    return parser.result()


_WS = re.compile(r"\s+")


def compact(text: str) -> str:
    return _WS.sub(" ", text).strip()
