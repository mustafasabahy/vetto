#!/bin/bash
# What somebody does who has never seen vetto, in a container with nothing in it: install uv, then type the quick start of the
# README word for word. The only difference to a real stranger: `vetto` is the wheel in /dist, not the one on PyPI.
set -euo pipefail
say() { printf '\n=== %s\n' "$*"; }
fail() { echo "::error::$*"; exit 1; }

command -v python3 vetto uv && fail "this computer is not clean"
if ! command -v curl > /dev/null; then
  { apt-get update && apt-get install -y curl ca-certificates; } > /tmp/apt.log 2>&1 || { cat /tmp/apt.log; fail "no curl"; }
fi
curl -LsSf https://astral.sh/uv/install.sh | sh
export PATH="$HOME/.local/bin:$PATH" TERM=xterm

wheel=$(ls /dist/vetto-*.whl)
echo "vetto @ file://$wheel" > /tmp/this-wheel.txt
export UV_CONSTRAINT=/tmp/this-wheel.txt
version=$(basename "$wheel" | cut -d- -f2)
[ "$(uvx vetto --version)" = "vetto $version" ] || fail "uvx does not run the wheel of this build ($version)"

mkdir -p /tmp/project && cd /tmp/project
echo '{"mcpServers": {"time": {"command": "uvx", "args": ["mcp-server-time"]}}}' > .mcp.json

# the three lines of the README, typed at a terminal, with a "y" for the question
sed -n '/^## Quick start$/,/^##* [^Q]/p' /README.md | sed -n '/^```bash$/,/^```$/p' | grep '^uvx vetto' > /tmp/lines
[ "$(wc -l < /tmp/lines)" -eq 3 ] || fail "the quick start of the README has changed: $(cat /tmp/lines)"
n=0
while IFS= read -r line <&3; do
  n=$((n + 1))
  say "$line"
  start=$SECONDS
  printf 'y\n' | script -qec "$line" "/tmp/out.$n" || fail "exit code $? from: $line"
  say "$((SECONDS - start)) s"
  perl -pe 's/\e\[[0-9;?]*[A-Za-z]//g; s/\r//g' "/tmp/out.$n" > "/tmp/plain.$n"  # without colors
done 3< /tmp/lines

has() { grep -qF -- "$2" "/tmp/plain.$1" || fail "line $1 of the quick start did not print: $2"; }
has 1 "vetto found 3 problems in this server."
has 1 "check_room kills the server when nights is 0"
for n in 2 3; do
  has $n "Go on? [y/N]"
  has $n "What was checked"
  grep -q "^  tools  *[1-9]" "/tmp/plain.$n" || fail "line $n of the quick start tested no tool"
done
[ -s vetto-report/summary.md ] || fail "no vetto-report/summary.md"

say "uv tool install vetto"
uv tool install vetto
[ "$(vetto --version)" = "vetto $version" ] || fail "uv tool install took another vetto"
vetto show | tail -5
vetto doctor
say "a stranger can use vetto $version"
