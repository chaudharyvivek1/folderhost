# Load and failure probe

`scripts/loadtest.py` measures four things and prints what happened. It is a
measurement, not a test: nothing is asserted, because a number from one machine
is not a promise about another.

```bash
python scripts/loadtest.py --seconds 10 --workers 50
```

## Results — 1.18.0, one run, this machine

Environment: Debian 12, x86_64, Python 3.12, **1 vCPU, 1.6 GB RAM**, container
with no swap. A laptop with four cores will do better; a $5 VPS will do worse.

| Scenario | Result |
|---|---|
| Mixed read/write, 50 concurrent workers, 10s | **5,159 requests, 0 failed**, 515.9 req/s |
| Latency | p50 **93 ms**, p95 **134 ms**, max **163 ms** |
| Execution pressure, 25 concurrent `/exec` against a cap of 2 | 2 ran, **23 got `429`** in 0.5 s |
| Restart with 5 jobs, 1 claimed | queue reopened with `{queued: 4, claimed: 1}` and the lease still held |
| Write against a server with `FOLDERHOST_MIN_FREE_MB` above the free space | **`507`**, no file created |

## What each scenario is for

**Mixed read/write.** Two thirds reads, one third writes, 50 workers, for ten
seconds. It shows the API's ceiling on one core and the shape of the latency
distribution — a p95 within 1.5× of the p50 means no queue building up.

**Execution pressure.** The point is not throughput, it is **backpressure**: 23
of 25 callers got a `429` rather than being queued into a timeout. A refusal in
half a second is better than a request that fails after thirty.

**Restart with jobs in flight.** The queue is reopened from
`.folderhost/jobs.json` after the server is gone. A claimed job is still claimed,
by the same identity, with the lease intact — the failure mode this replaces was
a job that vanished with the process.

**Disk floor.** A write against a server configured to refuse. The `507` names
the free space and the floor, and **no file is created** — the check happens
before the open, not after.

## What this does not measure

- **Concurrency across devices.** The hub is not in this loop; a hub scenario
  would measure network latency more than anything else.
- **Memory over time.** The probe runs for ten seconds; a leak would need hours.
- **The widget or the Studio.** Both are static pages; the browser does the work.
- **A cold start.** The server is warm before the first request.

## Reproducing

The probe starts its own server on a temporary root unless you pass `--url`.
Every number above came from:

```bash
python scripts/loadtest.py --seconds 10 --workers 50
```

Run it on the machine you intend to deploy to, and believe that run rather than
this table.
