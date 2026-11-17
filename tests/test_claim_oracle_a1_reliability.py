"""Round-1 reliability matrix and holdouts for VMHunter 1.0, ported to the round-2 claimer.

Each test keeps its round-1 name. Where round 2 changed the expected behaviour, the test says so in its first
comment and iterations/r2/EVIDENCE.md lists it.
"""
import json
from datetime import datetime, timezone

from claimer_harness import CLAIM, MINUTE, NOW, a1, claim_of, hunting, messages, oci_step, parallel, posts, tick

TOO_MANY = {"code": "TooManyRequests", "message": "Too many"}


def one(sim, store, post, at=NOW, **change):
    return sim([oci_step(post=[post], **change), tick(at)], store=store)["results"][0]


def wait_of(result, at=NOW):
    return claim_of(result)["cooldownUntil"] - at


def test_matrix_03_alternating_500_429_preserves_backoff(sim):
    store, at, waits_on_429 = hunting(), NOW, []
    for i in range(6):
        post = {"outcome": "throttle"} if i % 2 == 0 else {"outcome": "capacity"}
        result = one(sim, store, post, at=at)
        if i % 2 == 0:
            waits_on_429.append(wait_of(result, at))
        store, at = result["store"], claim_of(result)["cooldownUntil"]
    assert waits_on_429 == [60_000, 120_000, 240_000]


def test_matrix_05_retry_after_http_date_and_above_15m(sim):
    future = datetime.fromtimestamp((NOW + 1800_000) / 1000, tz=timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT")
    assert wait_of(one(sim, hunting(), {"outcome": "throttle", "headers": {"retry-after": future}})) == 1_800_000


def test_matrix_06_http_403_stops_claimer(sim):
    result = one(sim, hunting(), {"outcome": "status", "status": 403, "headers": {"opc-request-id": "REQ-403"}, "body": {"code": "NotAuthorizedOrNotFound", "message": "Forbidden"}})
    [out] = messages(result)
    assert out["kind"] == "failure"
    assert claim_of(result)["phase"] == "STOPPED_CONFIG"
    assert claim_of(result)["counters"]["configErrors"] == 1


def test_matrix_09_cost_guard_transient_preserves_active_cooldown(sim):
    store = hunting(rateLimit={"consecutive429": 3, "backoffLevel": 3, "non429Streak": 0, "currentWaitSeconds": 240})
    out = sim([oci_step(script=[{"match": "GET /20160918/volumes", "status": 500, "body": {"code": "InternalError", "message": "oops"}}]), tick(NOW)], store=store)
    result = out["results"][0]
    assert not posts(out)
    assert claim_of(result)["phase"] == "HUNTING"
    assert wait_of(result) == 240_000


def test_matrix_10_network_timeout_before_response_marks_ambiguous(sim):
    # Round 1 recorded pendingLaunch; round 2 records the AMBIGUOUS phase (R-AMBIGUOUS).
    result = one(sim, hunting(), {"outcome": "timeout"})
    claim = claim_of(result)
    assert claim["phase"] == "AMBIGUOUS"
    assert claim["counters"]["timeouts"] == 1
    assert "claimedAt" not in claim or claim["claimedAt"] is None


def test_matrix_11_accepted_launch_lost_response_reconciles_without_duplicate_launch(sim):
    # Round 1 attributed any new A1 instance; round 2 finds it only by its claim tag (S4).
    steps = [oci_step(post=[{"outcome": "create-lost"}]), tick(NOW), tick(NOW + 2 * MINUTE),
             oci_step(setState={CLAIM: "RUNNING"}), tick(NOW + 4 * MINUTE)]
    out = sim(steps, store=hunting())
    tick1, tick2, tick3 = out["results"]
    assert claim_of(tick1)["phase"] == "AMBIGUOUS"
    assert [r["method"] for r in tick2["requests"]] == ["GET"]
    assert claim_of(tick2)["phase"] == "VERIFYING" and claim_of(tick2)["instanceId"] == "ocid1.instance.oc1..mock1"
    assert [r["method"] for r in tick3["requests"]] == ["GET"]
    assert [m["kind"] for m in messages(tick3)] == ["claim"]
    assert claim_of(tick3)["phase"] == "CLAIMED"
    assert len(posts(out)) == 1


def test_matrix_12_13_14_provisioning_to_running_lifecycle(sim):
    steps = [oci_step(post=[{"outcome": "create"}]), tick(NOW), tick(NOW + 2 * MINUTE), oci_step(setState={CLAIM: "RUNNING"}), tick(NOW + 4 * MINUTE)]
    out = sim(steps, store=hunting())
    tick1, tick2, tick3 = out["results"]
    assert claim_of(tick1)["phase"] == "VERIFYING" and not messages(tick1)
    assert [r["method"] for r in tick2["requests"]] == ["GET"] and claim_of(tick2)["phase"] == "VERIFYING"
    assert [m["kind"] for m in messages(tick3)] == ["claim"]
    assert claim_of(tick3)["instanceId"] == "ocid1.instance.oc1..mock1"
    assert claim_of(tick3)["counters"]["success"] == 1


def test_matrix_15_terminal_failure_alerts_and_resumes_hunt_with_a_new_token(sim):
    steps = [oci_step(post=[{"outcome": "create"}]), tick(NOW), oci_step(setState={CLAIM: "TERMINATED"}), tick(NOW + 2 * MINUTE)]
    result = sim(steps, store=hunting())["results"][-1]
    assert [m["kind"] for m in messages(result)] == ["alert"]
    claim = claim_of(result)
    assert claim["phase"] == "HUNTING" and claim["seq"] == 1 and claim["instanceId"] is None


def test_matrix_16_n8n_restart_during_cooldown_survives(sim):
    result = one(sim, hunting(), {"outcome": "throttle", "headers": {"retry-after": "300"}})
    persisted = json.loads(json.dumps(result["store"]))  # what the database holds across a restart
    out = sim([tick(NOW + 299_000), tick(NOW + 300_000)], store=persisted)
    assert out["results"][0]["requests"] == []
    assert out["results"][1]["requests"]


def test_matrix_17_overlapping_scheduler_executions_at_most_one_launch(sim):
    # Round 1 relied on an in-memory 15-minute hold, which overlapping executions never see (F5, F7). Round 2: both
    # runs read the same snapshot, so both send the same retry token, and OCI creates one instance.
    out = sim([oci_step(post=[{"outcome": "create"}, {"outcome": "create"}]), parallel(NOW, {}, {})], store=hunting())
    assert len(out["oci"]["instances"]) == 1
    assert len({p["token"] for p in out["oci"]["posts"]}) == 1


def test_matrix_18_daily_reset_preserves_lifetime_and_rate_limit(sim):
    result = one(sim, hunting(), {"outcome": "throttle", "headers": {"retry-after": "240"}})
    store = result["store"]
    store["claim"]["cooldownUntil"] = NOW + 48 * 60 * MINUTE  # the summary tick itself does not launch
    out = sim([tick(NOW + 24 * 60 * MINUTE)], store=store)
    claim = claim_of(out["results"][0])
    assert [m["kind"] for m in messages(out["results"][0])] == ["summary"]
    assert claim["counters"] == {}
    assert claim["rateLimit"]["consecutive429"] == 1
    assert claim["rateLimit"]["currentWaitSeconds"] == 240
    assert claim["lifetime"]["attempts"] == 1
    assert claim["lifetime"]["rateLimited"] == 1


# ---- Holdout Scenarios (H-1 to H-4) -----------------------------------------------------------

def test_holdout_h1_multipage_reconciliation(sim):
    # Round 1 took the new untagged instance on page 2 as its own; round 2 needs the claim tag (S4).
    store = hunting()
    store["claim"].update(phase="AMBIGUOUS", ambiguousSince=NOW, bodyHash=None)
    body_hash = sim([tick(NOW)], store=store)["results"][0]["outputs"]["Launch instance"][0]["json"]["bodyHash"]
    store["claim"]["bodyHash"] = body_hash
    other = a1(2, 12, state="RUNNING", id="ocid1.instance.oc1..other")
    untagged = a1(2, 12, state="PROVISIONING", id="ocid1.instance.oc1..untagged")
    mine = a1(2, 12, state="PROVISIONING", id="ocid1.instance.oc1..mine", tag=CLAIM)
    out = sim([oci_step(instances=[other, untagged, mine], pageSize=1), tick(NOW + MINUTE)], store=store)
    result = out["results"][0]
    assert all(r["method"] == "GET" for r in result["requests"])
    assert claim_of(result)["instanceId"] == "ocid1.instance.oc1..mine"


def test_holdout_h2_429_during_pending_instance_verification(sim):
    steps = [oci_step(post=[{"outcome": "create"}]), tick(NOW),
             oci_step(script=[{"match": "GET /20160918/instances", "status": 429, "headers": {"retry-after": "1800"}, "body": TOO_MANY}]),
             tick(NOW + 2 * MINUTE)]
    result = sim(steps, store=hunting())["results"][-1]
    assert claim_of(result)["phase"] == "VERIFYING"
    assert wait_of(result, NOW + 2 * MINUTE) == 1_800_000


def test_holdout_h3_daily_summary_during_active_backoff(sim):
    store = hunting(cooldownUntil=NOW + 480_000, summaryDay="2026-11-16", counters={"attempts": 10},
                    rateLimit={"consecutive429": 4, "backoffLevel": 4, "non429Streak": 0, "currentWaitSeconds": 480})
    out = sim([tick(NOW), tick(NOW + 60_000)], store=store)
    assert [m["kind"] for m in messages(out["results"][0])] == ["summary"]
    assert claim_of(out["results"][0])["rateLimit"]["consecutive429"] == 4
    assert out["results"][1]["requests"] == []


def test_holdout_h4_malformed_200_without_id_reconciles_safely(sim):
    result = one(sim, hunting(), {"outcome": "status", "status": 200, "body": {}})
    assert claim_of(result)["phase"] == "AMBIGUOUS"
    assert not messages(result)


def test_invalid_ocpus_refuses_fail_closed(sim):
    # Round 1 refused in the cost guard; round 2 stops on the invalid setting before any list (STOPPED_CONFIG).
    out = sim([tick(NOW)], store=hunting(), env={"HUNTER_OCI_A1_OCPUS": "-1"})
    assert [m["kind"] for m in messages(out["results"][0])] == ["failure"]
    assert claim_of(out["results"][0])["phase"] == "STOPPED_CONFIG"
    assert out["results"][0]["requests"] == []


def test_ambiguous_negative_reconcile_keeps_waiting(sim):
    # Round 1 dropped pendingLaunch after one empty list and hunted again. Round 2 (S3): an empty list is no proof.
    store = hunting()
    store["claim"].update(phase="AMBIGUOUS", ambiguousSince=NOW)
    store["claim"]["bodyHash"] = sim([tick(NOW)], store=store)["results"][0]["outputs"]["Launch instance"][0]["json"]["bodyHash"]
    out = sim([tick(NOW + 2 * MINUTE)], store=store)
    assert claim_of(out["results"][0])["phase"] == "AMBIGUOUS"
    assert not posts(out)


def test_verifying_instance_not_found_keeps_waiting_until_the_deadline(sim):
    # Round 1 dropped a pending instance missing from one list and alerted; round 2 (S3) waits for the deadline.
    accepted = sim([oci_step(post=[{"outcome": "create"}]), tick(NOW)], store=hunting())
    # A fresh mock OCI lists nothing: the accepted instance is missing from every later list.
    out = sim([tick(NOW + 4 * MINUTE), tick(NOW + 31 * MINUTE)], store=accepted["store"])
    assert claim_of(out["results"][0])["phase"] == "VERIFYING"
    assert claim_of(out["results"][1])["phase"] == "UNCERTAIN"


def test_read_response_handles_null_headers(sim):
    result = one(sim, hunting(), {"outcome": "throttle", "headers": None})
    assert claim_of(result)["rateLimit"]["consecutive429"] == 1
