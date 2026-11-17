# Spike: does N8N_CONCURRENCY_PRODUCTION_LIMIT=1 serialize staticData read-modify-write? (R10)

Run 2026-11-17 by the orchestrator (Claude Opus 5.5), n8n 1.123.87 in Docker, `--network none`.
`wf/spike.json`: Schedule Trigger every 5 s -> Code node reads `counter`, sleeps 12 s, writes `counter+1`.
`arm.sh <name> <limit>` imports, activates, runs `n8n start` for 80 s, then reads the SQLite DB.

| Arm | Executions | Final counter | Lost updates |
|---|---|---|---|
| limit -1 (default) | 15 success | 5 | 10 |
| limit 1 | 6 success, 9 queued (`new`) | 6 | 0 (seen 0..5) |

Conclusion: with limit 1, a queued production execution loads staticData after it leaves the queue,
so read-modify-write is serialized. Without it, overlapping runs overwrite each other.
Caveat (liveness): runs longer than the tick interval build a queue backlog; each queued run still
reads fresh state. Regular (non-queue) mode only; queue mode was not tested (UNPROVEN).
