#!/usr/bin/env bash
# Servers that offer nothing, built with the real SDKs, one per protocol version vetto speaks: zero findings.
# usage: empty.sh INSTALL_DIR OUT_DIR     (needs uv, npm and node)
# An SDK of that generation decides the version, so the scan proves both handshakes against code vetto did not write.
set -euo pipefail
dir=$1 out=$2
here=$(cd "$(dirname "$0")/../../fixtures/empty_servers" && pwd)
mkdir -p "$dir" "$out"

check() { # name, protocol version, variant, command
  local name=$1 version=$2 variant=$3 cmd=$4 code=0
  uv run vetto scan "$cmd $variant" --timeout 10 --fail-on low --formats json,markdown -o "$out/$name" >"$out/$name.log" 2>&1 || code=$?
  uv run python - "$out/$name/run.json" "$name" "$version" "$variant" "$code" <<'PY' || { cat "$out/$name.log"; exit 1; }
import json, sys
path, name, version, variant, code = sys.argv[1:]
run = json.load(open(path))
spoke = run["surface"]["protocol_version"]
found = [f"{r['case']['title']}: {r['actual']}" for r in run["results"] if r["verdict"] in ("fail", "flaky", "error")]
lists = [c["name"] for c in run["coverage"] if c["kind"] == "list" and c["status"] == "TESTED"]
want = ["tools/list"] + (["resources/list", "resources/templates/list", "prompts/list"] if variant == "declared" else [])
problems = found + ([] if spoke == version else [f"negotiated {spoke}, expected {version}"])
problems += [] if lists == want else [f"tested lists {lists}, expected {want}"]
problems += [] if code == "0" else [f"exit code {code}"]
print(f"{name}: MCP {spoke}, {len(lists)} list(s) tested, {len(found)} finding(s)")
sys.exit("\n".join(f"::error::{name}: {p}" for p in problems) or 0)
PY
}

python_sdk() { # SDK version, protocol version
  uv venv --quiet --allow-existing "$dir/py-$1"
  uv pip install --quiet --python "$dir/py-$1" "mcp==$1"
  for variant in bare declared; do
    check "empty-python-$1-$variant" "$2" "$variant" "$dir/py-$1/bin/python $here/python_sdk.py"
  done
}

typescript_sdk() { # package, SDK version, protocol version, server file
  mkdir -p "$dir/ts-$2"
  npm install --prefix "$dir/ts-$2" --no-audit --no-fund --silent "$1@$2"
  cp "$here/$4" "$dir/ts-$2/"
  for variant in bare declared; do
    check "empty-typescript-$2-$variant" "$3" "$variant" "node $dir/ts-$2/$4"
  done
}

python_sdk 1.22.0 2025-06-18
python_sdk 1.30.0 2025-11-25
python_sdk 2.4.1 2026-07-28
typescript_sdk @modelcontextprotocol/sdk 1.23.0 2025-06-18 typescript_v1.mjs
typescript_sdk @modelcontextprotocol/sdk 1.32.3 2025-11-25 typescript_v1.mjs
typescript_sdk @modelcontextprotocol/server 2.6.0 2026-07-28 typescript_v2.mjs
