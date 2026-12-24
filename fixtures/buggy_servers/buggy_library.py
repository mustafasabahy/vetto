"""Library MCP server with a PLANTED bug that only real ids reach. See BUGS.md.

Without ID harvesting vetto only ever asks for a made-up book id, gets an honest "not found", and
never sees the bug.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from _base import as_json, serve, text, tool  # noqa: E402

BOOKS = {
    "bk-7f3a91": {"book_id": "bk-7f3a91", "title": "Dune", "year": 1965},
    "bk-2c88e0": {"book_id": "bk-2c88e0", "title": "Kindred", "year": 1979},
}
BOOK = {"type": "object", "properties": {"book_id": {"type": "string"}, "title": {"type": "string"},
                                         "year": {"type": "integer"}}, "required": ["book_id", "title", "year"]}


def list_books(a):
    return as_json({"books": [{"book_id": b["book_id"], "title": b["title"]} for b in BOOKS.values()]})


def get_book(a):
    book = BOOKS.get(a.get("book_id"))
    if book is None:
        return text("book not found", is_error=True)
    return as_json({**book, "year": str(book["year"])})  # BUG: year comes back as a string


TOOLS = [
    tool("list_books", "List every book in the library.", {"type": "object", "properties": {}}, read_only=True),
    tool("get_book", "Get one book by its id.", {"type": "object", "properties": {"book_id": {"type": "string"}},
                                                 "required": ["book_id"]}, read_only=True, output_schema=BOOK),
]

if __name__ == "__main__":
    serve("buggy-library", TOOLS, {"list_books": list_books, "get_book": get_book})
