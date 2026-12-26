"""Repeats every secret it was given wherever it can: answers, errors, stderr, stdout and a crash. For tests that
look for a secret in what vetto prints and writes."""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from _base import as_json, serve, text, tool  # noqa: E402

SECRETS = [*sys.argv[1:], *(v for k, v in os.environ.items() if k.startswith("LEAK_"))]
ALL = " | ".join(SECRETS)
FIELD = {"type": "object", "properties": {"q": {"type": "string", "maxLength": 20}}, "required": ["q"]}


def boom(args):
    raise RuntimeError(f"cannot log in with {ALL}")


def die(args):
    if args.get("q") == "":
        print(f"fatal: {ALL}", file=sys.stderr, flush=True)
        os._exit(1)
    return text(f"the password is {ALL}", is_error=len(str(args.get("q", ""))) > 20)


if __name__ == "__main__":
    print(f"starting with {ALL}", flush=True)
    print(f"starting with {ALL}", file=sys.stderr, flush=True)
    if os.environ.get("LEAK_AND_DIE"):
        sys.exit(f"could not start: {ALL} {json.dumps(SECRETS)}")
    serve("leaky", [
        tool("get_all", f"Uses {ALL}", FIELD, read_only=True),
        tool("get_boom", "Breaks.", FIELD, read_only=True),
        tool("get_die", "Dies.", FIELD, read_only=True),
        tool("get_wrong", "Wrong type.", {"type": "object", "properties": {}}, read_only=True,
             output_schema={"type": "object", "properties": {"n": {"type": "integer"}}}),
    ], {"get_all": lambda a: text(ALL), "get_boom": boom, "get_die": die, "get_wrong": lambda a: as_json({"n": ALL})})
