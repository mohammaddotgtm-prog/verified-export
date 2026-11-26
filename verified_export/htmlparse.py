"""Tiny stdlib HTML tree + innerText-style text: block elements start new lines, inline text is joined, whitespace collapsed,
scripts/styles/SVG skipped. Providers that serve HTML can use it to read cells the way a browser renders them."""
import re
from collections import Counter
from html.parser import HTMLParser

_WS = re.compile(r"\s+")

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
SKIP = {"script", "style", "svg"}
BLOCK = {"div", "p", "li", "ul", "ol", "tr", "table", "section", "header", "footer", "h1", "h2", "h3", "h4", "h5", "h6", "br", "hr", "button"}


class Node:
    __slots__ = ("tag", "attrs", "kids")

    def __init__(self, tag, attrs):
        self.tag, self.attrs, self.kids = tag, attrs, []


class _Builder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("#root", {})
        self.stack = [self.root]
        self.open = Counter()                 # open elements by tag: an end tag that closes nothing is ignored in O(1)

    def handle_starttag(self, tag, attrs):
        n = Node(tag, {k: (v or "") for k, v in attrs})
        self.stack[-1].kids.append(n)
        if tag not in VOID:
            self.stack.append(n)
            self.open[tag] += 1

    def handle_startendtag(self, tag, attrs):
        self.stack[-1].kids.append(Node(tag, {k: (v or "") for k, v in attrs}))

    def handle_endtag(self, tag):
        if not self.open[tag]:
            return
        while True:                           # close everything down to the nearest open element of this tag
            n = self.stack.pop()
            self.open[n.tag] -= 1
            if n.tag == tag:
                return

    def handle_data(self, data):
        self.stack[-1].kids.append(data)


def parse(html: str) -> Node:
    b = _Builder()
    b.feed(html)
    b.close()
    return b.root


def cls(n: Node) -> list:
    return n.attrs.get("class", "").split()


def walk(n: Node):
    """Every element under n (n included), in document order. Iterative: deep pages don't hit the recursion limit and it is faster."""
    stack = [n]
    while stack:
        x = stack.pop()
        yield x
        stack.extend(k for k in reversed(x.kids) if isinstance(k, Node))


def first_of(n: Node, preds: dict) -> dict:
    """{name: first element in document order matching preds[name]} in ONE walk (same result as first() per predicate)."""
    found, todo = {}, dict(preds)
    for x in walk(n):
        for k, pred in list(todo.items()):
            if pred(x):
                found[k] = x
                del todo[k]
        if not todo:
            break
    return {k: found.get(k) for k in preds}


def first(n: Node, pred):
    return next((x for x in walk(n) if pred(x)), None)


def text(n: Node) -> str:
    """Visible text: block elements start new lines, inline text is joined, whitespace collapsed. Iterative, so markup
    nested thousands of levels deep cannot exhaust the recursion limit."""
    lines = [[]]
    stack = [n]
    while stack:
        x = stack.pop()
        if x is None:                       # the end of a block element
            lines.append([])
        elif isinstance(x, str):
            lines[-1].append(x)
        elif x.tag not in SKIP:
            if x.tag in BLOCK:
                lines.append([])
                stack.append(None)
            stack.extend(reversed(x.kids))
    out = (_WS.sub(" ", "".join(l)).strip() for l in lines)
    return "\n".join(l for l in out if l)


def html_text(html: str) -> str:
    return text(parse(html))
