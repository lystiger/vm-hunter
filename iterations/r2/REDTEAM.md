# REDTEAM — VMHunter 1.0 Oracle A1 claimer, r2

**Result: FAIL.** Confirmed failures include duplicate provisioning, cost-guard bypass, and secret leakage.

## Findings

### R1 — Critical: terminated claim provisions again

**Evidence:** `workflows/claim-oracle-a1.json`, Apply `jsCode:28,136-139`; hidden `tests/hidden_suite.py:365-373`. **Confirmed by run: yes.**

**Reproduction:** H23 starts one tagged RUNNING instance. Next tick changes it to TERMINATED. Apply transitions to HUNTING and advances sequence. A later tick POSTs with a new token. Output: `POSTs=2, instances=2, distinct_tokens=2`.

**Fix:** Treat TERMINATED/FAILED as a durable stop for this claim. Require explicit operator action and a new claim ID before another launch.

### R2 — Critical: storage outside configured AD/compartment bypasses guard

**Evidence:** Cost guard `jsCode:97-98`; hidden `tests/hidden_suite.py:265-279`. **Confirmed by run: yes.**

**Reproduction:** H12 places 151 GB boot storage in another AD; code queries only `compartmentId=<configured>&availabilityDomain=<configured>`, then POSTs a 50 GB launch. H13 places 151 GB in a child compartment; code queries only the configured compartment and POSTs. Both cases exceed 200 GB with the requested volume.

**Fix:** Inventory every AD and relevant subcompartment in the budget scope. Refuse POST if any required scope cannot be listed completely. Oracle list endpoints accept compartment and AD filters: [boot volume listing](https://docs.oracle.com/en-us/iaas/Content/Block/Tasks/list-bv-boot-volume.htm), [block volume listing](https://docs.oracle.com/en-us/iaas/Content/Block/Tasks/listingvolumes.htm).

### R3 — Critical: provider error text leaks into Discord and n8n state

**Evidence:** Launch `jsCode:54-56,89`; Apply `jsCode:215-218`; hidden `tests/hidden_suite.py:341-349`. **Confirmed by run: yes.**

**Reproduction:** H21 returns fake private-key and auth sentinels in a 403 body. Both appear in Code-node outputs, persisted staticData, and Discord body. Real n8n 1.123.87 repeats the leak. Captured n8n logs did not contain either sentinel.

**Fix:** Do not persist or send provider-controlled `code` or `message`. Use fixed safe error text, status, and a validated request ID. Redact all secret-bearing inputs before any output or state write.

### R4 — High: crash replay reuses token with changed request body

**Evidence:** Launch `jsCode:21,31-32`; Apply `jsCode:127`; hidden `tests/hidden_suite.py:204-212`. **Confirmed by run: yes.**

**Reproduction:** H06 crashes after POST, before Apply saves the body hash. The saved claim stays HUNTING with `bodyHash=null`. Change image before restart. Next run sends a second POST with the same token and different body hash. The mock's behavior is not provider proof: `claimer_sim.cjs:11` chooses 409 for this case.

**Fix:** Freeze and durably bind canonical request bytes/hash to the sequence before POST. If persistence cannot be confirmed or current body differs after crash, enter UNCERTAIN without POST. OCI documents retry tokens for retrying the same action after timeout/server errors, but does not establish changed-body replay semantics: [OCI retry token guide](https://docs.oracle.com/en-us/iaas/Content/API/Concepts/usingapi.htm).

### R5 — High: 23-hour holdout expects stop; workflow rotates token and posts

**Evidence:** Launch `jsCode:31-32`; PRETEST R-TTL `iterations/r2/PRETEST.md:114`; holdout scenario S3 `scenarios.md:9`; hidden `tests/hidden_suite.py:174-184`. **Confirmed by run: yes.**

**Reproduction:** H04 starts HUNTING at 23h+1s with no tagged instance. Complete precheck passes, then code advances sequence and POSTs. Output: `posts=1, phase=HUNTING`. Holdout S3 expects UNCERTAIN/no POST.

**Fix:** Resolve the contract conflict. Safer behavior for a possibly committed but invisible launch is UNCERTAIN with no new token. PRETEST R-TTL currently directs the opposite.

### R6 — Medium: DB failure at Wait was not injected

**Evidence:** `tests/hidden_suite.py:169-172`; scenario S2 `scenarios.md:8`. **Confirmed by run: no.**

**Reproduction:** H03 verifies a fresh claim does not POST in its initialization run. H02 simulates crash after POST. Neither injects a real n8n staticData DB update failure at Wait.

**Fix:** Add a local n8n 1.123.87 SQLite update-failure injection and assert POST count and loaded staticData after restart.

## DEV claims contradicted or incomplete

- EVIDENCE AC6 says boot and block volumes are covered. H12/H13 show only the configured AD and compartment are queried; broader cost scope is missed.
- EVIDENCE AC9 says terminal instances alert and hunt with a new token. H23 confirms the resulting second instance, contrary to invariant S1 and the terminal-stop contract.
- EVIDENCE AC12 claims no secret reaches messages, outputs, or staticData. H21 and real n8n show private-key/auth sentinel leakage.
- EVIDENCE AC18 covers body changes in AMBIGUOUS/VERIFYING. It misses the crash path: H06 leaves HUNTING with no saved body hash.
- EVIDENCE AC14 was UNPROVEN in DEV. Real n8n 1.123.87 run here verifies production overlap behavior under concurrency limit 1.

## Unverified boundaries

- No real OCI or Discord calls were made. Retry-token behavior for same-token/different-body requests remains unproven; Oracle docs describe safe retries of the same action and token expiry, not changed-body replay.
- S2's database write failure at Wait was not injected.
- Manual overlap was deterministic in the Code-node simulator, not concurrently exercised through real n8n's UI/API.
- Undefined `$mode` was injected in the simulator. Real internal task-runner run used the production trigger path.
- L1's regular attempt cadence was not measured.
- `./scripts/check` was not run because it writes inside the protected product repository. Its static, pytest, and import checks ran separately.
- Hidden test output used labels for sentinel categories only; no literal sentinel was written to these reports.
