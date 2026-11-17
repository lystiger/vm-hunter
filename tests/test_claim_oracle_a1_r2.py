"""Round-2 acceptance tests for claim-oracle-a1 (iterations/r2/PRETEST.md, AC1-AC18).

Every test runs whole executions through tests/claimer_sim.cjs: static data is a snapshot read when an execution
starts and written back whole when it ends (n8n 1.123.87, F5), and the mock OCI honours opc-retry-token (F1).
Test names start with the acceptance criterion they prove.
"""
import hashlib
import json
import re
import shutil
from datetime import datetime, timezone

import pytest

from claimer_harness import (
    AD, CLAIM, COMPARTMENT, ENV, FINGERPRINT, MINUTE, NOW, ROOT, TENANCY, USER, WEBHOOK, WORKFLOW,
    a1, all_messages, claim_of, edit, errors, hunting, messages, node_code, oci_step, parallel, posts, tick, volume,
)

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node on PATH")

HOUR = 60 * MINUTE
INIT = [tick(NOW)]  # the first tick only stores the claim; launches start on the next one


def token(claim_id, seq):
    return hashlib.sha256(f"{claim_id}:{seq}".encode()).hexdigest()


def failures(result):
    return [m for m in messages(result) if m["kind"] == "failure"]


def http_date(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT")


def ambiguous_store(since=NOW, seq=0, **fields):
    """A claim whose last POST got an ambiguous answer at `since`, with the body hash the current settings give."""
    store = hunting(seq=seq)
    store["claim"].update(phase="AMBIGUOUS", ambiguousSince=since, **fields)
    return store


def current_body_hash(sim):
    """The body hash Launch computes for the current settings: run one AMBIGUOUS tick and read it from its output."""
    out = sim([tick(NOW)], store=ambiguous_store(bodyHash="x"))
    return out["results"][0]["outputs"]["Launch instance"][0]["json"]["bodyHash"]


# ---- AC1: overlapping executions ----------------------------------------------------------------

@pytest.mark.parametrize("outcome", ["create", "create-lost", "capacity"])
def test_ac1_two_executions_from_one_snapshot_create_at_most_one_instance_with_one_token(sim, outcome):
    out = sim([oci_step(post=[{"outcome": outcome}, {"outcome": outcome}]), parallel(NOW, {}, {})], store=hunting())
    tokens = {p["token"] for p in out["oci"]["posts"]}
    assert len(out["oci"]["instances"]) <= 1
    assert tokens == {token(CLAIM, 0)}
    assert not errors(out)


def test_ac1_serialized_executions_never_post_twice_for_one_claim(sim):
    # With N8N_CONCURRENCY_PRODUCTION_LIMIT=1 the second run starts from the first run's saved state.
    steps = [oci_step(post=[{"outcome": "create"}]), tick(NOW), tick(NOW + 2 * MINUTE), tick(NOW + 4 * MINUTE)]
    out = sim(steps, store=hunting())
    assert len(posts(out)) == 1
    assert len(out["oci"]["instances"]) == 1
    assert claim_of(out["results"][-1])["phase"] == "VERIFYING"


# ---- AC2: known ambiguous answers ----------------------------------------------------------------

AMBIGUOUS = [
    {"outcome": "timeout"},
    {"outcome": "status", "status": 503, "body": {"code": "ServiceUnavailable", "message": "Try again."}},
    {"outcome": "status", "status": 502, "body": {}},
    {"outcome": "status", "status": 409, "body": {"code": "Conflict", "message": "Conflict."}},
    {"outcome": "status", "status": 200, "body": {}},
    {"outcome": "create-no-id"},
    {"outcome": "create-lost"},
    {"outcome": "create-status", "status": 503},
]


@pytest.mark.parametrize("answer", AMBIGUOUS, ids=lambda a: f"{a['outcome']}-{a.get('status', '')}")
def test_ac2_ambiguous_answer_never_posts_again_and_goes_uncertain_after_30_minutes(sim, answer):
    created = answer["outcome"].startswith("create")
    steps = [oci_step(post=[answer], createdHiddenLists=1000 if created else 0), tick(NOW)]
    steps += [tick(NOW + m * MINUTE) for m in range(2, 32, 2)]
    out = sim(steps, store=hunting())
    assert claim_of(out["results"][0])["phase"] == "AMBIGUOUS"
    assert len(posts(out)) == 1  # only the first POST, never another one, whatever token
    assert claim_of(out["results"][-1])["phase"] == "UNCERTAIN"
    stops = [m for m in all_messages(out) if m["kind"] == "failure"]
    assert len(stops) == 1 and "UNCERTAIN" in stops[0]["title"]
    assert "30 minutes" in stops[0]["body"]
    # Before the 30 minutes are up the claimer is still waiting, not stopped.
    assert claim_of(out["results"][-2])["phase"] == "AMBIGUOUS"


def test_ac2_ambiguous_then_tagged_instance_appears_goes_verifying_without_a_post(sim):
    steps = [oci_step(post=[{"outcome": "create-lost"}], createdHiddenLists=3), tick(NOW)]
    steps += [tick(NOW + m * 2 * MINUTE) for m in range(1, 6)]
    out = sim(steps, store=hunting())
    phases = [claim_of(r)["phase"] for r in out["results"]]
    assert phases[:4] == ["AMBIGUOUS"] * 4
    assert phases[4] == "VERIFYING"
    assert len(posts(out)) == 1
    assert claim_of(out["results"][-1])["instanceId"] == "ocid1.instance.oc1..mock1"


def test_ac2_ambiguous_with_list_failures_still_goes_uncertain_at_30_minutes(sim):
    steps = [oci_step(script=[{"match": "GET /20160918/instances", "status": 500, "body": {}}] * 20)]
    steps += [tick(NOW + m * 2 * MINUTE) for m in range(0, 17)]
    out = sim(steps, store=ambiguous_store(bodyHash=current_body_hash(sim)))
    assert not posts(out)
    assert claim_of(out["results"][-1])["phase"] == "UNCERTAIN"
    assert len([m for m in all_messages(out) if m["kind"] == "failure"]) == 1


# ---- AC3: delayed visibility -------------------------------------------------------------------

@pytest.mark.parametrize("k", [0, 1, 4])
def test_ac3_accepted_instance_hidden_for_k_lists_is_verified_once_visible_and_running(sim, k):
    steps = [oci_step(post=[{"outcome": "create"}], createdHiddenLists=k), tick(NOW)]
    steps += [tick(NOW + i * 2 * MINUTE) for i in range(1, k + 2)]
    steps += [oci_step(setState={CLAIM: "RUNNING"}), tick(NOW + (k + 3) * 2 * MINUTE)]
    out = sim(steps, store=hunting())
    phases = [claim_of(r)["phase"] for r in out["results"]]
    assert phases[:-1] == ["VERIFYING"] * (k + 2)
    assert phases[-1] == "CLAIMED"
    assert len(posts(out)) == 1
    claims = [m for m in all_messages(out) if m["kind"] == "claim"]
    assert len(claims) == 1 and "ocid1.instance.oc1..mock1" in claims[0]["body"]


# ---- AC4: attribution only by tag --------------------------------------------------------------

def test_ac4_untagged_and_foreign_tagged_instances_are_never_attributed(sim):
    others = [a1(1, 6, id="ocid1.instance.oc1..untagged"), a1(1, 6, id="ocid1.instance.oc1..other", tag="claim-b")]
    steps = [oci_step(instances=others, post=[{"outcome": "capacity"}]), tick(NOW)]
    out = sim(steps, store=hunting(), env={"HUNTER_OCI_A1_OCPUS": "2", "HUNTER_OCI_A1_MEMORY_GB": "12"})
    claim = claim_of(out["results"][-1])
    assert claim["phase"] == "HUNTING" and claim["seq"] == 1  # the POST went out: nothing was taken as ours
    assert len(posts(out)) == 1


def test_ac4_untagged_instances_count_toward_the_cost_guard(sim):
    others = [a1(2, 12, id="ocid1.instance.oc1..untagged"), a1(2, 12, id="ocid1.instance.oc1..other", tag="claim-b")]
    out = sim([oci_step(instances=others), tick(NOW)], store=hunting(), env={"HUNTER_OCI_A1_OCPUS": "1", "HUNTER_OCI_A1_MEMORY_GB": "6"})
    assert claim_of(out["results"][-1])["phase"] == "STOPPED_COST"
    assert not posts(out)
    assert "OCPUs would be 5, the limit is 4" in failures(out["results"][-1])[0]["body"]


@pytest.mark.parametrize("phase", ["AMBIGUOUS", "VERIFYING"])
def test_ac4_an_untagged_running_a1_never_completes_a_claim_in_flight(sim, phase):
    body_hash = current_body_hash(sim)
    store = ambiguous_store(bodyHash=body_hash)
    if phase == "VERIFYING":
        store["claim"].update(phase="VERIFYING", instanceId="ocid1.instance.oc1..mine", verifyDeadline=NOW + 30 * MINUTE)
    stranger = a1(4, 24, id="ocid1.instance.oc1..stranger")
    out = sim([oci_step(instances=[stranger]), tick(NOW + MINUTE), tick(NOW + 3 * MINUTE)], store=store)
    assert [claim_of(r)["phase"] for r in out["results"]] == [phase, phase]
    assert not [m for m in all_messages(out) if m["kind"] == "claim"]


# ---- AC5: crash after the POST, before the save --------------------------------------------------

def test_ac5_crash_after_post_then_visible_tagged_instance_goes_verifying_without_a_post(sim):
    steps = [oci_step(post=[{"outcome": "create"}]), tick(NOW, crashAfter="Launch instance"), tick(NOW + MINUTE)]
    out = sim(steps, store=hunting())
    assert out["results"][0]["crashed"] and not out["results"][0]["saved"]
    assert claim_of(out["results"][0])["phase"] == "HUNTING"  # nothing was saved
    assert len(posts(out)) == 1
    assert claim_of(out["results"][1])["phase"] == "VERIFYING"


def test_ac5_crash_after_post_then_hidden_instance_reposts_only_the_same_token(sim):
    steps = [oci_step(post=[{"outcome": "create"}], createdHiddenLists=5), tick(NOW, crashAfter="Launch instance"),
             tick(NOW + MINUTE), tick(NOW + 3 * MINUTE)]
    out = sim(steps, store=hunting())
    tokens = [p["token"] for p in out["oci"]["posts"]]
    assert tokens == [token(CLAIM, 0), token(CLAIM, 0)]
    assert len(out["oci"]["instances"]) == 1  # OCI replayed the first launch
    assert claim_of(out["results"][1])["phase"] == "VERIFYING"
    assert claim_of(out["results"][1])["instanceId"] == "ocid1.instance.oc1..mock1"


@pytest.mark.parametrize("node", ["Cost guard", "Launch instance", "Apply"])
def test_ac5_a_crash_anywhere_before_the_save_keeps_the_token(sim, node):
    steps = [oci_step(post=[{"outcome": "capacity"}]), tick(NOW, crashBefore=node), tick(NOW + MINUTE)]
    out = sim(steps, store=hunting(seq=7))
    assert claim_of(out["results"][0])["seq"] == 7
    assert {p["token"] for p in out["oci"]["posts"]} == {token(CLAIM, 7)}


# ---- AC6: the cost guard fails closed ------------------------------------------------------------

def list_failure(match, **response):
    return oci_step(script=[{"match": match, **response}])


@pytest.mark.parametrize("match", ["GET /20160918/instances", "GET /20160918/bootVolumes", "GET /20160918/volumes"])
@pytest.mark.parametrize("response", [{"throw": True}, {"status": 429, "body": {}}, {"status": 500, "body": {}}, {"status": 503, "body": {}}],
                         ids=["timeout", "429", "500", "503"])
def test_ac6_a_list_that_fails_for_a_passing_reason_skips_with_a_cooldown(sim, match, response):
    out = sim([list_failure(match, **response), tick(NOW), tick(NOW + 30_000)], store=hunting())
    claim = claim_of(out["results"][0])
    assert not posts(out)
    assert claim["phase"] == "HUNTING" and claim["cooldownUntil"] >= NOW + MINUTE
    assert out["results"][1]["requests"] == []  # the cooldown holds the next tick
    assert not all_messages(out)


@pytest.mark.parametrize("match", ["GET /20160918/instances", "GET /20160918/bootVolumes", "GET /20160918/volumes"])
@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_ac6_a_list_refused_for_configuration_stops_the_claimer(sim, match, status):
    out = sim([list_failure(match, status=status, body={"code": "NotAuthenticated", "message": "no"}), tick(NOW), tick(NOW + HOUR)],
              store=hunting())
    assert not posts(out)
    assert claim_of(out["results"][-1])["phase"] == "STOPPED_CONFIG"
    assert len([m for m in all_messages(out) if m["kind"] == "failure"]) == 1


INCOMPLETE = {
    "non-array body": {"status": 200, "body": {"items": []}},
    "unparsable body": {"status": 200, "body": "[{\"id\": "},
    "item without numbers": {"status": 200, "body": [{"id": "x", "lifecycleState": "RUNNING", "shape": "VM.Standard.A1.Flex", "shapeConfig": {}}]},
    "empty page that points to another": {"status": 200, "headers": {"opc-next-page": "p9"}, "body": []},
    "other status": {"status": 409, "body": {}},
}


@pytest.mark.parametrize("case", sorted(INCOMPLETE))
def test_ac6_a_malformed_or_short_instance_list_refuses_and_stops(sim, case):
    out = sim([list_failure("GET /20160918/instances", **INCOMPLETE[case]), tick(NOW)], store=hunting())
    assert not posts(out)
    assert claim_of(out["results"][0])["phase"] == "STOPPED_COST"
    assert failures(out["results"][0])[0]["title"] == "Cost guard refused the A1 launch"


@pytest.mark.parametrize("match", ["GET /20160918/bootVolumes", "GET /20160918/volumes"])
def test_ac6_a_malformed_volume_list_refuses_and_stops(sim, match):
    out = sim([list_failure(match, status=200, body=[{"lifecycleState": "AVAILABLE", "sizeInGBs": "fifty"}]), tick(NOW)], store=hunting())
    assert not posts(out)
    assert claim_of(out["results"][0])["phase"] == "STOPPED_COST"


def test_ac6_a_repeated_page_token_refuses(sim):
    loop = [{"match": "GET /20160918/instances", "status": 200, "headers": {"opc-next-page": "again"}, "body": [a1(0, 0, shape="VM.Standard.E2.1.Micro")]}] * 3
    out = sim([oci_step(script=loop), tick(NOW)], store=hunting())
    assert not posts(out)
    assert claim_of(out["results"][0])["phase"] == "STOPPED_COST"
    assert "short page" in failures(out["results"][0])[0]["body"]


def test_ac6_more_than_max_pages_refuses(sim):
    micro = [a1(0, 0, shape="VM.Standard.E2.1.Micro", id=f"ocid1.instance.oc1..m{i}") for i in range(101)]
    out = sim([oci_step(instances=micro, pageSize=1), tick(NOW)], store=hunting())
    assert not posts(out)
    assert "more than 100 pages" in failures(out["results"][0])[0]["body"]


def test_ac6_every_page_of_every_list_is_counted(sim):
    instances = [a1(1, 6, id=f"ocid1.instance.oc1..i{i}") for i in range(2)]
    out = sim([oci_step(instances=instances, bootVolumes=[volume(60)] * 2, blockVolumes=[volume(30)], pageSize=1), tick(NOW)],
              store=hunting(), env={"HUNTER_OCI_A1_OCPUS": "2", "HUNTER_OCI_A1_MEMORY_GB": "12"})
    targets = [r["target"] for r in out["results"][0]["requests"]]
    assert sum("page=p1" in t for t in targets) == 2  # instances and boot volumes had a second page
    assert len(posts(out)) == 1  # 4 OCPU, 24 GB, 150 + 50 GB storage: exactly at the limits


@pytest.mark.parametrize("boot, block, ok", [([100], [50], True), ([100], [51], False), ([160], [], False), ([], [160], False)])
def test_ac6_boot_and_block_volumes_count_toward_200_gb(sim, boot, block, ok):
    out = sim([oci_step(bootVolumes=[volume(s) for s in boot], blockVolumes=[volume(s) for s in block]), tick(NOW)], store=hunting())
    assert bool(posts(out)) is ok
    assert claim_of(out["results"][0])["phase"] == ("HUNTING" if ok else "STOPPED_COST")


@pytest.mark.parametrize("ocpus, memory", [("-1", "24"), ("abc", "24"), ("4", "0"), ("4", "x")])
def test_ac6_invalid_size_settings_stop_before_any_list(sim, ocpus, memory):
    out = sim([tick(NOW)], store=hunting(), env={"HUNTER_OCI_A1_OCPUS": ocpus, "HUNTER_OCI_A1_MEMORY_GB": memory})
    assert out["results"][0]["requests"] == []
    assert claim_of(out["results"][0])["phase"] == "STOPPED_CONFIG"
    assert len(failures(out["results"][0])) == 1


@pytest.mark.parametrize("ocpus, memory", [("5", "24"), ("4", "25")])
def test_ac6_a_request_over_the_free_limit_alone_refuses(sim, ocpus, memory):
    out = sim([tick(NOW)], store=hunting(), env={"HUNTER_OCI_A1_OCPUS": ocpus, "HUNTER_OCI_A1_MEMORY_GB": memory})
    assert not posts(out)
    assert claim_of(out["results"][0])["phase"] == "STOPPED_COST"


# ---- AC7: Retry-After and backoff ----------------------------------------------------------------

def throttled(headers):
    return oci_step(post=[{"outcome": "throttle", "headers": headers}])


@pytest.mark.parametrize("headers, wait", [
    ({"retry-after": "300"}, 300),
    ({"Retry-After": "1200"}, 1200),
    ({"RETRY-AFTER": "86400"}, 86400),
    ({"retry-after": http_date(NOW + 1800_000)}, 1800),
])
def test_ac7_valid_retry_after_is_honoured_and_persisted(sim, headers, wait):
    out = sim([throttled(headers), tick(NOW)], store=hunting())
    assert claim_of(out["results"][0])["cooldownUntil"] - NOW == wait * 1000


@pytest.mark.parametrize("value", ["abc", "-5", "0", "86401", http_date(NOW - 60_000), http_date(NOW + 25 * HOUR), "1.5"])
def test_ac7_invalid_past_or_too_long_retry_after_falls_back_to_backoff(sim, value):
    out = sim([throttled({"retry-after": value}), tick(NOW)], store=hunting())
    assert claim_of(out["results"][0])["cooldownUntil"] - NOW == 60_000


@pytest.mark.parametrize("random, wait", [(0, 60), (0.5, 75), (0.999999, 90)])
def test_ac7_backoff_has_jitter_and_stays_between_60_and_900_seconds(sim, random, wait):
    out = sim([throttled({}), tick(NOW, random=random)], store=hunting())
    assert claim_of(out["results"][0])["cooldownUntil"] - NOW == wait * 1000


def test_ac7_backoff_is_capped_at_900_seconds_even_with_jitter(sim):
    store = hunting(rateLimit={"consecutive429": 5, "backoffLevel": 5, "non429Streak": 0, "currentWaitSeconds": 900})
    out = sim([throttled({}), tick(NOW, random=0.99)], store=store)
    assert claim_of(out["results"][0])["cooldownUntil"] - NOW == 900_000


def test_ac7_restart_during_cooldown_keeps_waiting_until_cooldown_until(sim):
    out = sim([throttled({"retry-after": "600"}), tick(NOW)], store=hunting())
    saved = json.loads(json.dumps(out["store"]))  # what the database holds across a restart
    later = sim([tick(NOW + 599_000), tick(NOW + 600_000)], store=saved)
    assert later["results"][0]["requests"] == []
    assert later["results"][1]["requests"]


def test_ac7_a_wait_over_900_seconds_alerts_once_per_day(sim):
    steps = [throttled({"retry-after": "1800"}), tick(NOW), throttled({"retry-after": "1800"}), tick(NOW + 31 * MINUTE)]
    out = sim(steps, store=hunting())
    alerts = [m for m in all_messages(out) if m["kind"] == "alert"]
    assert len(alerts) == 1 and "1800s" in alerts[0]["body"]


def test_ac7_429_on_a_list_honours_retry_after_and_never_posts(sim):
    out = sim([list_failure("GET /20160918/volumes", status=429, headers={"Retry-After": "1200"}, body={}), tick(NOW)], store=hunting())
    assert not posts(out)
    assert claim_of(out["results"][0])["cooldownUntil"] - NOW == 1_200_000


# ---- AC8: only a verified RUNNING tagged instance is a claim --------------------------------------

def test_ac8_http_200_with_running_in_the_body_is_not_yet_claimed(sim):
    out = sim([oci_step(post=[{"outcome": "create"}], createdState="RUNNING", createdHiddenLists=1), tick(NOW), tick(NOW + 2 * MINUTE),
               tick(NOW + 4 * MINUTE)], store=hunting())
    phases = [claim_of(r)["phase"] for r in out["results"]]
    assert phases == ["VERIFYING", "VERIFYING", "CLAIMED"]
    assert not messages(out["results"][0])


@pytest.mark.parametrize("change", [{"shape": "VM.Standard.E4.Flex"}, {"shapeConfig": {"ocpus": 2.0, "memoryInGBs": 24.0}},
                                    {"shapeConfig": {"ocpus": 4.0, "memoryInGBs": 12.0}}])
def test_ac8_a_running_instance_that_differs_from_the_request_is_uncertain(sim, change):
    body_hash = current_body_hash(sim)
    store = ambiguous_store(bodyHash=body_hash)
    store["claim"].update(phase="VERIFYING", instanceId="ocid1.instance.oc1..mine", verifyDeadline=NOW + 30 * MINUTE)
    instance = {**a1(4, 24, tag=CLAIM, id="ocid1.instance.oc1..mine"), **change}
    out = sim([oci_step(instances=[instance]), tick(NOW)], store=store)
    assert claim_of(out["results"][0])["phase"] == "UNCERTAIN"
    assert not [m for m in all_messages(out) if m["kind"] == "claim"]


def test_ac8_two_live_tagged_instances_are_uncertain_not_claimed(sim):
    body_hash = current_body_hash(sim)
    store = ambiguous_store(bodyHash=body_hash)
    store["claim"].update(phase="VERIFYING", instanceId="ocid1.instance.oc1..one", verifyDeadline=NOW + 30 * MINUTE)
    two = [a1(4, 24, tag=CLAIM, id="ocid1.instance.oc1..one"), a1(4, 24, tag=CLAIM, id="ocid1.instance.oc1..two", state="PROVISIONING")]
    out = sim([oci_step(instances=two), tick(NOW)], store=store)
    assert claim_of(out["results"][0])["phase"] == "UNCERTAIN"


def test_ac8_hunting_with_two_live_tagged_instances_is_uncertain_without_a_post(sim):
    two = [a1(4, 24, tag=CLAIM, id="ocid1.instance.oc1..one"), a1(4, 24, tag=CLAIM, id="ocid1.instance.oc1..two")]
    out = sim([oci_step(instances=two), tick(NOW)], store=hunting())
    assert not posts(out)
    assert claim_of(out["results"][0])["phase"] == "UNCERTAIN"


def test_ac8_verification_that_never_reaches_running_goes_uncertain(sim):
    steps = [oci_step(post=[{"outcome": "create"}]), tick(NOW)] + [tick(NOW + m * MINUTE) for m in range(2, 32, 2)]
    out = sim(steps, store=hunting())
    assert claim_of(out["results"][-2])["phase"] == "VERIFYING"
    assert claim_of(out["results"][-1])["phase"] == "UNCERTAIN"
    assert len(posts(out)) == 1


@pytest.mark.parametrize("state", ["STOPPED", "STOPPING"])
def test_ac8_a_stopped_instance_before_running_is_uncertain(sim, state):
    out = sim([oci_step(post=[{"outcome": "create"}]), tick(NOW), oci_step(setState={CLAIM: state}), tick(NOW + 2 * MINUTE)], store=hunting())
    assert claim_of(out["results"][-1])["phase"] == "UNCERTAIN"


# ---- AC9: configuration answers and terminated instances -----------------------------------------

@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_ac9_a_configuration_answer_stops_with_one_alert_and_no_further_post(sim, status):
    answer = {"outcome": "status", "status": status, "headers": {"opc-request-id": f"REQ-{status}"}, "body": {"code": "LimitExceeded", "message": "no"}}
    steps = [oci_step(post=[answer]), tick(NOW)] + [tick(NOW + h * HOUR) for h in range(1, 4)]
    out = sim(steps, store=hunting())
    assert len(posts(out)) == 1
    assert claim_of(out["results"][-1])["phase"] == "STOPPED_CONFIG"
    stops = [m for m in all_messages(out) if m["kind"] == "failure"]
    assert len(stops) == 1 and stops[0]["title"] == f"A1 claim stopped: HTTP {status}"
    assert f"REQ-{status}" in stops[0]["body"]


def test_ac9_a_terminated_tagged_instance_alerts_and_hunts_with_a_new_token(sim):
    steps = [oci_step(post=[{"outcome": "create"}, {"outcome": "capacity"}]), tick(NOW), oci_step(setState={CLAIM: "TERMINATED"}),
             tick(NOW + 2 * MINUTE), tick(NOW + 4 * MINUTE)]
    out = sim(steps, store=hunting())
    assert claim_of(out["results"][1])["phase"] == "HUNTING"
    alerts = [m for m in messages(out["results"][1]) if m["kind"] == "alert"]
    assert len(alerts) == 1 and "TERMINATED" in alerts[0]["body"]
    assert [p["token"] for p in out["oci"]["posts"]] == [token(CLAIM, 0), token(CLAIM, 1)]


def test_ac9_a_terminated_instance_does_not_resume_an_uncertain_claimer(sim):
    store = hunting()
    store["claim"].update(phase="UNCERTAIN", uncertain={"reason": "test", "at": NOW}, instanceId="ocid1.instance.oc1..x")
    gone = a1(4, 24, tag=CLAIM, id="ocid1.instance.oc1..x", state="TERMINATED")
    out = sim([oci_step(instances=[gone]), tick(NOW), tick(NOW + 24 * HOUR)], store=store)
    assert all(claim_of(r)["phase"] == "UNCERTAIN" for r in out["results"])
    assert not posts(out)
    assert not [m for m in all_messages(out) if m["kind"] != "summary"]


def test_ac9_a_terminating_instance_is_waited_for_not_replaced(sim):
    out = sim([oci_step(post=[{"outcome": "create"}]), tick(NOW), oci_step(setState={CLAIM: "TERMINATING"}), tick(NOW + 2 * MINUTE)],
              store=hunting())
    assert claim_of(out["results"][-1])["phase"] == "VERIFYING"
    assert len(posts(out)) == 1


# ---- AC10: the transition table, and the manual clear --------------------------------------------

def apply_input(phase, **extra):
    context = {"action": "oci", "startedAt": NOW, "today": "2027-01-15", "claimId": CLAIM, "request": REQUEST_FOR_APPLY, "configProblems": [],
               "claim": {"phase": phase, "claimId": CLAIM, "seq": 0, "seqIssuedAt": NOW, "bodyHash": "h"}, "bodyHash": "h"}
    context.update(extra)
    return context


REQUEST_FOR_APPLY = {"shape": "VM.Standard.A1.Flex", "ocpus": 4, "memoryInGBs": 24, "bootVolumeSizeInGBs": 50, "displayName": "vm-hunter-a1"}


def test_ac10_transitions_live_in_one_table_in_the_apply_node():
    code = node_code("Apply")
    assert code.count("const TRANSITIONS = {") == 1
    others = [n["name"] for n in WORKFLOW["nodes"] if n["name"] != "Apply" and "TRANSITIONS" in n.get("parameters", {}).get("jsCode", "")]
    assert others == []


@pytest.mark.parametrize("event", ["running", "record", "new-claim", "tagged-one", "bogus"])
def test_ac10_an_illegal_transition_is_refused_with_uncertain_and_one_alert(run, event):
    # A launch answer the table does not allow after SUBMITTING, as a corrupted or replayed item would carry.
    context = apply_input("HUNTING", guard={"verdict": "clear", "tagged": []}, launch={"event": event, "seqUsed": 0, "status": 200})
    res = run(node_code("Apply"), input=context, static=hunting())
    claim = res["staticData"]["claim"]
    assert claim["phase"] == "UNCERTAIN"
    assert f"SUBMITTING --{event}-->" in claim["uncertain"]["reason"]
    assert [item["json"]["kind"] for item in res["result"]].count("failure") == 1


@pytest.mark.parametrize("phase", ["SUBMITTING", "ACCEPTED", "NONE", "hunting", ""])
def test_ac10_a_stored_phase_outside_the_saved_phases_is_illegal(sim, phase):
    store = hunting()
    store["claim"]["phase"] = phase
    out = sim([tick(NOW), tick(NOW + HOUR)], store=store)
    assert claim_of(out["results"][-1])["phase"] == "UNCERTAIN"
    assert not posts(out)
    assert len([m for m in all_messages(out) if m["kind"] == "failure"]) == 1


def test_ac10_uncertain_is_not_cleared_by_time_settings_claim_id_or_oci(sim):
    store = hunting()
    store["claim"].update(phase="UNCERTAIN", uncertain={"reason": "test", "at": NOW})
    steps = [tick(NOW), tick(NOW + 48 * HOUR), tick(NOW + 49 * HOUR, env={"HUNTER_OCI_A1_OCPUS": "2"}),
             tick(NOW + 50 * HOUR, env={"HUNTER_CLAIM_ID": "claim-b"}), tick(NOW + 51 * HOUR, env={"HUNTER_CLAIM_ID": None})]
    out = sim(steps, store=store)
    assert all(claim_of(r)["phase"] == "UNCERTAIN" for r in out["results"])
    assert not [r for result in out["results"] for r in result["requests"]]


def test_ac10_the_documented_manual_clear_resumes_hunting_with_a_precheck(sim):
    store = hunting()
    store["claim"].update(phase="UNCERTAIN", uncertain={"reason": "test", "at": NOW})
    cleared = json.loads(json.dumps(store))
    cleared["claim"]["phase"] = "HUNTING"  # the one edit docs/vm-setup.md asks for
    out = sim([tick(NOW), edit(cleared), tick(NOW + MINUTE)], store=store)
    assert out["results"][0]["requests"] == []
    assert [r["method"] for r in out["results"][1]["requests"]] == ["GET", "GET", "GET", "POST"]


def test_ac10_docs_explain_the_manual_clear():
    guide = (ROOT / "docs" / "vm-setup.md").read_text(encoding="utf-8")
    assert "Stops and UNCERTAIN" in guide
    assert '"phase": "HUNTING"' in guide
    assert "export:workflow --id=claimOracleA1" in guide and "import:workflow" in guide


# ---- AC11: one daily summary from the minute tick ------------------------------------------------

def test_ac11_the_summary_goes_out_once_when_the_date_changes(sim):
    day = 24 * HOUR
    steps = [tick(NOW), tick(NOW + day), tick(NOW + day + MINUTE), tick(NOW + day + 2 * HOUR), tick(NOW + 2 * day)]
    out = sim(steps, store=hunting(cooldownUntil=NOW + 10 * day))
    summaries = [[m["title"] for m in messages(r) if m["kind"] == "summary"] for r in out["results"]]
    assert summaries == [[], ["Claimer summary (2027-01-15)"], [], [], ["Claimer summary (2027-01-16)"]]


def test_ac11_the_summary_is_sent_in_every_phase(sim):
    store = hunting()
    store["claim"].update(phase="UNCERTAIN", uncertain={"reason": "x", "at": NOW})
    out = sim([tick(NOW + 24 * HOUR)], store=store)
    [summary] = [m for m in messages(out["results"][0]) if m["kind"] == "summary"]
    assert summary["body"].endswith("· uncertain")


def test_ac11_the_claimer_has_one_trigger_and_one_static_data_writer():
    triggers = [n["name"] for n in WORKFLOW["nodes"] if n["type"].endswith("Trigger")]
    assert triggers == ["Every minute"]
    readers = [n["name"] for n in WORKFLOW["nodes"] if "$getWorkflowStaticData" in n.get("parameters", {}).get("jsCode", "")]
    assert readers == ["Plan", "Apply"]
    assert "data.claim = claim" in node_code("Apply")
    assert not re.search(r"\.claim\s*=[^=]|staticData\.\w+\s*=[^=]", node_code("Plan"))
    assert "staticData" not in WORKFLOW


# ---- AC12: no secret leaves the claimer -----------------------------------------------------------

SECRETS = [TENANCY, USER, FINGERPRINT, WEBHOOK, COMPARTMENT, "BEGIN", "PRIVATE KEY"]


def test_ac12_no_secret_in_messages_node_outputs_or_static_data(sim):
    # A broad run: config error echoing OCIDs, ambiguous, verify, claim, cost refusal, summary.
    echo = {"outcome": "status", "status": 400, "body": {"code": "InvalidParameter", "message": f"bad compartmentId {COMPARTMENT} for {TENANCY} key {FINGERPRINT}"}}
    runs = [
        sim([oci_step(post=[echo]), tick(NOW)], store=hunting()),
        sim([oci_step(post=[{"outcome": "create-lost"}], createdHiddenLists=2), tick(NOW), tick(NOW + 2 * MINUTE), tick(NOW + 4 * MINUTE),
             oci_step(setState={CLAIM: "RUNNING"}), tick(NOW + 6 * MINUTE), tick(NOW + 26 * HOUR)], store=hunting()),
        sim([oci_step(instances=[a1(4, 24)]), tick(NOW)], store=hunting()),
        sim([oci_step(script=[{"match": "GET /20160918/instances", "throw": True}]), tick(NOW)], store=hunting()),
        sim([tick(NOW)], store=hunting(), env={"HUNTER_OCI_PRIVATE_KEY_PEM": None}),
    ]
    for out in runs:
        visible = json.dumps([{k: trace[k] for k in ("messages", "outputs", "error")} for result in out["results"]
                              for trace in result.get("parallel", [result])]) + json.dumps(out["store"])
        for secret in SECRETS:
            assert secret not in visible, secret
    assert any(m["kind"] == "failure" for m in all_messages(runs[0]))
    assert "<ocid>" in all_messages(runs[0])[0]["body"]


# ---- AC13: one execution at a time -------------------------------------------------------------

def test_ac13_docs_set_the_concurrency_limit_to_1():
    guide = (ROOT / "docs" / "vm-setup.md").read_text(encoding="utf-8")
    assert "N8N_CONCURRENCY_PRODUCTION_LIMIT=1" in guide
    assert "N8N_CONCURRENCY_PRODUCTION_LIMIT=" in (ROOT / ".env.example").read_text(encoding="utf-8")


@pytest.mark.parametrize("limit", [None, "", "-1", "2", "10"])
def test_ac13_the_claimer_refuses_to_post_unless_the_limit_is_1(sim, limit):
    out = sim([tick(NOW), tick(NOW + HOUR)], store=hunting(), env={"N8N_CONCURRENCY_PRODUCTION_LIMIT": limit})
    assert not [r for result in out["results"] for r in result["requests"]]  # stops before even listing
    assert claim_of(out["results"][-1])["phase"] == "STOPPED_CONFIG"
    stops = [m for m in all_messages(out) if m["kind"] == "failure"]
    assert len(stops) == 1 and "N8N_CONCURRENCY_PRODUCTION_LIMIT" in stops[0]["body"]


def test_ac13_launch_itself_refuses_when_the_limit_is_not_1(run):
    from claimer_harness import plan_context
    context = {**plan_context(), "guard": {"verdict": "clear", "tagged": []}}
    res = run(node_code("Launch instance"), input=context, env={"N8N_CONCURRENCY_PRODUCTION_LIMIT": "5"})
    assert res["requests"] == []
    assert first(res)["launch"]["event"] == "config-invalid"


def first(res):
    return res["result"][0]["json"]


# ---- AC16: manual and test runs never POST --------------------------------------------------------

@pytest.mark.parametrize("exec_mode, mode", [("test", "manual"), ("production", "manual"), ("production", "retry"), ("production", "cli"),
                                            ("production", "webhook"), ("production", None)])
def test_ac16_only_a_production_trigger_run_reaches_oci(sim, exec_mode, mode):
    out = sim([tick(NOW, execMode=exec_mode, mode=mode)], store=hunting())
    assert out["results"][0]["requests"] == []
    assert not out["results"][0]["saved"]


@pytest.mark.parametrize("exec_mode, mode", [("test", "manual"), ("production", "retry")])
def test_ac16_launch_itself_refuses_outside_a_production_trigger_run(run, exec_mode, mode):
    from claimer_harness import plan_context
    context = {**plan_context(), "guard": {"verdict": "clear", "tagged": []}}
    res = run(node_code("Launch instance"), input=context, exec_mode=exec_mode, mode=mode)
    assert res["requests"] == []
    assert first(res)["launch"]["event"] == "not-sent"


# ---- AC17: the claim id ------------------------------------------------------------------------

def test_ac17_a_missing_claim_id_stops_with_one_alert_and_no_post(sim):
    out = sim([tick(NOW), tick(NOW + MINUTE), tick(NOW + HOUR)], env={"HUNTER_CLAIM_ID": None})
    assert not [r for result in out["results"] for r in result["requests"]]
    assert claim_of(out["results"][-1])["phase"] == "STOPPED_CONFIG"
    stops = [m for m in all_messages(out) if m["kind"] == "failure"]
    assert len(stops) == 1 and "HUNTER_CLAIM_ID" in stops[0]["body"]


def test_ac17_a_claim_id_removed_while_hunting_stops(sim):
    out = sim([tick(NOW, env={"HUNTER_CLAIM_ID": "  "})], store=hunting())
    assert claim_of(out["results"][0])["phase"] == "STOPPED_CONFIG"
    assert not posts(out)


@pytest.mark.parametrize("phase", ["AMBIGUOUS", "VERIFYING"])
@pytest.mark.parametrize("new_id", ["claim-b", None])
def test_ac17_a_changed_claim_id_in_flight_is_uncertain_never_a_new_claim(sim, phase, new_id):
    store = ambiguous_store(bodyHash="h")
    if phase == "VERIFYING":
        store["claim"].update(phase="VERIFYING", instanceId="ocid1.instance.oc1..mine", verifyDeadline=NOW + 30 * MINUTE)
    out = sim([tick(NOW + MINUTE, env={"HUNTER_CLAIM_ID": new_id}), tick(NOW + HOUR, env={"HUNTER_CLAIM_ID": new_id})], store=store)
    assert claim_of(out["results"][-1])["phase"] == "UNCERTAIN"
    assert claim_of(out["results"][-1])["claimId"] == CLAIM
    assert not posts(out)
    assert len([m for m in all_messages(out) if m["kind"] == "failure"]) == 1


@pytest.mark.parametrize("phase", ["HUNTING", "CLAIMED", "STOPPED_COST", "STOPPED_CONFIG"])
def test_ac17_a_new_claim_id_outside_a_launch_starts_a_new_claim_with_new_tokens(sim, phase):
    store = hunting(seq=9)
    store["claim"]["phase"] = phase
    out = sim([tick(NOW, env={"HUNTER_CLAIM_ID": "claim-b"}), tick(NOW + MINUTE, env={"HUNTER_CLAIM_ID": "claim-b"})], store=store)
    claim = claim_of(out["results"][0])
    assert (claim["claimId"], claim["phase"], claim["seq"]) == ("claim-b", "HUNTING", 0)
    assert out["results"][0]["requests"] == []  # the new claim is saved before any POST
    assert [p["token"] for p in out["oci"]["posts"]] == [token("claim-b", 0)]
    assert [p["tag"] for p in out["oci"]["posts"]] == ["claim-b"]


# ---- AC18: the launch body may not change while a launch is in flight ------------------------------

@pytest.mark.parametrize("phase", ["AMBIGUOUS", "VERIFYING"])
@pytest.mark.parametrize("setting, value", [
    ("HUNTER_OCI_IMAGE_OCID", "ocid1.image.oc1..other"),
    ("HUNTER_OCI_A1_OCPUS", "2"),
    ("HUNTER_OCI_A1_MEMORY_GB", "12"),
    ("HUNTER_OCI_SUBNET_OCID", "ocid1.subnet.oc1..other"),
    ("HUNTER_OCI_AVAILABILITY_DOMAIN", "EXAMPLE-AD-2"),
    ("HUNTER_OCI_SSH_PUBLIC_KEY", "ssh-ed25519 AAAAOTHER"),
])
def test_ac18_a_changed_launch_body_in_flight_is_uncertain_without_a_post(sim, phase, setting, value):
    body_hash = current_body_hash(sim)
    store = ambiguous_store(bodyHash=body_hash)
    if phase == "VERIFYING":
        store["claim"].update(phase="VERIFYING", instanceId="ocid1.instance.oc1..mine", verifyDeadline=NOW + 30 * MINUTE)
    out = sim([tick(NOW + MINUTE), tick(NOW + 3 * MINUTE, env={setting: value}), tick(NOW + HOUR, env={setting: value})], store=store)
    assert claim_of(out["results"][0])["phase"] == phase  # same settings: still in flight
    assert claim_of(out["results"][1])["phase"] == "UNCERTAIN"
    assert not posts(out)
    assert len([m for m in all_messages(out) if m["kind"] == "failure"]) == 1


def test_ac18_after_a_manual_clear_a_changed_body_never_reuses_the_old_token(sim):
    store = ambiguous_store(bodyHash="old-body", seq=3)
    store["claim"].update(phase="HUNTING")  # cleared by hand after the old body went out with seq 3
    out = sim([oci_step(post=[{"outcome": "capacity"}]), tick(NOW)], store=store)
    assert [p["token"] for p in out["oci"]["posts"]] == [token(CLAIM, 4)]


def test_ac18_after_a_manual_clear_the_same_body_reuses_the_token(sim):
    body_hash = current_body_hash(sim)
    store = ambiguous_store(bodyHash=body_hash, seq=3)
    store["claim"].update(phase="HUNTING")
    out = sim([oci_step(post=[{"outcome": "capacity"}]), tick(NOW)], store=store)
    assert [p["token"] for p in out["oci"]["posts"]] == [token(CLAIM, 3)]


# ---- R-TTL and R-TAG ---------------------------------------------------------------------------------

def test_r_ttl_a_token_older_than_23_hours_is_replaced_only_after_a_clean_list(sim):
    store = hunting(seq=2, seqIssuedAt=NOW - 23 * HOUR)
    out = sim([oci_step(post=[{"outcome": "capacity"}]), tick(NOW)], store=store)
    assert [p["token"] for p in out["oci"]["posts"]] == [token(CLAIM, 3)]
    assert claim_of(out["results"][0])["seq"] == 4  # 3 was used and rejected


def test_r_ttl_a_tagged_instance_wins_over_a_fresh_token(sim):
    store = hunting(seq=2, seqIssuedAt=NOW - 23 * HOUR)
    out = sim([oci_step(instances=[a1(4, 24, tag=CLAIM, state="PROVISIONING")]), tick(NOW)], store=store)
    assert not posts(out)
    assert claim_of(out["results"][0])["phase"] == "VERIFYING"


def test_r_tag_every_post_carries_the_claim_tag_and_token(sim):
    out = sim([oci_step(post=[{"outcome": "capacity"}] * 3), tick(NOW), tick(NOW + 2 * MINUTE), tick(NOW + 4 * MINUTE)], store=hunting())
    sent = posts(out)
    assert len(sent) == 3
    for i, post in enumerate(sent):
        assert json.loads(post["body"])["freeformTags"] == {"vmhunter-claim": CLAIM}
        assert post["headers"]["opc-retry-token"] == token(CLAIM, i)
        assert re.fullmatch(r"[0-9a-f]{64}", post["headers"]["opc-retry-token"])


def test_legacy_round_1_state_is_uncertain_until_cleared(sim):
    out = sim([tick(NOW), tick(NOW + HOUR)], store={"claimed": {"id": "ocid1.instance.oc1..old"}, "nextAttemptAt": 0})
    assert claim_of(out["results"][-1])["phase"] == "UNCERTAIN"
    assert not posts(out)
    assert len([m for m in all_messages(out) if m["kind"] == "failure"]) == 1


def test_every_saved_static_data_holds_a_claim_phase_from_the_table(sim):
    out = sim([oci_step(post=[{"outcome": "capacity"}, {"outcome": "timeout"}]), tick(NOW), tick(NOW + 2 * MINUTE), tick(NOW + 4 * MINUTE)],
              store=hunting())
    for result in out["results"]:
        assert claim_of(result)["phase"] in {"HUNTING", "AMBIGUOUS", "VERIFYING", "CLAIMED", "UNCERTAIN", "STOPPED_CONFIG", "STOPPED_COST"}
