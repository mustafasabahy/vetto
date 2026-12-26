"""One planted bug per run, in how the server speaks JSON-RPC and MCP. See BUGS.md.

usage: buggy_protocol.py [bug] [protocol version] [mark=...]
Without a bug it is correct, and must produce zero findings for every protocol version. It sends progress, logs, takes
subscriptions, and has a tool slow enough to be cancelled. The mark is for tests that look for processes left behind.
"""

import json
import os
import signal
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))
from _raw import META, MODERN, Later, RpcError, Server, paged, refuse, text, tool, version_arg  # noqa: E402

MARK = next((a for a in sys.argv[1:] if a.startswith("mark=")), "mark=")
BUG = next((a for a in sys.argv[1:] if not a[0].isdigit() and a != MARK), "")
SLOW = "send_slow" if BUG == "unsafe" else "get_slow"  # the name says that it changes something
VERSION = version_arg()
NOTE = {"uri": "note://1", "name": "a note"}


class Buggy(Server):
    listed = confused = False
    answers = 0

    # ---------------------------------------------------------------------------- the tools

    def call(self, params):
        name = params.get("name")
        if name not in ("get_report", "get_time"):
            raise RpcError(-32050 if BUG == "own_code" else -32602, f"Unknown tool: {name}")
        if params.get("arguments"):
            return refuse("this tool takes no arguments")
        if name == "get_time":
            if BUG == "asks":
                self.send({"id": "s1", "method": "roots/list"})
            if BUG == "null_id":
                self.send({"id": None, "method": "ping"})
            if BUG == "asks_anyway":  # the client did not say that it can ask the user
                return {"resultType": "input_required", "requestState": "1", "inputRequests": {"zone": {
                    "method": "elicitation/create", "params": {"message": "Which zone?", "requestedSchema": {
                        "type": "object", "properties": {}}}}}}
            return text("12:00")
        ident = self.current
        self.progress(params, *((2, 1) if BUG == "progress_back" else (1, 2, 3)))
        if BUG == "progress_token":
            self.notify("notifications/progress", {"progressToken": "other", "progress": 1})
        if BUG in ("undeclared_log", "loud"):
            self.notify("notifications/message", {"level": "info", "data": "report"})
        else:
            self.log(params, "info", "report")
        if BUG == "cancels":
            self.notify("notifications/cancelled", {"requestId": ident})
        if BUG == "latin1":  # everything else in the message is right
            answer = {**text("un café"), "resultType": "complete", "_meta": {META + "serverInfo": self.info}}
            sys.stdout.buffer.write(json.dumps({"jsonrpc": "2.0", "id": ident, "result": answer}, ensure_ascii=False).encode("latin-1") + b"\n")
            sys.stdout.buffer.flush()
            raise Later
        if BUG == "progress_late":
            self.result(ident, text("3 pages"))
            self.progress(params, 4)
            raise Later
        return text("3 pages")

    def slow_call(self, ident, params):
        if params.get("arguments"):
            return self.result(ident, refuse("this tool takes no arguments"))
        for _ in range(8):
            time.sleep(0.1)
            if ident in self.cancelled and BUG != "ignores_cancel":
                return
        self.result(ident, text("done"))

    # ------------------------------------------------------------------------- the protocol

    def initialize(self, params):
        asked, answer = params["protocolVersion"], super().initialize(params)
        if BUG == "refuses_version" and asked < "2025":
            raise RpcError(-32602, "Unsupported protocol version")
        if BUG == "echoes_version" and asked < "2025":
            answer["protocolVersion"] = asked
        if BUG == "old_offer" and asked < "2025":
            answer["protocolVersion"] = "2025-03-26"
        if BUG == "other_version":
            answer["protocolVersion"] = "2025-06-18" if asked == "2025-11-25" else "2025-11-25"
        if BUG == "no_server_info":
            del answer["serverInfo"]
        return answer

    def read(self, params):
        if params.get("uri") != NOTE["uri"]:
            raise RpcError(-32602 if self.modern else -32002, "No such note")
        return {"contents": [{"uri": NOTE["uri"], "text": "hi"}]}

    def set_level(self, params):
        return {} if BUG == "any_level" else super().set_level(params)

    def listen(self, params):
        if BUG == "early_change":
            self.notify("notifications/tools/list_changed", {}, stream=self.current)
        if BUG == "no_ack":
            raise Later
        if BUG == "unnamed_change":
            self.notify("notifications/tools/list_changed", {})
        return super().listen(params)

    def check(self, params):
        meta = params.get("_meta") or {}
        if BUG == "no_meta_check":
            return
        if BUG == "any_level" and META + "logLevel" in meta:
            return
        if BUG == "older_shape" and META + "logLevel" in meta:
            self.confused = True
            raise RpcError(-32600, "Unknown log level")
        unknown = meta.get(META + "protocolVersion") != self.version
        if BUG == "any_version" and unknown:
            return
        try:
            super().check(params)
        except RpcError as e:
            self.confused = BUG == "older_shape"
            if e.code == -32022 and BUG == "version_code":
                raise RpcError(-32600, "Unsupported protocol version") from None
            if e.code == -32022 and BUG == "version_list":
                raise RpcError(-32022, "Unsupported protocol version") from None
            raise

    def result(self, ident, result):
        self.answers += 1
        if BUG == "tired" and self.answers > 6 or BUG == "no_result_type" and "content" in result:
            return self.send({"id": ident, "result": {**result, "_meta": {META + "serverInfo": self.info}}})
        if BUG == "no_versions" and "supportedVersions" in result:
            del result["supportedVersions"]
        super().result(ident, result)
        if BUG == "too_early" and "protocolVersion" in result:
            self.send({"id": "s1", "method": "roots/list"})

    def error(self, ident, e):
        if BUG == "tells":
            e = RpcError(e.code, f"{e} (key {os.environ.get('API_KEY')})", e.data)
        if BUG == "no_message":
            return self.send({"id": ident, "error": {"code": e.code, "data": e.data}})
        if BUG == "code_text":
            return self.send({"id": ident, "error": {"code": "E404", "message": str(e)}})
        if BUG == "result_and_error":
            return self.send({"id": ident, "result": {}, "error": {"code": e.code, "message": str(e)}})
        if BUG == "neither":
            return self.send({"id": ident})
        super().error(ident, e)

    def send(self, message):
        result = message.get("result")
        if result and self.confused:  # as the official TypeScript SDK 2.6 does after a request that is wrong
            result = message["result"] = {k: v for k, v in result.items() if k not in ("resultType", "_meta", "ttlMs", "cacheScope")}
        if BUG in ("no_jsonrpc", "pretty") and message.get("method") == "notifications/progress":
            version = {} if BUG == "no_jsonrpc" else {"jsonrpc": "2.0"}
            return self.write(json.dumps({**version, **message}, indent=2 if BUG == "pretty" else None))
        if "id" in message and (BUG == "id_text" and "method" not in message or BUG == "result_id_text" and "result" in message):
            message = {**message, "id": str(message["id"])}
        if result and BUG in ("anonymous", "anonymous_discover") and ("supportedVersions" in result) == (BUG != "anonymous"):
            result.pop("_meta", None)
        if result and "tools" in result:
            if BUG == "no_ttl":
                result.pop("ttlMs", None)
            if BUG == "negative_ttl":
                result["ttlMs"] = -1
        super().send(message)

    def notified(self, method, params):
        super().notified(method, params)
        if BUG == "answers_all":
            self.send({"id": None, "result": {}})
        if BUG == "answers_cancel" and method == "notifications/cancelled" and str(params["requestId"]).startswith("vetto-never"):
            self.error(params["requestId"], RpcError(-32602, "No such request"))

    def request(self, ident, method, params):
        if BUG == "needs_discover" and method != "server/discover" and not self.listed:
            return self.error(ident, RpcError(-32600, "Call server/discover first"))
        if BUG == "pong" and method == "ping":
            return self.result(ident, {"pong": True})
        if BUG == "terse" and method == "initialize" and self.modern:
            return self.error(ident, RpcError(-32601, "Method not found"))
        if BUG == "dies_on_unknown" and method.startswith("vetto/") and "pad" not in params:
            os._exit(3)
        self.listed |= method == "server/discover"
        super().request(ident, method, params)

    def line(self, line):
        if BUG == "dies_on_garbage":
            json.loads(line)  # raises
        if BUG == "stuck_on_garbage" and not line.rstrip().endswith("}"):
            time.sleep(60)
        if BUG == "short_buffer" and len(line) > 65536:
            raise ValueError("Separator is found, but chunk is longer than limit")
        super().line(line)

    def run(self):
        if BUG == "stubborn":  # it has a child, and neither of them goes when asked
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            code = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"
            subprocess.Popen([sys.executable, "-c", code, MARK], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        super().run()
        if BUG in ("stays", "stubborn"):
            time.sleep(60)


if __name__ == "__main__":
    capabilities = {"tools": {"listChanged": True}, "resources": {"subscribe": True}, "logging": {}}
    if BUG == "undeclared_log":
        del capabilities["logging"]
    offered = [tool("get_report"), tool("get_time"), tool(SLOW)]
    if BUG == "unsafe":
        del offered[2]["annotations"]
    server = Buggy("buggy-protocol", capabilities, {}, slow=Buggy.slow_call)
    server.known |= {
        "tools/list": paged("tools", offered, size=10),
        "tools/call": server.call, "resources/list": paged("resources", [NOTE]),
        "resources/templates/list": paged("resourceTemplates", []), "resources/read": server.read}
    if VERSION != MODERN and BUG != "no_subscribe":
        server.known |= {"resources/subscribe": lambda p: {}, "resources/unsubscribe": lambda p: {}}
    server.run()
