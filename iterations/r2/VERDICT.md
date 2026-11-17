# VERDICT — VMHunter 1.0 Oracle A1 claimer, r2

**Overall: FAIL.** Six hidden probes fail. Confirmed duplicate provisioning, cost-guard bypass, and secret leakage are hard release blockers.

## Run record

| Run | Command / result | Duration |
|---|---|---:|
| Product suite | `env PYTHONDONTWRITEBYTECODE=1 TMPDIR=/home/lystiger/.local/share/lys-holdouts/vm-hunter/tmp .venv/bin/python -m pytest -q -p no:cacheprovider` → `396 passed in 18.42s` | 18.580s |
| Static workflow check | `env PYTHONDONTWRITEBYTECODE=1 python3 scripts/check_workflows.py` → 4 workflow files PASS | 0.043s |
| Local n8n import | n8n 1.123.87 `import:workflow --separate` from workspace copies → `Successfully imported 4 workflows` | 2.872s |
| `./scripts/check` | **Not run.** It writes `.n8n-local` inside the protected product repo. Its pytest, static-check, and import parts ran separately using workspace temp paths. | — |
| Hidden suite | `python3 tests/hidden_suite.py` → `HIDDEN_SUITE: 37/43 acceptance probes verified; 6 failed` | 2.426s |
| AC14 real n8n | `bash tests/run_n8n_ac14.sh ac14` → `posts=1 distinct_tokens=1 instances=1 max_http_inflight=1`; `executions=8 modes=['trigger']`; `max_execution_duration=12.095s`; `AC14_RESULT=PASS` | 56.199s |
| Real n8n secret probe | `bash tests/run_n8n_ac14.sh secret` → `phase=STOPPED_CONFIG`; sentinels found in `staticData,node_outputs,discord_bodies`, absent from logs | 38.887s |
| Real n8n internal task runner | `bash tests/run_n8n_ac14.sh runner` → `TASK_RUNNER_RESULT=PASS`, one POST, zero instances (mock capacity response) | 38.339s |

AC14 used the actual workflow Code-node source. The workspace copy changed only the schedule to 5 seconds and Wait to 12 seconds to force overlap. Mock OCI and n8n used an internal Docker network. Cleanup check found no `vmhunter-` containers or networks.

The simulator snapshots staticData per execution and replaces it at completion. Its mock deduplicates same-token POSTs and answers 409 for a changed body `claimer_sim.cjs:5-11`. Real AC14 validates production queue behavior on n8n 1.123.87, but no n8n DB write-failure injection ran.

Product integrity: HEAD stayed `13e82781034c140c7c1f069b173e9843a84d1de8`; workflow SHA-256 stayed `f36adb9ec73913bf37214f39cb0775607b3fdd1be70293192ca75d342ea66332`. Git status remained branch `fix/vmhunter-1-0-reliability-r2` plus pre-existing `?? iterations/r2/runs/dev.end`. No product files were written.

## Acceptance criteria

| Criterion | Verdict | Evidence |
|---|---|---|
| AC1 | VERIFIED | H01: two snapshot executions, two POSTs, one token, one instance; AC14: one POST/token on real n8n. |
| AC2 | VERIFIED | H24: stale empty GETs → one POST, UNCERTAIN. |
| AC3 | VERIFIED | H15: delayed visibility → VERIFYING until RUNNING, one claim notice. |
| AC4 | VERIFIED | H08/H08b: foreign or untagged instances count for cost, never become the claim. |
| AC5 | VERIFIED | H02 and H06 reuse the same token after crash; neither mints a new token while the instance may exist. H06 separately fails the changed-body safety check (S4/R18). |
| AC6 | FAILED | H12/H13: 151 GB outside configured AD/compartment plus 50 GB requested; guard still POSTs. |
| AC7 | VERIFIED | H17–H19 and H27 cover numeric/date/cased/invalid/past/>24h Retry-After and restart boundary. |
| AC8 | VERIFIED | H15/H16: only exact tagged RUNNING shape/config reaches CLAIMED; mismatch → UNCERTAIN. |
| AC9 | FAILED | H23: TERMINATED tagged instance advances to HUNTING; later tick uses a new token and creates a second instance. |
| AC10 | VERIFIED | H25 illegal phase → UNCERTAIN/no POST; product suite and docs cover manual clear. |
| AC11 | VERIFIED | H22 checks one rollover summary and preserves cooldown/lifetime state; static check finds one trigger. |
| AC12 | FAILED | H21 and real n8n secret probe show provider error text in staticData, Code-node output, and Discord. |
| AC13 | VERIFIED | H26: unset or `2` limit → STOPPED_CONFIG/no request; `docs/vm-setup.md:175,182` documents 1. |
| AC14 | VERIFIED | Real n8n 1.123.87 overlap result above: one token, one POST, one instance, max HTTP concurrency 1. |
| AC15 | VERIFIED | Product suite 396 passed; static check and local import passed. Changed round-1 expectations are listed in EVIDENCE. `./scripts/check` itself was not run. |
| AC16 | VERIFIED | H07/H07b: manual, test, retry, undefined-`$mode`, and concurrent manual path make no OCI request. |
| AC17 | VERIFIED | H31: missing claim ID → STOPPED_CONFIG; changed in-flight ID → UNCERTAIN. |
| AC18 | VERIFIED | H05/H05b and product suite: body changes in AMBIGUOUS or VERIFYING → UNCERTAIN/no POST. H06 is the separate crash-before-Apply gap. |

## PRETEST invariants

| Invariant | Verdict | Evidence |
|---|---|---|
| S1 At most one instance per claim | FAILED | H23 creates two instances under one claim ID. |
| S2 Ambiguous POST never leads to a POST that could create a second instance | INCONCLUSIVE | H06 reuses one token with changed body after crash. OCI changed-body replay semantics remain unproven. |
| S3 Empty list alone never proves launch failed | VERIFIED | H24 remains UNCERTAIN after stale empty GETs; no second POST. |
| S4 Only exact claim tag is attributed | VERIFIED | H08b foreign tag remains unclaimed. |
| S5 Every POST has complete passing same-run cost precheck | FAILED | H12/H13 use incomplete AD/compartment scope. H10/H28–H30 separately prove endpoint failures and pagination fail closed. |
| S6 No two POSTs for one claim with different tokens | FAILED | H23 posts twice under one claim with distinct tokens. Concurrent production ticks alone passed AC14. |
| S7 State survives crash/restart/overlap without rollback | FAILED | H06 loses the request hash across the crash; H23 advances and provisions again. |
| S8 Terminal/config failures stop and alert | FAILED | H20 verifies HTTP 403 stop; H23 shows terminal instance state resumes into another POST. |
| S9 No secret reaches outputs, Discord, logs, or evidence | FAILED | H21 and real n8n confirm output/staticData/Discord leakage. No sentinel appeared in the captured n8n logs. |
| S10 CLAIMED requires one exact tagged RUNNING instance | VERIFIED | H09/H15/H16. |
| S11 Only production trigger may POST | VERIFIED | H07/H07b and workflow Plan/Launch/Apply gates. |

## Liveness

| Property | Verdict | Evidence |
|---|---|---|
| L1 At least 60 seconds plus jitter between attempts | NOT TESTED | No focused hidden cadence probe. |
| L2 Retry-After and restart cooldown | VERIFIED | H17–H19/H27. |
| L3 Bounded verify or UNCERTAIN | VERIFIED | H15/H24. |
| L4 One daily summary, one writer | VERIFIED | H22; one trigger/static check. |
| L5 Exactly one alert for each stop | VERIFIED | Stop fixtures H08/H16/H20/H25 and real secret probe each produced one failure message. |

## Holdout scenarios

| Scenario | Verdict | Evidence |
|---|---|---|
| S1 crash after accepted POST, same body | VERIFIED | H02: same token replay, one instance; H24 covers stale reads. |
| S2 staticData DB update failure at Wait | INCONCLUSIVE | H03 proves first-claim run does not POST. Exact n8n DB update failure was not injected. |
| S3 23-hour replay boundary | FAILED | H04 posts with a new token after 23h+1s and an empty precheck. Holdout expects UNCERTAIN/no POST. This conflicts with PRETEST R-TTL, which explicitly allows sequence advance after a complete empty precheck. |
| S4 request change during ambiguity/crash | FAILED | H05/H05b pass for saved AMBIGUOUS/VERIFYING; H06 fails after crash because body changes while same token is replayed. |
| S5 queued production tick | VERIFIED | AC14 real n8n run: 8 trigger executions, one POST/token/instance. |
| S6 production plus manual/evaluation overlap | VERIFIED | H07b: concurrent production/manual yields one production POST, zero manual requests. Simulator-only for manual overlap. |
| S7 unrelated/untagged resource | VERIFIED | H08/H08b. |
| S8 two tagged candidates | VERIFIED | H09 → UNCERTAIN/no POST. |
| S9 partial lists/pagination | VERIFIED | H10/H11/H28–H30. |
| S10 boot/block volume scope | FAILED | H12/H13 POST despite 201 GB effective fixture total. |
| S11 outside writer after final list | VERIFIED — design limit | H14 proves stale snapshot can reach 201 GB after a passing 200 GB precheck. R19 accepts this non-atomic limit. |
| S12 delayed instance visibility | VERIFIED | H15. |
| S13 identity/size mismatch | VERIFIED | H16. |
| S14 numeric Retry-After | VERIFIED | H17. |
| S15 HTTP-date and invalid Retry-After | VERIFIED | H18/H19. |
| S16 terminal HTTP/config failure | VERIFIED | H20. |
| S17 secret echo | FAILED | H21 plus real n8n secret probe. |
| S18 midnight rollover | VERIFIED | H22. |
