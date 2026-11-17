# PRETEST — VMHunter 1.0 reliability, round 2

**Status:** Draft for Lystiger (PRETEST stage output; DEV may read this file)
**Date:** 2026-11-17
**Author:** orchestrator, Claude Code (Opus 5.5). Adversarial scenarios by Codex `gpt-6-luna` xhigh (see "Limit scenarios").
**Branch:** `fix/vmhunter-1-0-reliability-r2` from `474d418`
**Brief and decisions:** LysStack `projects/vm-hunter/reliability-r2-brief.md` (R1–R21; grill closed after round 3)
**Scope:** `workflows/claim-oracle-a1.json` and its tests only. Watcher, notify and error workflows unchanged. VMHunter 2.0 untouched.
**Round-1 provenance:** `PRETEST.md`, `EVIDENCE.md`, `VERDICT.md` at the repository root (commit `474d418`), treated as untrusted.

## 1. Facts this plan rests on

| # | Fact | Evidence |
|---|---|---|
| F1 | OCI `LaunchInstance` accepts `opc-retry-token`; a retry with the same token after a timeout or 5xx does not execute the action again; tokens expire after 24 h and can be invalidated earlier. | OCI Python SDK `oci/core/compute_client.py` `launch_instance` (docstring, `header_params`); OCI docs `Content/API/Concepts/usingapi.htm` "Retry Token" |
| F2 | `LaunchInstanceDetails` carries `freeformTags`; `ListInstances` returns them per instance. | SDK `oci/core/models/launch_instance_details.py:68`; list-side return: UNPROVEN until fixture recorded from the SDK `Instance` model |
| F3 | Token reuse with a different body, and replay behaviour after a 5xx: UNPROVEN. The design must not depend on either. | — |
| F4 | `opc-request-id` is a support/tracing identifier, not an idempotency key. | `usingapi.htm` "Request and Response Format" |
| F5 | n8n 1.123.87: each execution loads a DB snapshot of staticData; overlapping executions do not see each other's changes; saves are whole-column overwrites at execution end (success, handled error, waiting); no mid-execution persist primitive. | `iterations/r2/runs/codex-pretest-n8n.md` (file:line per row) |
| F6 | Schedule ticks overlap by default: 15 runs of a 12 s read-modify-write every 5 s lost 10 updates. With `N8N_CONCURRENCY_PRODUCTION_LIMIT=1`, 6 runs lost 0 and 9 queued. | `iterations/r2/runs/spike-concurrency/` |
| F7 | The current claimer's 15-minute `nextAttemptAt` "hold" is written in memory and saved only at execution end, so it never protects an overlapping run. | F5 + `workflows/claim-oracle-a1.json` node `Due for attempt?` |
| F8 | The current claimer clears `pendingLaunch` after one negative list (node `Cost guard`, "Reconcile pendingLaunch"), attributes any new untagged A1 instance to itself, and runs a separate `Daily 09:00` trigger that writes staticData from its own snapshot. | `workflows/claim-oracle-a1.json` lines 66, 228 |

## 2. Threat model

Assets: Lystiger's OCI account (money, Always Free quota, account standing), the Discord webhook, the OCI signing key.

| Threat | Source | Consequence |
|---|---|---|
| Duplicate launch | lost response, crash after POST, overlapping executions, stale snapshot overwrite, eventual consistency in ListInstances | second A1 instance; with 4 OCPU / 24 GB already used, a billable overage or a quota error |
| Wrong attribution | an instance Lystiger created by hand, or a leftover, in the same compartment | claimer reports success for the wrong VM and stops hunting, or adopts a paid shape |
| Cost guard bypass | partial list, pagination failure, invalid config, state change between check and POST | launch over Always Free limits |
| Retry storm | 429/5xx loops, ignored `Retry-After`, lost cooldown on restart | account throttling or flagging |
| False success | HTTP 200 treated as claimed; instance later fails | hunting stops with no VM |
| Secret exposure | key, OCIDs or webhook in logs, Discord messages, evidence files | credential compromise |

Out of scope (residual, see RELEASE_GATE): resources created by Lystiger in the OCI console during the seconds between the cost check and the POST; OCI-side billing rules beyond the documented Always Free limits; n8n queue mode.

## 3. Invariants

Safety (must never be violated; a stop is always acceptable):

| ID | Invariant |
|---|---|
| S1 | At most one instance is created per claim (`claimId`). |
| S2 | An ambiguous POST outcome never leads to a POST that could create a second instance. |
| S3 | Absence from a ListInstances result is never, by itself, proof that a launch failed. |
| S4 | Only an instance tagged `vmhunter-claim = <claimId>` is ever attributed to the claim. |
| S5 | Every POST is preceded, in the same execution and immediately before it, by complete (all pages, all succeeded) instance, boot-volume and block-volume lists and a passing cost check (R19: a fresh snapshot, not an atomic reservation). |
| S6 | Two executions cannot both POST for the same claim with different retry tokens. |
| S7 | Claim state survives restart, crash and overlapping executions; no overlapping write can roll the claim back. |
| S8 | Terminal and configuration failures stop the claimer and alert; they never retry into a POST. |
| S9 | No secret (private key, key fingerprint, tenancy/user OCIDs, webhook URL) appears in Discord messages, n8n execution output, logs, test output or evidence. |
| S10 | "Claimed" is reported only for exactly one tagged instance in `RUNNING` whose shape, OCPUs and memory match the request. |
| S11 | Only a production trigger execution can POST; manual and test executions never do (R17). |

Liveness (desired; may be sacrificed to keep safety):

| ID | Property |
|---|---|
| L1 | While no claim exists and nothing is uncertain, the claimer keeps attempting at ≥ 60 s + jitter. |
| L2 | A 429 cooldown honours valid `Retry-After` (seconds or HTTP-date, ≤ 24 h) and survives restart; invalid guidance falls back to 60–900 s backoff with jitter. |
| L3 | A launched instance is verified within a bounded number of ticks, or the claimer enters UNCERTAIN with an alert. |
| L4 | One daily summary line per day, without a second writer. |
| L5 | Every stop (UNCERTAIN, config, cost refusal, terminal failure) produces exactly one Discord alert. |

## 4. State machine

Persisted in `$getWorkflowStaticData('global').claim` (saved at execution end only, F5). Single writer comes from `N8N_CONCURRENCY_PRODUCTION_LIMIT=1` (R10, F6); the retry token and tag are defence in depth.

```
   claimId = $env.HUNTER_CLAIM_ID (R16); missing -> STOPPED_CONFIG
                                                 v
                                            +---------+  definitive no (capacity 500, 429)
          +-------------------------------> | HUNTING | <-------------------+  seq+1
          |                                 +---------+                     |
          |                                      | cost ok, no tagged inst  |
          |                                      v (in-run only)            |
          |                                 +------------+ ----------------+
          |                                 | SUBMITTING |
          |                                 +------------+
          |              ambiguous (timeout,    |        | 200 + id
          |              no body, 409, 5xx      v        v
          |              not capacity)  +-----------+  +----------+
          |                             | AMBIGUOUS |  | ACCEPTED |
          |                             +-----------+  +----------+
          |      no re-POST (R20); reconcile|               |
          |      by tag up to 30 min        +------+--------+
          |                                        v
   tagged instance                          +-----------+  RUNNING + identity ok   +---------+
   TERMINATED/FAILED (alert) <------------- | VERIFYING | -----------------------> | CLAIMED |
                                            +-----------+                          +---------+
   >=2 tagged, 30 min with no tagged          |
   instance, verify deadline passed,          |
   body hash changed (R18), bad state         v
                                         +-----------+   manual clear only (R3)
                                         | UNCERTAIN |
                                         +-----------+
   Any phase: 400/401/403/404 or invalid config -> STOPPED_CONFIG; cost refusal -> STOPPED_COST.
```

Legal transitions are exactly the arrows above. DEV must encode them in one place and refuse any other transition (refusal = UNCERTAIN + alert).

Persisted fields (minimum): `claimId` (copy of the env value, to detect a change), `phase`, `seq`, `seqIssuedAt`, `bodyHash`, `ambiguousSince`, `instanceId`, `verifyDeadline`, `cooldownUntil`, `rateLimit`, `uncertain {reason, at}`, `summaryDay`, counters. No secrets.

Rules:
- R-TOKEN: `opc-retry-token = hex(sha256(claimId + ":" + seq))`, 64 characters (OCI maximum token length: UNPROVEN, believed 64). Every POST in phase HUNTING uses the current `seq` token. After a crash after POST but before save, the next run is in HUNTING with the same `seq`, so it re-sends the same token: this is the only same-token re-POST (R20).
- R-MODE: before the POST, refuse unless `$execution.mode` is a production trigger run (R17).
- R-BODY: `bodyHash = sha256(canonical request body)` is stored with `seq`; in AMBIGUOUS or VERIFYING, a different current body hash → UNCERTAIN (R18).
- R-ADVANCE: `seq` advances only on a definitive OCI rejection (HTTP 500 "Out of host capacity", 429, and other documented non-creating 4xx).
- R-TAG: every POST body includes `freeformTags: { "vmhunter-claim": claimId }`.
- R-PRECHECK: before any POST, list instances (all pages, all ADs in the compartment). Any non-terminated instance tagged with this `claimId` → VERIFYING, no POST. Two or more → UNCERTAIN.
- R-AMBIGUOUS: after a known ambiguous response (timeout, transport error, 5xx other than capacity, 409, 2xx without an id) → AMBIGUOUS, never re-POST; each tick lists by tag; tagged instance → VERIFYING; none after 30 min → UNCERTAIN (R20).
- R-TTL: if HUNTING is entered with `now - seqIssuedAt >= 23 h`, the run lists by tag first; any tagged instance → VERIFYING; none → advance `seq` (new token) only after a complete, successful list.
- R-SUCCESS: CLAIMED only per S10.
- R-SUMMARY: the daily summary is produced by the minute tick when `summaryDay` changes; the separate 09:00 trigger is removed (R14).

## 5. Acceptance criteria

Each criterion names its proof. "Hidden" means a TEST holdout written after DEV finishes, never shown to DEV.

| AC | Criterion | Invariants | Proof |
|---|---|---|---|
| AC1 | Two executions from the same initial staticData produce at most one instance on a mock OCI that honours retry tokens, and at most one POST token. | S1, S6 | DEV test + hidden |
| AC2 | Known ambiguous POST (timeout, 5xx non-capacity, 409, 2xx without id), then stale empty lists: no further POST of any token; tagged instance → VERIFYING; none after 30 min → UNCERTAIN + one alert. | S2, S3, L3 | DEV test + hidden |
| AC3 | Delayed visibility: tagged instance appears after k empty lists → VERIFYING → CLAIMED once RUNNING. | S3, S10 | DEV test + hidden |
| AC4 | An untagged A1 instance (or one tagged with another claimId) appearing in the compartment is never attributed; it counts only toward the cost guard. | S4 | DEV test + hidden |
| AC5 | Crash after POST before save: next run uses the same token, sees the tagged instance or re-POSTs with the same token; never a new token while a tagged instance may exist. | S1, S2, S7 | DEV test + hidden |
| AC6 | Any list failure, short page, page > MAX_PAGES, malformed body, invalid OCPU/memory env, or over-limit total → no POST, STOPPED_COST or skip-with-cooldown as specified; boot and block volumes counted. | S5 | DEV test + hidden |
| AC7 | 429 with numeric and HTTP-date `Retry-After` (case-insensitive header), invalid/past/>24 h values, restart during cooldown: wait respected from persisted `cooldownUntil`; backoff 60–900 s with jitter. | L2 | DEV test + hidden |
| AC8 | HTTP 200 alone is not CLAIMED; CLAIMED needs one tagged RUNNING instance with matching shape/OCPU/memory; mismatch → UNCERTAIN. | S10 | DEV test + hidden |
| AC9 | 400/401/403/404 and invalid config stop with one alert and no further POST; a TERMINATED/FAILED tagged instance alerts and does not silently resume over an uncertain state. | S8, L5 | DEV test + hidden |
| AC10 | Illegal transitions are refused (UNCERTAIN + alert); UNCERTAIN clears only by manual staticData edit documented in `docs/vm-setup.md`. | R3 | DEV test + hidden |
| AC11 | Daily summary is emitted once per day by the minute tick; no other trigger writes staticData. | L4, S7 | DEV test + static check |
| AC12 | No secret appears in any Discord body, Code-node return value, test output or evidence; tests assert on fake key/OCID/webhook values. | S9 | DEV test + hidden grep |
| AC13 | `docs/vm-setup.md` tells Lystiger to set `N8N_CONCURRENCY_PRODUCTION_LIMIT=1`; the workflow refuses to POST when it can detect the limit is not 1 (if detectable from `$env`), else documents the gap. | S6 | static check + doc review |
| AC14 | Local n8n 1.123.87 imports and executes the claimer against a mock OCI with the concurrency limit set: overlapping ticks never produce two POSTs. | S1, S6, S7 | hidden (TEST runs local n8n) |
| AC16 | A manual or test execution (`$execution.mode` not a production trigger run) never reaches the POST. | S11 | DEV test + hidden |
| AC17 | Missing `HUNTER_CLAIM_ID` → STOPPED_CONFIG + alert, no POST; a changed `HUNTER_CLAIM_ID` while AMBIGUOUS/VERIFYING → UNCERTAIN, never a silent new claim. | S1, S8 | DEV test + hidden |
| AC18 | Request body change (image, shape, OCPU, memory, subnet) while AMBIGUOUS or VERIFYING → UNCERTAIN, no POST. | S2 | DEV test + hidden |
| AC15 | Round-1 tests still pass, or each changed expectation is listed in `EVIDENCE.md` with the reason. | — | `./scripts/check` |

## 6. Limit scenarios

Drafted adversarially by Codex `gpt-6-luna` xhigh (7 min 12 s; 204,703 input / 23,343 output tokens). 18 scenarios, all accepted as TEST holdouts (R21); S11 (list-then-launch race with an outside writer) is a design-limit proof. The file is held outside the repository so DEV cannot tune against it: `~/.local/share/lys-holdouts/vm-hunter/scenarios.md`, SHA-256 in `runs/codex-scenarios.sha256`.

Codex also found five design holes; Lystiger closed them in round 3: H1 → R16, H2 → R17, H3 → R18, H4 → R19 (residual), H5 → R20.

## 7. Holdouts

TEST (Codex `gpt-6-luna` xhigh) writes hidden fault-injection tests after DEV stops, under
`~/.local/share/lys-holdouts/vm-hunter/`, covering AC1–AC14 and the chosen scenarios. DEV is told
never to read that path. Isolation is by ordering (holdouts do not exist while DEV runs); filesystem
isolation is not enforced (DEV runs with bypass permissions), so it is recorded as such.

## 8. Test plan and verification commands

- `./scripts/check` (static checks, pytest, local n8n import).
- Node harness that runs the Code nodes against a mock OCI with retry-token semantics and a staticData store that mimics F5 (snapshot at start, whole overwrite at end).
- TEST: hidden tests + local n8n 1.123.87 with `N8N_CONCURRENCY_PRODUCTION_LIMIT=1` against a mock OCI container on an isolated Docker network.
- No real OCI, Discord or feed calls anywhere.

## 9. Round 4 amendments (2026-11-18, after TEST round 1 FAIL)

Lystiger's decisions R22–R27 (brief). These override the sections above where they conflict.

- **State machine (R22):** VERIFYING → tagged instance TERMINATED, FAILED or STOPPED → **UNCERTAIN** (was: alert and back to HUNTING). The diagram's left-hand arrow to HUNTING is withdrawn; it contradicted S1.
- **AC6 scope (R23):** the cost guard sums OCPU, memory and storage across every compartment in the tenancy subtree and every availability domain. Any failed or partial list (compartments, ADs, instances, boot volumes, volumes) → no POST.
- **AC12 (R24):** Discord bodies, staticData and Code-node outputs carry only HTTP status, OCI `code` matching `^[A-Za-z]+$`, and `opc-request-id`. Provider message text is never stored or sent.
- **AC19 (R25):** `bodyHash` is stored when `seq` is issued. If the current body hash differs from it and no response for that `seq` was recorded, the claimer enters UNCERTAIN and sends nothing.
- **R-TTL kept (R26):** holdout S3's stricter expectation is a recorded disagreement, not a criterion.
- **S2 (R27):** TEST injects an n8n DB write failure at the Wait step.
