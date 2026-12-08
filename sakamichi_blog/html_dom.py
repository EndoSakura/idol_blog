"""Lightweight, zero-dependency HTML DOM parser built on Python's html.parser."""
from __future__ import annotations

from html.parser import HTMLParser
from typing import Callable, Iterator

VOID_ELEMENTS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
})


class DOMNode:
    __slots__ = ("tag", "attrs", "children", "parent", "text_parts", "_classes")

    def __init__(self, tag: str, attrs: dict[str, str] | None = None, parent: DOMNode | None = None):
        self.tag: str = tag
        self.attrs: dict[str, str] = attrs or {}
        self.children: list[DOMNode] = []
        self.parent: DOMNode | None = parent
        self.text_parts: list[str] = []
        cls = self.attrs.get("class", "")
        self._classes: frozenset[str] = frozenset(cls.split()) if cls else frozenset()

    def attr(self, name: str, default: str = "") -> str:
        return self.attrs.get(name, default)

    def has_class(self, class_name: str) -> bool:
        return class_name in self._classes

    def iter_descendants(self) -> Iterator[DOMNode]:
        stack = list(reversed(self.children))
        while stack:
            node = stack.pop()
            yield node
            if node.children:
                stack.extend(reversed(node.children))

    def find_all(
        self,
        tag: str | None = None,
        class_: str | None = None,
        predicate: Callable[[DOMNode], bool] | None = None,
    ) -> list[DOMNode]:
        results: list[DOMNode] = []
        tag_l = tag.lower() if tag else None
        for node in self.iter_descendants():
            if node.tag == "#text":
                continue
            if tag_l is not None and node.tag != tag_l:
                continue
            if class_ is not None and class_ not in node._classes:
                continue
            if predicate is not None and not predicate(node):
                continue
            results.append(node)
        return results

    def find(
        self,
        tag: str | None = None,
        class_: str | None = None,
        predicate: Callable[[DOMNode], bool] | None = None,
    ) -> DOMNode | None:
        tag_l = tag.lower() if tag else None
        for node in self.iter_descendants():
            if node.tag == "#text":
                continue
            if tag_l is not None and node.tag != tag_l:
                continue
            if class_ is not None and class_ not in node._classes:
                continue
            if predicate is not None and not predicate(node):
                continue
            return node
        return None

    def get_text(self, separator: str = "", strip: bool = True, preserve_br: bool = False) -> str:
        parts: list[str] = []

        def _walk(node: DOMNode) -> None:
            if node.tag == "#text":
                parts.append(node.text_parts[0])
                return
            if node.tag in ("script", "style", "noscript"):
                return
            if preserve_br and node.tag == "br":
                parts.append("\n")
                return
            for child in node.children:
                _walk(child)
            if preserve_br and node.tag in ("p", "div", "li"):
                parts.append("\n")

        _walk(self)
        text = separator.join(parts)
        return text.strip() if strip else text


class _DOMBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = DOMNode("#document")
        self.stack: list[DOMNode] = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        attr_dict = {k.lower(): (v if v is not None else "") for k, v in attrs}
        parent = self.stack[-1]
        # Auto-close unclosed <option>, <p>, or <li> when a sibling of the same tag opens directly inside
        if tag_l in ("option", "p", "li") and parent.tag == tag_l:
            self.stack.pop()
            parent = self.stack[-1]
        node = DOMNode(tag_l, attr_dict, parent=parent)
        parent.children.append(node)
        if tag_l not in VOID_ELEMENTS:
            self.stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        attr_dict = {k.lower(): (v if v is not None else "") for k, v in attrs}
        parent = self.stack[-1]
        node = DOMNode(tag_l, attr_dict, parent=parent)
        parent.children.append(node)

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if tag_l in VOID_ELEMENTS:
            return
        # Pop up to matching tag (bounded so malformed HTML doesn't unwind the whole tree)
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag_l:
                del self.stack[i:]
                break

    def handle_data(self, data: str) -> None:
        if not data:
            return
        parent = self.stack[-1]
        text_node = DOMNode("#text", parent=parent)
        text_node.text_parts.append(data)
        parent.children.append(text_node)


def parse_html(html: str) -> DOMNode:
    builder = _DOMBuilder()
    builder.feed(html)
    builder.close()
    return builder.root
