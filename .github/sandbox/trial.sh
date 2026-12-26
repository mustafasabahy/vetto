#!/usr/bin/env bash
# Trial for phase 3b: vetto and a server together in one container. Install with network, scan without.
# usage: trial.sh NAME IMAGE PROJECT_DIR INSTALL_COMMAND SERVER_COMMAND [vetto flags]
set -uo pipefail
name=$1 image=$2 project=$(cd "$3" && pwd) install=$4 server=$5; shift 5
box="vetto-box-trial-$name" here=$(cd "$(dirname "$0")/../.." && pwd) t0=$(date +%s)
say() { echo "[$(( $(date +%s) - t0 ))s] $*"; }
trap 'docker rm -f "$box" >/dev/null 2>&1; say "left behind: $(docker ps -aq --filter name=vetto-box | wc -l)"' EXIT

docker image inspect "$image" >/dev/null 2>&1 || { say "pulling $image"; docker pull -q "$image"; }
docker create --name "$box" --hostname "$box" --user 65534:65534 --cap-drop ALL --security-opt no-new-privileges --init \
  --memory 2g --memory-swap 2g --pids-limit 512 --network bridge --env HOME=/box/home --env USER=nobody --env LOGNAME=nobody \
  --env "PATH=$project/.venv/bin:/box/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin" \
  "$image" sleep 1200 || exit 1

stage=$(mktemp -d)
mkdir -p "$stage/box/home" "$stage/box/bin" "$stage/box/src" "$stage/box/out" "$stage$project"
cp -r "$here/src/vetto" "$stage/box/src/"
tar -C "$project" --exclude=.git --exclude=node_modules --exclude=.venv --exclude='.env*' -cf - . | tar -C "$stage$project" -xf -
tar -C "$stage" --owner=65534 --group=65534 -cf - . | docker cp - "$box:/" || exit 1
docker start "$box" >/dev/null; say "started"
docker exec "$box" sh -c 'id; ls -ld /box /box/home "$1"; ls -la "$1"; touch "$1/x" && rm "$1/x" && echo project writable; touch /etc/x 2>&1; cat /proc/self/status | grep -i -E "capeff|nonewprivs"; ls /.dockerenv' sh "$project"

say "install, with network"
docker exec "$box" sh -ec 'command -v uv >/dev/null || curl -LsSf https://astral.sh/uv/0.14.0/install.sh | UV_INSTALL_DIR=/box/bin UV_NO_MODIFY_PATH=1 sh
  uv venv -q --python 3.12 /box/vetto
  uv pip install -q --python /box/vetto mcp==2.3.0 httpx "jsonschema[format-nongpl]" pydantic pyyaml rich typer' || { say "install of vetto FAILED"; exit 1; }
say "vetto is in"
docker exec -w "$project" "$box" sh -ec "$install" || { say "install of the server FAILED"; exit 1; }
docker exec "$box" sh -c 'mkdir -p ~/.config/uv; echo offline=true >> ~/.npmrc; echo "offline = true" > ~/.config/uv/uv.toml'
say "server is in"

docker network disconnect bridge "$box" || { say "disconnect FAILED"; exit 1; }
docker exec "$box" sh -c 'echo "routes:"; cat /proc/net/route; ls /sys/class/net; cat /etc/resolv.conf | grep -v "^#"
  counters() { grep "^Ip:" /proc/net/snmp | tail -1 | cut -d" " -f13; grep Ip6OutNoRoutes /proc/net/snmp6; }
  counters; python3 -c "
import socket,time
t=time.time()
for f in (lambda: socket.create_connection((\"1.1.1.1\",443),3), lambda: socket.getaddrinfo(\"example.com\",443)):
    try: f(); print(\"NETWORK IS OPEN\")
    except OSError as e: print(type(e).__name__, e, round(time.time()-t,2))
"; counters; cat /sys/fs/cgroup/memory.events /sys/fs/cgroup/pids.events'
say "scan, without network"
docker exec -w "$project" --env PYTHONPATH=/box/src "$box" /box/vetto/bin/python -m vetto scan "$server" --full --timeout 10 \
  --allow-side-effects --allow-destructive --formats terminal,json -o /box/out "$@"
code=$?; say "scan ended with $code"
docker exec "$box" cat /box/out/run.json > "$RUNNER_TEMP/$name.json" || { say "no report"; exit 1; }
python3 - "$RUNNER_TEMP/$name.json" <<'PY'
import collections, json, sys
r = json.load(open(sys.argv[1]))
print(r["verdict"], dict(collections.Counter(x["verdict"] for x in r["results"])))
for c in r["coverage"]:
    if c["kind"] in ("tool", "list") or "environment" in c["name"]: print("  ", c["kind"], c["name"], c["status"], c["reason"][:120])
for x in r["results"]:
    if x["verdict"] in ("fail", "flaky"): print("  ", x["evidence"], x["case"]["title"], "|", x["actual"][:300])
sys.exit(not (r["finished_at"] and r["verdict"] != "NO DATA"))
PY
ran=$?; say "in the project folder of the box now:"; docker exec "$box" ls -la "$project"
exit $ran
