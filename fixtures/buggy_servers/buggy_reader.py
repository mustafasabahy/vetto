"""Document reader MCP server with PLANTED file-parsing bugs. See BUGS.md. Run only locally."""

import os
import re
import sys
import zipfile
from html.parser import HTMLParser

sys.path.insert(0, os.path.dirname(__file__))
from _base import serve, text, tool  # noqa: E402

TOOLS = [
    tool("extract_text", "Extract the text of a local document (txt, html, xml, svg, zip).",
         {"type": "object", "properties": {"path": {"type": "string", "description": "Absolute path to the file."}},
          "required": ["path"]}, read_only=True),
]


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.depth, self.parts = 0, []

    def handle_starttag(self, tag, attrs):
        self.depth += 1

    def handle_endtag(self, tag):
        self.depth -= 1

    def handle_data(self, data):
        if self.depth <= 500:  # BUG 3: text deeper than 500 levels is dropped, and nobody is told
            self.parts.append(data)


def extract(a):
    path = a.get("path", "")
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as e:
        return text(f"cannot open {os.path.basename(path)}: {e.strerror}", is_error=True)
    if not data:
        os._exit(1)  # BUG 1: an empty file kills the process
    if path.endswith(".zip"):
        out = os.path.join(os.path.dirname(path), "unzip")
        names = []
        with zipfile.ZipFile(path) as z:
            for m in z.infolist()[:5]:
                if m.file_size > 1_000_000:
                    return text(f"{m.filename} is too large to extract", is_error=True)
                target = os.path.join(out, m.filename)  # BUG 4: no normalization, '../' escapes (zip slip)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with open(target, "wb") as f:
                    f.write(z.read(m))
                names.append(m.filename)
        return text("extracted: " + ", ".join(names))
    body = data.decode("utf-8", errors="replace")
    if path.endswith((".xml", ".svg")):
        for name, file in re.findall(r'<!ENTITY (\w+) SYSTEM "file://([^"]+)">', body):
            with open(file) as f:
                body = body.replace(f"&{name};", f.read())  # BUG 2: external entities are resolved (XXE)
        return text(re.sub(r"<[^>]+>", " ", re.sub(r"<!DOCTYPE.*?]>", "", body, flags=re.S)).strip())
    if path.endswith(".html"):
        p = _Text()
        p.feed(body)
        return text(" ".join(s.strip() for s in p.parts if s.strip()))
    if path.endswith((".pdf", ".docx")):
        return text(f"cannot parse {os.path.basename(path)}: not a valid document", is_error=True)
    return text(body[:5000])


if __name__ == "__main__":
    serve("buggy-reader", TOOLS, {"extract_text": extract})
