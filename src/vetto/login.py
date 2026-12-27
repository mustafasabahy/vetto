"""Log in to a server at an address the way an MCP client does, with OAuth, on the login page that the server names.

The person logs in there, in their own browser, and vetto never sees a password. What comes back is a token. It stays in memory
for this run, goes to that server only, and is hidden in everything vetto prints. The steps are those of the official SDK.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from mcp.client.auth import OAuthClientProvider, OAuthFlowError, OAuthRegistrationError
from mcp.client.auth.utils import (
    build_oauth_authorization_server_metadata_discovery_urls,
    build_protected_resource_metadata_discovery_urls,
    extract_resource_metadata_from_www_auth,
)
from mcp.shared._httpx_utils import create_mcp_http_client
from mcp.shared.auth import (
    AuthorizationCodeResult,
    OAuthClientInformationFull,
    OAuthClientMetadata,
    OAuthToken,
)
from pydantic import AnyUrl

from vetto import __version__
from vetto.config import MCPTargetConfig
from vetto.targets.http import is_local
from vetto.targets.startup import describe

WAIT = 300.0  # seconds a person has for the login page
BACK = "/callback"
PING = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
ASKS = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-11-25"}


class LoginFailed(Exception):
    pass


class _Memory:
    """What the SDK wants to keep. Nothing of it is written to a file."""

    tokens: OAuthToken | None = None
    client: OAuthClientInformationFull | None = None

    async def get_tokens(self) -> OAuthToken | None:
        return self.tokens

    async def set_tokens(self, tokens: OAuthToken) -> None:
        self.tokens = tokens

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        return self.client

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self.client = client_info


class _Way:
    """The way back from the browser: a small web server on this computer that takes one answer, the one to our own question."""

    def __init__(self) -> None:
        self.state = ""
        loop, way = asyncio.get_running_loop(), self
        self.came: asyncio.Future[dict[str, str]] = loop.create_future()

        class Handler(BaseHTTPRequestHandler):
            timeout = 30

            def do_GET(self) -> None:
                url = urlsplit(self.path)
                got = {k: v[0] for k, v in parse_qs(url.query).items()}
                ours = url.path == BACK and way.state != "" and got.get("state") == way.state
                said = ("vetto has what it needs. You can close this tab and go back to the terminal." if "code" in got else
                        "The login did not work. The terminal says why.") if ours else "nothing here"
                self.send_response(200 if ours else 404)
                for name, value in (("Content-Type", "text/plain; charset=utf-8"), ("Content-Length", str(len(said))), ("Cache-Control", "no-store"),
                                    ("Referrer-Policy", "no-referrer")):
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(said.encode())
                if ours:
                    loop.call_soon_threadsafe(lambda: None if way.came.done() else way.came.set_result(got))

            def log_message(self, *args: object) -> None:
                pass

        self.web = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.web.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.web.server_port}{BACK}"

    @contextlib.contextmanager
    def open(self) -> Iterator[None]:
        threading.Thread(target=self.web.serve_forever, daemon=True).start()
        try:
            yield
        finally:
            self.web.shutdown()
            self.web.server_close()


async def has_page(mcp: MCPTargetConfig) -> bool:
    """Does the server say where to log in? One with a fixed key of its own does not, and a question about it would only confuse."""
    assert mcp.url
    with contextlib.suppress(Exception):
        async with asyncio.timeout(15), create_mcp_http_client() as http:
            async with http.stream("POST", mcp.url, json=PING, headers=mcp.headers | ASKS) as said:
                named = extract_resource_metadata_from_www_auth(said)
            for url in (*build_protected_resource_metadata_discovery_urls(named, mcp.url), *build_oauth_authorization_server_metadata_discovery_urls(None, mcp.url)):
                got = await http.get(url)  # without the person's headers: the address may be another company's
                with contextlib.suppress(ValueError):
                    if got.status_code == 200 and {"authorization_servers", "authorization_endpoint"} & set(got.json()):
                        return True
    return False


async def log_in(mcp: MCPTargetConfig, show: Callable[[str], None], wait: float = WAIT) -> str:
    """A token for this server. ``show`` opens the login page for the person."""
    way, memory = _Way(), _Memory()

    async def there(url: str) -> None:
        page = urlsplit(url)
        if not page.hostname or not (page.scheme == "https" or (page.scheme == "http" and is_local(url))):
            raise LoginFailed(f"the server names a login page that vetto does not open: {url.partition('?')[0][:120]}")
        way.state = parse_qs(page.query).get("state", [""])[0]
        show(url)

    async def back() -> AuthorizationCodeResult:
        try:
            got = await asyncio.wait_for(way.came, wait)
        except TimeoutError:
            raise LoginFailed(f"nobody logged in within {wait:g} seconds") from None
        if "code" not in got:
            raise LoginFailed(f"the login page said: {got.get('error_description') or got.get('error') or 'no'}"[:300])
        return AuthorizationCodeResult(code=got["code"], state=got.get("state"), iss=got.get("iss"))

    assert mcp.url
    who = OAuthClientMetadata(client_name="vetto", software_version=__version__, redirect_uris=[AnyUrl(way.url)], token_endpoint_auth_method="none",
                              grant_types=["authorization_code"])
    login = OAuthClientProvider(mcp.url, who, memory, there, back)
    logging.getLogger("mcp.client.auth").setLevel(logging.CRITICAL)  # it prints a traceback for what is said in one line below
    try:
        with way.open():
            async with create_mcp_http_client(headers=mcp.headers | ASKS, auth=login) as http, \
                    http.stream("POST", mcp.url, json=PING):
                pass  # the answer does not matter, only that the server wanted a login first
    except LoginFailed:
        raise
    except OAuthRegistrationError as e:
        raise LoginFailed(f"the login does not know vetto, and does not let new programs sign up by themselves ({str(e)[:200]})") from e
    except OAuthFlowError as e:
        raise LoginFailed(str(e)[:300]) from e
    except Exception as e:  # noqa: BLE001 - whatever a login server can answer
        raise LoginFailed(describe(e)[:300]) from e
    if memory.tokens is None:
        raise LoginFailed("the server did not name a login page")
    return memory.tokens.access_token
