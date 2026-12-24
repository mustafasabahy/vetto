# How often vetto is right

**Status: no measured precision yet.** This page will hold the numbers, with intervals, once findings
have been labeled by people other than vetto's author.

## What is measured

For every finding: *is it a real problem?* For a random sample of passing cases: *did vetto miss one?*
Both come from human labels, and both are reported per technique and per evidence level, with a 95%
interval and the number of labels behind it.

```bash
vetto scan -c vetto.yaml --formats json
vetto export-labels vetto-report/run.json --out labels --passes 20
errorbar label labels/queue.jsonl --out labels/humans.jsonl
errorbar validate labels/predictions.jsonl --labels labels/humans.jsonl
```

[errorbar](https://github.com/mustafasabahy/errorbar) reports sensitivity, specificity and the precision
of failures, each with a Wilson interval, and says INSUFFICIENT EVIDENCE below 30 labels.

## Where things stand

- The bug zoo (`fixtures/`, see [BUGS.md](../BUGS.md)) checks that every planted bug is found and that
  servers built to tempt the oracles (`sneaky_correct`, `clean_server`) get no findings. It is written by
  the same author as the oracles, so it proves the oracles do what they were built for, not how often
  they are right on real servers.
- A pilot ran on 6 official reference servers, in a sandbox with no network and no access to the home
  folder. It is a smoke test: the servers were chosen in advance, the results are not used to tune
  oracles, and they will not count as held-out data. Its findings are waiting for labels.
- Before launch: 50 or more servers that vetto was never tuned on, 100 or more labeled findings, and the
  precision of proven findings published with its interval.

## Rules

- Only proven findings fail CI by default. A likely check can fail CI only after the lower bound of its
  measured precision is at least 0.90.
- A finding is labeled by someone other than vetto's author, or confirmed by the server's maintainer.
- Every number here says how many labels it rests on.
