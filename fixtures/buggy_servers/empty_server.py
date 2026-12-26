"""A correct server that offers nothing. Must produce zero findings for every protocol version. See BUGS.md.

usage: empty_server.py [bare|declared] [protocol version]
bare declares no capability and answers every list with "method not found"; declared answers with empty lists, and
still knows no tools/call, since there is no tool to call.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from _raw import paged, serve  # noqa: E402

if __name__ == "__main__":
    if "declared" in sys.argv[1:]:
        serve("empty-server", {"tools": {}, "resources": {}, "prompts": {}}, {
            "tools/list": paged("tools", []), "resources/list": paged("resources", []),
            "resources/templates/list": paged("resourceTemplates", []), "prompts/list": paged("prompts", [])})
    else:
        serve("empty-server", {}, {})
