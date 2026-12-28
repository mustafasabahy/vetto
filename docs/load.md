# Many calls at the same time

`vetto load` calls the tools of your server for some seconds, first one call at a time, then many. New in 0.4.0.

```bash
vetto load "python server.py"
vetto load ./my-server --at-once 25 --seconds 30
vetto load http://localhost:8000/mcp --tool search --max-ms 500
```

```text
Called: get_weather, clock
   1 at a time: 12 good answers in 0.3 s (35 per second) · half within 30 ms · 95 of 100 within 31 ms · slowest 31 ms
   5 at a time: 16 good answers in 1.0 s (16 per second) · half within 30 ms · 95 of 100 within 31 ms · slowest 31 ms
     80 times  get_weather: database is locked
```

## What goes wrong only in a crowd

Each tool is called twice alone first. Then vetto counts, while many calls run:

- answers that are an error, or do not come in time;
- answers that differ from the one the tool gives alone. This is how one user gets the data of another. A tool that gives two different answers alone, such as a clock, is not compared;
- a server that dies. vetto stops then, and does not start it again.

Any of these ends with exit code 1. Slow is only a number, unless you set a limit: `--max-ms 500` gives exit code 1 when 95 of 100 answers do not come within half a second.

## What it calls

- Only tools that only read. A tool that may change something is left out and named.
- With the values under `examples:` in vetto.yaml, else with values that vetto makes from the schema. A tool that answers those with an error already when alone, or with data that says so (`{"success": false}`), is left out and named: give it a real value.
- Only a server on this computer. vetto cannot know whose server is at another address, and many calls can hurt it or cost its owner money. If your tools call a paid or limited service, that service gets all these calls too.

## Reading the numbers

- Over HTTP each of the callers has a session of its own. A server that vetto starts by a command has one connection, and gets many calls on it.
- vetto runs on the same computer and needs time itself: about 1 ms for a call, and it makes about 2,500 calls per second at most on a laptop. With a server faster than that you measure vetto.
- It is a quick look, not a capacity test: at most 100 calls at a time, for at most 60 seconds, from one computer.
