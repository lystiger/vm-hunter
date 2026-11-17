# EVIDENCE: VMHunter 1.0 reliability, round 2 (DEV)

**Stage:** DEV (pstack poteto-mode), Claude Opus 5.5, 2026-11-17
**Branch:** `fix/vmhunter-1-0-reliability-r2`, base `474d418`
**Contract:** `iterations/r2/PRETEST.md` (F1-F8, S1-S11, L1-L5, section 4 rules, AC1-AC18)
**Goal:** the Oracle A1 claimer launches at most one instance per claim, never POSTs without a fresh complete cost check, reports success only for a verified RUNNING instance, and stops UNCERTAIN (manual clear) when it cannot prove safety.

## Result

| Check | Result |
|---|---|
| `./scripts/check` | `RESULT: PASS` (static checks 4 files, `396 passed`, local n8n 1.123.87 import of 4 files) |
| pytest before (base `474d418`) | `230 passed in 9.58s` |
| pytest after | `396 passed in 18.29s` |
| Mutation check (12 safety mutations of the workflow) | 12 killed, 0 survived |
| Real n8n 1.123.87 run against a mock OCI | CLAIMED with 1 instance, 3 POSTs, 3 tokens, `maxInflight 1` (see "Real n8n smoke run") |

## Acceptance criteria

All tests below are in `tests/test_claim_oracle_a1_r2.py` unless named otherwise. They run whole executions through
`tests/claimer_sim.cjs` (see "Harness"). Command for every row: `.venv/bin/python -m pytest -q tests/` (output in "Commands").

| AC | Verdict | Proof |
|---|---|---|
| AC1 | PASS (test) | `test_ac1_two_executions_from_one_snapshot_create_at_most_one_instance_with_one_token[create, create-lost, capacity]`: two executions start from one snapshot; mock OCI ends with at most 1 instance and the single token `sha256("claim-a:0")`. `test_ac1_serialized_executions_never_post_twice_for_one_claim`: with the limit, 3 ticks give 1 POST. Also `test_matrix_17_...` (reliability file). Real n8n: see smoke run (queued ticks, max 1 request in flight). |
| AC2 | PASS (test) | `test_ac2_ambiguous_answer_never_posts_again_and_goes_uncertain_after_30_minutes` x8 (timeout, 503, 502, 409, 200 without id, create-no-id, create-lost, create+503): exactly 1 POST over 16 ticks, AMBIGUOUS at 28 min, UNCERTAIN at 30 min with exactly 1 failure message. `..._then_tagged_instance_appears_goes_verifying_without_a_post`; `..._with_list_failures_still_goes_uncertain_at_30_minutes`. |
| AC3 | PASS (test) | `test_ac3_accepted_instance_hidden_for_k_lists_is_verified_once_visible_and_running[k=0,1,4]`: VERIFYING for k+2 ticks, then CLAIMED with one claim message and one POST. |
| AC4 | PASS (test) | `test_ac4_untagged_and_foreign_tagged_instances_are_never_attributed` (POST still goes out), `test_ac4_untagged_instances_count_toward_the_cost_guard` (5 OCPU, STOPPED_COST), `test_ac4_an_untagged_running_a1_never_completes_a_claim_in_flight[AMBIGUOUS, VERIFYING]`. |
| AC5 | PASS (test) | `test_ac5_crash_after_post_then_visible_tagged_instance_goes_verifying_without_a_post`; `..._then_hidden_instance_reposts_only_the_same_token` (tokens `[t0, t0]`, 1 instance); `test_ac5_a_crash_anywhere_before_the_save_keeps_the_token[Cost guard, Launch instance, Apply]`. |
| AC6 | PASS (test) | `test_ac6_a_list_that_fails_for_a_passing_reason_skips_with_a_cooldown` x12 (timeout/429/500/503 on each list); `..._a_list_refused_for_configuration_stops_the_claimer` x12 (400/401/403/404 on each list); `..._a_malformed_or_short_instance_list_refuses_and_stops` x5; `..._a_malformed_volume_list_refuses_and_stops` x2; `..._a_repeated_page_token_refuses`; `..._more_than_max_pages_refuses` (101 pages); `..._every_page_of_every_list_is_counted`; `..._boot_and_block_volumes_count_toward_200_gb` x4; `..._invalid_size_settings_stop_before_any_list` x4; `..._a_request_over_the_free_limit_alone_refuses` x2. |
| AC7 | PASS (test) | `test_ac7_valid_retry_after_is_honoured_and_persisted` x4 (seconds, `Retry-After`, `RETRY-AFTER` 86400, HTTP-date); `..._invalid_past_or_too_long_retry_after_falls_back_to_backoff` x7; `..._backoff_has_jitter_and_stays_between_60_and_900_seconds` x3 (60/75/90 s); `..._backoff_is_capped_at_900_seconds_even_with_jitter`; `..._restart_during_cooldown_keeps_waiting_until_cooldown_until` (JSON round trip of static data); `..._a_wait_over_900_seconds_alerts_once_per_day`; `..._429_on_a_list_honours_retry_after_and_never_posts`. |
| AC8 | PASS (test) | `test_ac8_http_200_with_running_in_the_body_is_not_yet_claimed` (VERIFYING, VERIFYING, CLAIMED); `..._a_running_instance_that_differs_from_the_request_is_uncertain` x3 (shape, OCPU, memory); `..._two_live_tagged_instances_are_uncertain_not_claimed`; `..._hunting_with_two_live_tagged_instances_is_uncertain_without_a_post`; `..._verification_that_never_reaches_running_goes_uncertain`; `..._a_stopped_instance_before_running_is_uncertain` x2. |
| AC9 | PASS (test) | `test_ac9_a_configuration_answer_stops_with_one_alert_and_no_further_post[400,401,403,404]` (1 POST, 1 failure over 4 h); `..._a_terminated_tagged_instance_alerts_and_hunts_with_a_new_token` (tokens `[t0, t1]`); `..._a_terminated_instance_does_not_resume_an_uncertain_claimer`; `..._a_terminating_instance_is_waited_for_not_replaced`. |
| AC10 | PASS (test) | `test_ac10_transitions_live_in_one_table_in_the_apply_node`; `test_ac10_an_illegal_transition_is_refused_with_uncertain_and_one_alert` x5; `..._a_stored_phase_outside_the_saved_phases_is_illegal` x5; `..._uncertain_is_not_cleared_by_time_settings_claim_id_or_oci`; `..._the_documented_manual_clear_resumes_hunting_with_a_precheck`; `..._docs_explain_the_manual_clear`. The documented clear was also run on n8n 1.123.87 (see "Manual clear on real n8n"). |
| AC11 | PASS (test + static) | `test_ac11_the_summary_goes_out_once_when_the_date_changes` (5 ticks over 3 days: summaries only on the 2 date changes); `..._the_summary_is_sent_in_every_phase`; `..._the_claimer_has_one_trigger_and_one_static_data_writer`. Static rule `oracle-launch-multiple-triggers` (`test_rule_oracle_launch_multiple_triggers`) fails the round-1 claimer: `oracle-launch-multiple-triggers: Oracle launch workflow has 2 triggers: Daily 09:00, Every minute`. The simulator also throws if any node but Apply writes static data, in every test. |
| AC12 | PASS (test) | `test_ac12_no_secret_in_messages_node_outputs_or_static_data`: five runs (400 echoing the compartment, tenancy and fingerprint; lost response to claim and next-day summary; cost refusal; list timeout; missing PEM) and asserts the fake tenancy, user, fingerprint, webhook, compartment, `BEGIN`, `PRIVATE KEY` appear in no Discord message, no node output, no error and no static data; the echoed OCIDs arrive as `<ocid>`. Test output and this file hold only the fake values from `tests/claimer_harness.py`. |
| AC13 | PASS (test + doc) | `test_ac13_docs_set_the_concurrency_limit_to_1`; `test_ac13_the_claimer_refuses_to_post_unless_the_limit_is_1` x5 (unset, empty, -1, 2, 10: no OCI request at all, STOPPED_CONFIG, 1 alert); `test_ac13_launch_itself_refuses_when_the_limit_is_not_1`. The limit is detectable: a Code node read `$env.N8N_CONCURRENCY_PRODUCTION_LIMIT` = `"1"` on n8n 1.123.87 (spike below). |
| AC14 | UNPROVEN (hidden TEST) | DEV evidence only: the real n8n smoke run below. The hidden TEST holdout is the proof. |
| AC15 | PASS (changed expectations listed) | `./scripts/check` passes; every changed round-1 expectation is in "Changed round-1 expectations". |
| AC16 | PASS (test) | `test_ac16_only_a_production_trigger_run_reaches_oci` x6 (test/manual, production/manual, retry, cli, webhook, `$mode` undefined: no request, nothing saved); `test_ac16_launch_itself_refuses_outside_a_production_trigger_run` x2. |
| AC17 | PASS (test) | `test_ac17_a_missing_claim_id_stops_with_one_alert_and_no_post`; `..._a_claim_id_removed_while_hunting_stops`; `..._a_changed_claim_id_in_flight_is_uncertain_never_a_new_claim` x4; `..._a_new_claim_id_outside_a_launch_starts_a_new_claim_with_new_tokens` x4 (claim saved before any POST, token `sha256("claim-b:0")`, tag `claim-b`). |
| AC18 | PASS (test) | `test_ac18_a_changed_launch_body_in_flight_is_uncertain_without_a_post` x12 (image, OCPUs, memory, subnet, AD, SSH key; AMBIGUOUS and VERIFYING); `..._after_a_manual_clear_a_changed_body_never_reuses_the_old_token`; `..._after_a_manual_clear_the_same_body_reuses_the_token`. Shape is a constant in the workflow, not a setting; a shape mismatch is caught by AC8. |

Count: 17 PASS (16 by test, AC15 by the check run), 1 UNPROVEN (AC14, hidden TEST by design).

Also proved: `test_r_ttl_*` x2 (R-TTL), `test_r_tag_every_post_carries_the_claim_tag_and_token`, `test_legacy_round_1_state_is_uncertain_until_cleared`, `test_every_saved_static_data_holds_a_claim_phase_from_the_table`.

## Harness

- `tests/claimer_sim.cjs` runs the workflow by its connections (Schedule Trigger, Code, IF v2 string compare with strict types, Wait, Execute Workflow captured as Discord messages). Static data follows F5: each execution deep-copies the stored object at start; at end it replaces the stored object whole, only if changed and not crashed (`crashAfter`/`crashBefore` lose the run). `parallel` starts executions together so both read one snapshot. Nodes other than Apply get a read-only proxy that throws on write.
- The mock OCI pages lists (`pageSize`), hides new instances for `createdHiddenLists` lists, and honours `opc-retry-token`: a token that created an instance returns that instance and creates nothing; the same token with a different body answers 409 (F3 is unproven; the mock picks one plausible answer, and the design does not depend on it).
- `tests/claimer_harness.py` holds fixtures and helpers; `tests/conftest.py` the `key`, `run` and `sim` fixtures.

## Mutation check

Script (scratchpad, not committed): mutate one rule in the workflow JSON, run the three claimer test files with `-x`, restore.

```
KILLED    ambiguous-empty-list-resumes-hunting     test_ac2_ambiguous_answer_never_posts_again_and_goes_uncertain_after_30_minutes[timeout-]
KILLED    untagged-instances-attributed            test_ac4_untagged_and_foreign_tagged_instances_are_never_attributed
KILLED    token-not-from-seq                       test_ac1_two_executions_from_one_snapshot_create_at_most_one_instance_with_one_token[create]
KILLED    no-mode-gate-in-plan-and-launch          test_ac16_only_a_production_trigger_run_reaches_oci[test-manual]
KILLED    no-claim-tag                             test_ac2_ambiguous_then_tagged_instance_appears_goes_verifying_without_a_post
KILLED    no-ambiguous-deadline                    test_ac2_ambiguous_answer_never_posts_again_and_goes_uncertain_after_30_minutes[timeout-]
KILLED    volumes-not-counted                      test_ac6_boot_and_block_volumes_count_toward_200_gb[boot1-block1-False]
KILLED    http200-is-claimed                       test_ac1_serialized_executions_never_post_twice_for_one_claim
KILLED    body-hash-ignored                        test_ac18_a_changed_launch_body_in_flight_is_uncertain_without_a_post[HUNTER_OCI_IMAGE_OCID-...]
KILLED    concurrency-limit-ignored                test_ac13_the_claimer_refuses_to_post_unless_the_limit_is_1[None]
KILLED    list-page-not-followed                   test_ac6_a_repeated_page_token_refuses
KILLED    identity-not-checked                     test_ac8_a_running_instance_that_differs_from_the_request_is_uncertain[change0]
```

The first pass had `concurrency-limit-ignored` SURVIVED: Launch's own gate still stopped the POST. AC13 now also asserts that no OCI request happens at all, which kills it.

## n8n facts checked in DEV (n8n 1.123.87, Docker, `--network none`)

| Question | Answer | Evidence |
|---|---|---|
| What does a Code node see in a production schedule run? | `$execution.mode` = `"production"`, `$mode` = `"trigger"`, `$env.N8N_CONCURRENCY_PRODUCTION_LIMIT` = `"1"` | Spike workflow logged `{"execMode":"production","rawMode":"trigger","limit":"1"}` x4 into static data; executions `[('trigger','success',4)]`. Source: `n8n-core/dist/.../get-additional-keys.js` maps `mode === 'manual' ? 'test' : 'production'`, so retry, cli and webhook runs are also `"production"`; hence the extra `$mode === 'trigger'` gate. |
| Does `export:workflow` include static data? | Yes, as `staticData` (export is an array of one workflow) | exported keys list included `staticData`; `export is array: true` |
| Does importing an edited export replace static data? | Yes, and the import deactivates the workflow | DB after import: `(0, '{..."global":{"edited":true}}')` |
| Does importing a repository file (no `staticData`) keep static data? | Yes | DB after re-import of the repo file: unchanged `{"global":{"edited":true}}` |

## Manual clear on real n8n

The `docs/vm-setup.md` step 16 sequence, run with a compose file shaped like the VM's (named volume, `env_file`):
seed `claim.phase = "UNCERTAIN"`, then `docker compose stop n8n`, `run --rm n8n export:workflow --id=claimOracleA1 --pretty --output=...`,
`cp` out, edit `"phase": "UNCERTAIN"` to `"phase": "HUNTING"` (line 307), `cp` back, `import:workflow`, `update:workflow --active=true`,
then a re-import of the repository file (the update step). Final state read back:

```
active: false claim: {"claimId":"claim-a","phase":"HUNTING","seq":3,"uncertain":{"reason":"seeded","at":1}}
```

`active: false` is after the extra repository re-import, which deactivates (step 14 tells the owner to re-activate). The clear itself held.

## Real n8n smoke run

Setup (scratchpad, not committed): n8n 1.123.87 container and a small Node mock OCI container on an internal Docker
network (no internet), repository workflows imported, claimer activated. Env: `HUNTER_CLAIM_ID=smoke-claim`,
`N8N_CONCURRENCY_PRODUCTION_LIMIT=1`, fake OCIDs, a throwaway key, `HUNTER_OCI_API_BASE` and the webhook pointing at
the mock. The mock delays every GET by 15 s, so one run lasts about 75 s and minute ticks pile up behind it. Its POST
script is capacity, capacity, then create-lost (instance created, connection dropped); the new instance is hidden for
one list, then shows PROVISIONING, then RUNNING. The mock counts requests in flight.

Mock log (one line per request, body omitted):

```
16:03:21 list visible 0 | bootVolumes | volumes | post token fc50da7eb9d0 tag smoke-claim   (capacity)
16:06:21 list visible 0 | bootVolumes | volumes | post token 0e8c5f086694 tag smoke-claim   (capacity)
16:09:20 list visible 0 | bootVolumes | volumes | post token dc7c2b31b261 tag smoke-claim   created ocid1.instance.oc1..smoke1, answer lost
16:12:19 list visible 0                       (AMBIGUOUS: instances only, no POST)
-- the 720 s window ended; n8n restarted on the same database (an n8n restart during AMBIGUOUS) --
16:14:23 list visible 1                       (tagged instance seen: VERIFYING)
16:16:23 list visible 1 | discord             (RUNNING, size matches: CLAIMED, one claim message)
mock state: posts 3, distinct tokens 3, instances 1 (smoke1, RUNNING), maxInflight 1
```

n8n database:

```
executions: ('claimOracleA1','trigger') x15, ('notifyDiscord01','integrated') x1, all status success
exec 2  16:02:36.006 -> 16:03:51.150   (launch run)
exec 3  16:03:51.156 -> 16:03:51.175   (the 16:03 tick, queued until exec 2 ended, then idle in cooldown)
claim: phase CLAIMED, seq 2, instanceId ocid1.instance.oc1..smoke1, uncertain null, stop null
counters: costGuardChecks 3, attempts 3, responsesReceived 2, outOfCapacity 2, timeouts 1, ambiguous 1, errors 1, success 1
```

What it shows on the real engine: queued ticks under the limit (never two claimer runs at once, `maxInflight 1`);
every POST preceded by all three lists in the same run; tag and a new token per definitive answer (`seq` 0, 1, 2);
no POST after the lost answer; state kept across an n8n restart; the claim reported only after the tagged instance
was RUNNING. Not shown here: the AMBIGUOUS 30-minute deadline and two overlapping runs (covered by AC1 and AC2 tests).

## Commands run (exact) and outputs

```
$ .venv/bin/python -m pytest -q            # at base 474d418, before any change
230 passed in 9.58s

$ ./scripts/check                          # after the change
PASS: 4 workflow file(s) checked
396 passed in 18.29s
PASS static workflow checks
PASS tests
PASS local n8n import (4 file(s))
RESULT: PASS

$ python3 scripts/check_workflows.py <474d418 claim-oracle-a1.json>
FAIL ...: oracle-launch-multiple-triggers: Oracle launch workflow has 2 triggers: Daily 09:00, Every minute

$ git diff --stat 474d418                  # tracked files; new files listed below
 .env.example                              |   5 +
 docs/vm-setup.md                          | 111 +++++-
 scripts/check_workflows.py                |  10 +
 skills/monitoring/SKILL.md                |   4 +-
 skills/provider-oracle/SKILL.md           |  12 +-
 tests/test_check_workflows.py             |  12 +
 tests/test_claim_oracle_a1.py             | 590 +++++++++++-------------------
 tests/test_claim_oracle_a1_reliability.py | 349 ++++++++----------
 workflows/claim-oracle-a1.json            | 194 ++++------
 9 files changed, 573 insertions(+), 714 deletions(-)
New: tests/claimer_sim.cjs (243), tests/claimer_harness.py (224), tests/conftest.py (46),
     tests/test_claim_oracle_a1_r2.py (729), tests/fixtures/bad/launch_with_two_triggers.json (117),
     tests/fixtures/bad/static_data_in_export.json (92), iterations/r2/EVIDENCE.md.
```

## Files changed

- `workflows/claim-oracle-a1.json`: nodes `Due for attempt?`, `Refused?`, `Read response`, `Daily 09:00`, `Shape summary` removed; `Plan`, `Needs OCI?`, `Apply` added; `Cost guard` and `Launch instance` rewritten. Flow: `Every minute -> Plan -> Needs OCI? -> Jitter -> Cost guard -> Launch instance -> Apply -> Has message? -> Notify Discord`, with `Needs OCI?` false going straight to `Apply`.
- `.env.example`: `HUNTER_CLAIM_ID=`, `N8N_CONCURRENCY_PRODUCTION_LIMIT=` (empty values: `test_env_example_lists_names_without_secret_values` allows only empty, `https://` or `crypto`; the comment says it must be 1).
- `scripts/check_workflows.py`: rules `oracle-launch-multiple-triggers` (only for workflows that launch Oracle instances, so `watch-offers.json`, out of scope, still passes) and `static-data-in-export`.
- `docs/vm-setup.md`: steps 5, 12, 13, 14, troubleshooting, new step 16. `skills/provider-oracle`, `skills/monitoring`: responses table and claimer summary.

## Changed round-1 expectations

Each round-1 test name below kept its name unless shown with an arrow. Mechanical changes (same behaviour, new node
boundaries): tests now run whole ticks instead of one node, so exact counter dicts gain `costGuardChecks: 1`; waits
are read from `claim.cooldownUntil` instead of `nextAttemptAt`; the signer test passes `freeformTags` in the body;
the cost-guard unit tests read the `guard` verdict instead of `kind/title/body`. Behaviour changes, each required by the spec:

| Round-1 test | Round-1 expectation | Round-2 expectation | Spec reason |
|---|---|---|---|
| `test_claimed_row_records_the_claim` | untagged listed instance with the accepted id completes the claim | the listed instance must carry `vmhunter-claim=claim-a` | S4, R-TAG |
| `test_other_status_counts_as_an_error_and_does_not_stop` -> `test_other_status_is_ambiguous_and_does_not_stop` | 503 is an error, keep launching | 503 is AMBIGUOUS, no further POST | R-AMBIGUOUS, R20, S2 |
| `test_every_attempt_waits_at_least_60_seconds[401]` | 401 sets a 60 s wait | parameter removed: 401 is a stop (STOPPED_CONFIG), its wait is moot | S8 |
| `test_429_reaching_the_cap_alerts_once_per_day` | alert key `capReached` | alert key `longWait`, still once per day at a wait of 900 s or more | R13 |
| `test_an_attempt_holds_the_claimer_while_it_runs` | 15-minute in-memory hold | removed: overlapping executions never see it (F5, F7); replaced by the concurrency limit plus retry token (AC1) | R10, F7 |
| `test_changed_settings_start_a_stopped_claimer_again` -> `test_changed_settings_do_not_start_a_stopped_claimer` | a settings change lifts a stop | stops stay until a manual clear or a new `HUNTER_CLAIM_ID` | Section 4 "legal transitions are exactly the arrows", R3 |
| `test_a_stop_from_before_settings_were_tracked_is_lifted_once`, `test_a_stop_recorded_under_older_claimer_code_is_lifted_once` -> `test_a_stop_from_round_1_static_data_needs_the_manual_clear`, `test_a_stop_is_lifted_by_the_manual_clear` | old stops lift themselves once | round-1 state goes UNCERTAIN; the manual clear lifts a stop | R3, S1 |
| `test_counters_count_each_outcome_across_attempts` | sequence included a 503 counted as an error | the 503 is left out (it ends launches as AMBIGUOUS) | R-AMBIGUOUS |
| `test_shape_summary_reports_and_resets_the_counters` | `Shape summary` node at 09:00 | Apply's summary on the date change, same title and body format | R14 |
| `test_guard_refuses_when_any_list_fails` | list 401/404 is a cost-guard refusal | STOPPED_CONFIG, message `Could not list existing resources: ...` | Section 4 "any phase 400/401/403/404 -> STOPPED_CONFIG" |
| `test_matrix_10_network_timeout_before_response_marks_unknown` -> `..._marks_ambiguous` | `pendingLaunch` | phase AMBIGUOUS | R-AMBIGUOUS |
| `test_matrix_11_...`, `test_holdout_h1_multipage_reconciliation` | any new untagged A1 instance is ours | only the tagged instance (h1: untagged one on another page is ignored) | S4 |
| `test_matrix_15_terminal_failure_clears_pending_and_resumes_hunt` -> `..._alerts_and_resumes_hunt_with_a_new_token` | resume hunting | resume hunting with `seq+1` (new token) and one alert | AC9, R-ADVANCE |
| `test_matrix_17_overlapping_scheduler_executions_at_most_one_launch` | the second run is held by the in-memory hold | both overlapping runs send one token; one instance | F5, AC1 |
| `test_holdout_h2_...`, `test_holdout_h3_...`, `test_matrix_18_...` | `pendingInstance`, `Shape summary` | VERIFYING, Apply summary; same waits and preserved rate-limit state | R14 |
| `test_holdout_h4_malformed_200_without_id_reconciles_safely` | `pendingLaunch` | AMBIGUOUS | R-AMBIGUOUS |
| `test_invalid_ocpus_refuses_fail_closed` | cost-guard refusal after lists | STOPPED_CONFIG before any list | Section 4 "invalid config -> STOPPED_CONFIG" |
| `test_pending_launch_negative_reconcile_resumes_hunt` -> `test_ambiguous_negative_reconcile_keeps_waiting` | one empty list clears the pending launch | stays AMBIGUOUS | S3, R20 (the audit finding) |
| `test_pending_instance_not_found_clears_and_alerts` -> `test_verifying_instance_not_found_keeps_waiting_until_the_deadline` | missing from one list: alert and resume | VERIFYING until the 30-minute deadline, then UNCERTAIN | S3, L3 |

## Decisions made in DEV

| # | Decision | Why (safest option) |
|---|---|---|
| D1 | Four Code nodes: `Plan` (reads only), `Cost guard` (lists, verdict), `Launch instance` (body hash, gates, POST), `Apply` (only writer, the one `TRANSITIONS` table, all effects and messages). | One table in one place; a run that fails before Apply saves nothing. |
| D2 | Gate on `$execution.mode === 'production' && $mode === 'trigger'` in Plan, Launch and Apply. | `$execution.mode` is `production` for retry and cli runs too (source above). Apply's gate stops a UI retry from replaying an old tick. |
| D3 | `$env.N8N_CONCURRENCY_PRODUCTION_LIMIT !== '1'` is invalid config (STOPPED_CONFIG) in Plan, and Launch refuses too. | Fails closed: a limit set any other way than this variable also stops the claimer. |
| D4 | `STOPPED_CONFIG` and `STOPPED_COST` have no automatic exit; they clear by the same manual edit as UNCERTAIN, or by a new `HUNTER_CLAIM_ID`. | Section 4 draws no arrow out of them. |
| D5 | `new-claim` (fresh `seq` 0) is legal from HUNTING, CLAIMED, STOPPED_CONFIG, STOPPED_COST; never from UNCERTAIN; in AMBIGUOUS or VERIFYING a changed or removed id is UNCERTAIN. The new claim is saved in one run and launches from the next. | R16, AC17; claim persisted before any POST. |
| D6 | In AMBIGUOUS/VERIFYING, a list 400/401/403/404 or invalid settings go STOPPED_CONFIG (claim fields kept); a body change goes UNCERTAIN. | Section 4 "any phase"; R18. |
| D7 | Manual clear = export with static data, set `"phase": "HUNTING"`, import, activate, with n8n stopped. | No static data editor was found in the n8n editor (UNPROVEN that none exists); the CLI path was run end to end. |
| D8 | After a clear, HUNTING lists first. The old token is reused only if the body hash still matches; otherwise `seq+1`. | Avoids F3 (same token, different body). |
| D9 | Round-1 keys (`claimed`, `pendingInstance`, `pendingLaunch`, `stopped`) with no `claim` go UNCERTAIN. | A round-1 claim or pending launch cannot be attributed by tag. |
| D10 | AMBIGUOUS window 30 min (R20); VERIFYING deadline 30 min after acceptance or first sight (L3 bound). | Spec gives 30 min for R20; L3 needs a bound. |
| D11 | Retry-After valid = integer seconds or a date, `0 < s <= 86400`; wait = max(backoff with jitter, Retry-After); decimals invalid. | R13; at least as polite as either. |
| D12 | Jitter 0-30 s is added to the persisted cooldown (capped at 900 s) and the Wait node still adds 0-30 s before OCI calls. | AC7 "with jitter"; AGENTS rule 5. |
| D13 | One alert per day when the wait reaches 900 s or more. | Keeps the round-1 cap alert and covers R13 ">900 s". |
| D14 | "Short page" = a page with `opc-next-page` and no items, or a page token seen before. Non-array, unparsable, invalid items, other non-200 statuses, more than 100 pages = incomplete: STOPPED_COST in HUNTING, keep waiting in AMBIGUOUS/VERIFYING. | AC6 does not define "short page". |
| D15 | VERIFYING: TERMINATING waits; STOPPED/STOPPING is UNCERTAIN; TERMINATED goes HUNTING with `seq+1` and one alert. OCI has no `FAILED` instance state. | A TERMINATING instance still counts in the cost guard; re-POSTing the old token would replay the terminated instance. |
| D16 | Invalid OCPU/memory settings are STOPPED_CONFIG (Plan), not STOPPED_COST. | Section 4 "invalid config -> STOPPED_CONFIG"; AC6 accepts any no-POST stop. |
| D17 | OCI error text is redacted (`ocid1.*` -> `<ocid>`, fingerprints) before it reaches a message; network errors report `error.code` only. | S9: an OCI 400 may echo the request. |
| D18 | Static rule `oracle-launch-multiple-triggers` is scoped to workflows that launch Oracle instances. | `watch-offers.json` has the same two-trigger pattern and is out of scope (R14 note). |

## Spec ambiguities resolved

- AC18 lists "shape": shape is a constant in the workflow, so a shape change can only appear on the instance; AC8's identity check covers it.
- AC6 "short page", "invalid OCPU/memory env -> STOPPED_COST or skip": see D14, D16.
- "TERMINATED/FAILED": OCI instance states have no FAILED (skills/provider-oracle); TERMINATED is the terminal case.
- R-TTL `seqIssuedAt`: set when a `seq` is created (claim start or advance), because a POST time cannot be saved before a crash.

## TDD record

Honest order: the four node sources were drafted first, then the harness and all tests, before any of them ran. The
first test run found 2 test bugs (wrong tick count in an AC8 test; `null ?? 'trigger'` in the harness turning
`$mode: undefined` into `trigger`) and no product bug. The mutation check above is the evidence that the tests fail
when the rules break.

## Residual risks (for TEST to attack)

1. **F3 after a crash.** A crash after the POST loses the run's body hash. If the owner changes a launch setting before the next tick and the created instance is still invisible, the next POST reuses the token with a different body. OCI's answer is unproven; a 409 lands in AMBIGUOUS then UNCERTAIN, but a second instance cannot be excluded.
2. **Boot volumes in other ADs and sub-compartments are not counted** (pre-existing: `bootVolumes` is listed for `HUNTER_OCI_AVAILABILITY_DOMAIN` only, every list for one compartment only). The doc sets the compartment to the tenancy, but child compartments are not listed.
3. **Console race (R19)**: a resource created by hand between the cost check and the POST.
4. **`$mode` under task runners** (`N8N_RUNNERS_ENABLED=true`): not tested. If `$mode` is undefined there, the claimer idles; only the missing daily summary shows it.
5. **Token invalidated early** ("can be invalidated before then due to conflicting operations", F1) after a crash with an invisible instance: the re-POST could create a second instance. Mitigated only by the precheck.
6. **Queue mode** is untested; the single-writer argument rests on `N8N_CONCURRENCY_PRODUCTION_LIMIT=1` in regular mode (F6).
7. **Liveness:** stops are sticky by design; a bad PEM or an invalid `GENERIC_TIMEZONE` makes every run throw, and the error workflow reports each one.
8. **Simulator fidelity:** IF and Wait are modelled, not run; the real n8n smoke run is the only check of the true engine in DEV.
