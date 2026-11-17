"""The claim-oracle-a1 workflow: signer, cost guard, response handling, waits and counters.

Round-1 tests, ported to the round-2 nodes (Plan, Cost guard, Launch instance, Apply). The jsCode of each Code
node is taken from workflows/claim-oracle-a1.json and run under node with fake-OCID fixtures, either one node on
its own (run) or as whole executions against a mock OCI (sim). No live call can happen: the HTTP helper only
answers recorded routes or the mock. Every changed round-1 expectation is listed in iterations/r2/EVIDENCE.md.
"""
import base64
import json
import re
import shutil
import subprocess

import pytest

from claimer_harness import (
    CLAIM, COMPARTMENT, HOST, LAUNCH, LIST_BLOCK, LIST_BOOT, LIST_INSTANCES, MINUTE, NEXT_PAGE, NOW, REQUEST, ROOT,
    a1, all_messages, claim_of, edit, fixture, guard_routes, hunting, messages, node_code, node_parameter, oci_step, page,
    plan_context, posts, run_node, tick, volume,
)

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None or shutil.which("openssl") is None,
    reason="needs node and openssl on PATH",
)
DAY = 24 * 60 * MINUTE


def first_json(res):
    return res["result"][0]["json"]


def openssl_digest_b64(tmp_path, data):
    message = tmp_path / "body.bin"
    message.write_bytes(data)
    raw = subprocess.run(["openssl", "dgst", "-sha256", "-binary", str(message)], capture_output=True, check=True).stdout
    return base64.b64encode(raw).decode()


def openssl_signature(tmp_path, key, signing_string):
    """RSA-SHA256 over the signing string, as openssl makes it: the reference the signer must match."""
    message = tmp_path / "signing-string.txt"
    message.write_bytes(signing_string.encode())
    raw = subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(key), str(message)], capture_output=True, check=True).stdout
    return base64.b64encode(raw).decode()


def signature_of(authorization):
    return re.search(r'signature="([^"]+)"', authorization).group(1)


def guard(run, routes, request=None, claim=None, env=None):
    """Run the cost guard on its own for a HUNTING claim, as Plan hands it on."""
    return first_json(run(node_code("Cost guard"), input=plan_context(claim=claim, request=request), routes=routes, env=env))["guard"]


def launch_answer(name):
    recorded = fixture(name)
    return {"outcome": "status", "status": recorded["status"], "headers": recorded["headers"], "body": recorded["body"]}


def respond(sim, store, name, at=NOW):
    """One whole tick whose launch gets the recorded answer `name`."""
    return sim([oci_step(post=[launch_answer(name)]), tick(at)], store=store)["results"][0]


def respond_raw(sim, store, status, headers, body, at=NOW):
    return sim([oci_step(post=[{"outcome": "status", "status": status, "headers": headers, "body": body}]), tick(at)], store=store)["results"][0]


def wait_of(result, at=NOW):
    return claim_of(result)["cooldownUntil"] - at


# ---- signer ---------------------------------------------------------------------------------

def test_launch_signature_matches_openssl(run, tmp_path, key):
    context = {**plan_context(), "guard": {"verdict": "clear", "tagged": []}}
    res = run(node_code("Launch instance"), input=context, routes={LAUNCH: fixture("launch-200-instance.json")})

    [sent] = res["requests"]
    headers, body = sent["headers"], sent["body"]
    assert sent["method"] == "POST" and sent["target"] == "/20160918/instances"
    assert headers["content-length"] == str(len(body.encode()))
    assert headers["x-content-sha256"] == openssl_digest_b64(tmp_path, body.encode())

    signing = "\n".join([
        "(request-target): post /20160918/instances",
        f"date: {headers['date']}",
        f"host: {HOST}",
        f"x-content-sha256: {headers['x-content-sha256']}",
        f"content-type: {headers['content-type']}",
        f"content-length: {headers['content-length']}",
    ])
    authorization = headers["authorization"]
    assert authorization.startswith(
        'Signature version="1",keyId="ocid1.tenancy.oc1..example/ocid1.user.oc1..example/aa:bb:cc:dd:ee:ff:00:11:22:33:44:55:66:77:88:99",'
        'algorithm="rsa-sha256",headers="(request-target) date host x-content-sha256 content-type content-length",signature="'
    )
    assert signature_of(authorization) == openssl_signature(tmp_path, key, signing)

    sent_body = json.loads(body)
    assert sent_body["shape"] == "VM.Standard.A1.Flex"
    assert sent_body["shapeConfig"] == {"ocpus": 4, "memoryInGBs": 24}
    assert sent_body["sourceDetails"] == {"sourceType": "image", "imageId": "ocid1.image.oc1..example", "bootVolumeSizeInGBs": 50}
    assert sent_body["createVnicDetails"] == {"subnetId": "ocid1.subnet.oc1..example", "assignPublicIp": True}
    assert sent_body["metadata"] == {"ssh_authorized_keys": "ssh-ed25519 AAAAEXAMPLE vm-hunter-test"}
    assert sent_body["freeformTags"] == {"vmhunter-claim": CLAIM}
    assert first_json(res)["launch"]["status"] == 200


# ---- cost guard -----------------------------------------------------------------------------

def test_guard_allows_an_empty_tenancy(run):
    result = guard(run, guard_routes())
    assert result["verdict"] == "clear"
    assert result["problems"] == []


def test_guard_refuses_ocpus_over_the_limit(sim):
    out = sim([oci_step(instances=fixture("list-instances.json")["body"], bootVolumes=fixture("list-boot-volumes.json")["body"],
                        blockVolumes=fixture("list-block-volumes.json")["body"]), tick(NOW)], store=hunting())
    [item] = [m for m in messages(out["results"][0]) if m["kind"] == "failure"]
    assert item["title"] == "Cost guard refused the A1 launch"
    assert "OCPUs would be 6, the limit is 4" in item["body"]
    assert "Existing: 2 OCPU, 12 GB memory, 97 GB storage." in item["body"]
    assert item["body"].endswith("The claimer has stopped.")


def test_guard_refusal_stops_the_claimer_and_counts_it(sim):
    out = sim([oci_step(instances=fixture("list-instances.json")["body"]), tick(NOW)], store=hunting())
    claim = claim_of(out["results"][0])
    assert claim["phase"] == "STOPPED_COST"
    assert claim["counters"]["costGuardRefusals"] == 1
    assert not posts(out)


def test_guard_counts_only_live_a1_instances(run):
    instances = page([a1(4, 24, state="TERMINATED"), a1(1, 1, shape="VM.Standard.E2.1.Micro")])
    assert guard(run, guard_routes(instances=instances))["verdict"] == "clear"


def test_guard_counts_a_terminating_instance_that_is_not_yet_terminated(run):
    # Only TERMINATED is excluded from instances; a TERMINATING instance still holds its OCPUs.
    result = guard(run, guard_routes(instances=page([a1(1, 6, state="TERMINATING")])))
    assert result["verdict"] == "cost-refused" and "OCPUs would be 5, the limit is 4" in result["problems"]


def test_guard_refuses_memory_over_the_limit(run):
    # Memory is checked on its own: a zero-OCPU instance lets the OCPU check pass.
    result = guard(run, guard_routes(instances=page([a1(0, 1)])))
    assert result["problems"] == ["memory would be 25 GB, the limit is 24 GB"]


def test_guard_storage_limit_is_inclusive_at_200_gb(run):
    assert guard(run, guard_routes(boot=page([volume(100)]), block=page([volume(50)])))["verdict"] == "clear"  # 100 + 50 + 50 = 200


def test_guard_refuses_storage_over_200_gb(run):
    result = guard(run, guard_routes(boot=page([volume(100)]), block=page([volume(60)])))
    assert result["problems"] == ["storage would be 210 GB, the limit is 200 GB"]


def test_guard_ignores_terminated_and_terminating_volumes(run):
    assert guard(run, guard_routes(boot=page([volume(500, state="TERMINATED")]), block=page([volume(400, state="TERMINATING")])))["verdict"] == "clear"


def test_guard_counts_every_instance_page(run):
    routes = guard_routes()
    routes[LIST_INSTANCES] = page([a1(1, 6)], next_page=NEXT_PAGE)
    routes[f"{LIST_INSTANCES}&page={NEXT_PAGE}"] = page([a1(2, 12)])
    res = run(node_code("Cost guard"), input=plan_context(), routes=routes)
    result = first_json(res)["guard"]
    assert "OCPUs would be 7, the limit is 4" in result["problems"]
    assert result["used"] == "Existing: 3 OCPU, 18 GB memory, 0 GB storage."
    assert f"/20160918/instances?compartmentId={COMPARTMENT}&page={NEXT_PAGE}" in [r["target"] for r in res["requests"]]


def test_guard_counts_every_volume_page(run):
    routes = guard_routes()
    routes[LIST_BOOT] = page([volume(100)], next_page=NEXT_PAGE)
    routes[f"{LIST_BOOT}&page={NEXT_PAGE}"] = page([volume(60)])
    assert guard(run, routes)["problems"] == ["storage would be 210 GB, the limit is 200 GB"]


@pytest.mark.parametrize("route, fixture_name, message", [
    (LIST_INSTANCES, "launch-404-not-found.json", "/20160918/instances returned HTTP 404"),
    (LIST_BOOT, "launch-401-not-authenticated.json", "/20160918/bootVolumes returned HTTP 401"),
    (LIST_BLOCK, "launch-404-not-found.json", "/20160918/volumes returned HTTP 404"),
])
def test_guard_refuses_when_any_list_fails(run, sim, route, fixture_name, message):
    routes = guard_routes()
    recorded = fixture(fixture_name)
    routes[route] = {"status": recorded["status"], "headers": recorded["headers"], "body": recorded["body"]}
    result = guard(run, routes)
    assert result["verdict"] == "list-failed" and result["listError"]["kind"] == "config"
    assert result["listError"]["text"] == message
    out = sim([oci_step(script=[{"match": route, "status": recorded["status"], "body": recorded["body"]}]), tick(NOW)], store=hunting())
    [item] = [m for m in messages(out["results"][0]) if m["kind"] == "failure"]
    assert f"Could not list existing resources: {message}" in item["body"]
    assert claim_of(out["results"][0])["phase"] == "STOPPED_CONFIG"
    assert not posts(out)


@pytest.mark.parametrize("route, response", [
    (LIST_INSTANCES, {"throw": True}),  # no answer at all, like connect ETIMEDOUT
    (LIST_BOOT, {"status": 500, "body": {"code": "InternalError", "message": "Internal error."}}),
    (LIST_BLOCK, {"status": 429, "body": {"code": "TooManyRequests", "message": "Too many requests for the user"}}),
])
def test_guard_skips_the_attempt_when_a_list_fails_for_a_passing_reason(sim, route, response):
    out = sim([oci_step(script=[{"match": route, **response}]), tick(NOW)], store=hunting())
    result = out["results"][0]
    assert not posts(out) and not messages(result)
    claim = claim_of(result)
    assert claim["phase"] == "HUNTING"
    assert wait_of(result) == 60_000
    assert claim["counters"].get("errors", 0) + claim["counters"].get("rateLimited", 0) == 1
    assert claim["counters"]["costGuardChecks"] == 1


def test_guard_list_requests_are_signed_like_openssl(run, tmp_path, key):
    res = run(node_code("Cost guard"), input=plan_context(), routes=guard_routes())
    get = res["requests"][0]
    assert get["method"] == "GET" and get["target"] == f"/20160918/instances?compartmentId={COMPARTMENT}"
    signing = "\n".join([
        f"(request-target): get {get['target']}",
        f"date: {get['headers']['date']}",
        f"host: {HOST}",
    ])
    assert get["headers"]["authorization"].startswith('Signature version="1",keyId="ocid1.tenancy.oc1..example/')
    assert signature_of(get["headers"]["authorization"]) == openssl_signature(tmp_path, key, signing)


# ---- response handling: one test per row of the provider-oracle table -------------------------

def test_claimed_row_records_the_claim(sim):
    accepted = respond(sim, hunting(), "launch-200-instance.json")
    claim = claim_of(accepted)
    assert claim["phase"] == "VERIFYING"
    assert claim["instanceId"] == "ocid1.instance.oc1..example"
    assert not messages(accepted)
    assert claim["counters"] == {"costGuardChecks": 1, "attempts": 1, "responsesReceived": 1, "acceptedLaunches": 1}

    # Verified RUNNING through a read-only list: only an instance tagged with this claim counts.
    running = a1(4, 24, state="RUNNING", tag=CLAIM)
    out = sim([oci_step(instances=[running]), tick(NOW + 2 * MINUTE)], store=accepted["store"])
    verify = out["results"][0]
    assert [r["method"] for r in verify["requests"]] == ["GET"]
    [item] = messages(verify)
    assert item["kind"] == "claim"
    assert item["title"] == "A1 VM created: vm-hunter-a1-existing"
    assert "Instance ocid1.instance.oc1..example" in item["body"]
    assert claim_of(verify)["phase"] == "CLAIMED"


def test_out_of_capacity_row_waits_and_keeps_trying(sim):
    result = respond(sim, hunting(), "launch-500-out-of-capacity.json")
    assert not messages(result)
    claim = claim_of(result)
    assert claim["phase"] == "HUNTING" and claim["seq"] == 1
    assert claim["counters"] == {"costGuardChecks": 1, "attempts": 1, "responsesReceived": 1, "outOfCapacity": 1}


def test_throttled_row_doubles_the_wait(sim):
    result = respond(sim, hunting(), "launch-429-throttled.json")
    assert not messages(result)
    claim = claim_of(result)
    assert claim["counters"] == {"costGuardChecks": 1, "attempts": 1, "responsesReceived": 1, "rateLimited": 1}
    assert claim["rateLimit"]["consecutive429"] == 1


@pytest.mark.parametrize("name, status, code", [
    ("launch-401-not-authenticated.json", 401, "NotAuthenticated"),
    ("launch-400-invalid-parameter.json", 400, "InvalidParameter"),
    ("launch-404-not-found.json", 404, "NotAuthorizedOrNotFound"),
])
def test_configuration_rows_stop_the_claimer(sim, name, status, code):
    result = respond(sim, hunting(), name)
    [out] = messages(result)
    assert out["kind"] == "failure"
    assert out["title"] == f"A1 claim stopped: HTTP {status}"
    assert f"{code}:" in out["body"]
    assert f"Request id: EXAMPLE-REQUEST-ID-{status}" in out["body"]
    claim = claim_of(result)
    assert claim["phase"] == "STOPPED_CONFIG"
    assert claim["counters"] == {"costGuardChecks": 1, "attempts": 1, "responsesReceived": 1, "configErrors": 1}


def test_other_status_is_ambiguous_and_does_not_stop(sim):
    # Round 1 counted a 503 as an error and launched again; round 2 (R-AMBIGUOUS) treats it as a launch that may exist.
    result = respond_raw(sim, hunting(), 503, {"opc-request-id": "EXAMPLE-REQUEST-ID-503"}, {"code": "ServiceUnavailable", "message": "Try again."})
    assert not messages(result)
    claim = claim_of(result)
    assert claim["phase"] == "AMBIGUOUS"
    assert claim["counters"] == {"costGuardChecks": 1, "attempts": 1, "responsesReceived": 1, "ambiguous": 1, "errors": 1}


# ---- waits and jitter -------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["launch-200-instance.json", "launch-500-out-of-capacity.json"])
def test_every_attempt_waits_at_least_60_seconds(sim, name):
    assert wait_of(respond(sim, hunting(), name)) == 60_000


def test_jitter_is_between_zero_and_thirty_seconds(tmp_path):
    amount = node_parameter("Jitter", "amount")  # "={{ Math.floor(Math.random() * 31) }}"
    expression = re.search(r"\{\{\s*(.+?)\s*\}\}", amount).group(1)
    assert node_parameter("Jitter", "unit") == "seconds"
    res = run_node(tmp_path, {"expression": {"code": expression, "randoms": [0, 0.5, 0.999999]}})
    assert res["result"] == [0, 15, 30]


def throttled_ticks(sim, store, count, retry_after=None):
    """`count` launches in a row that each get HTTP 429, every one as soon as the cooldown allows."""
    headers = {"retry-after": retry_after} if retry_after else {}
    waits, at = [], NOW
    for _ in range(count):
        result = sim([oci_step(post=[{"outcome": "throttle", "headers": headers}]), tick(at)], store=store)["results"][0]
        waits.append(wait_of(result, at))
        store, at = result["store"], claim_of(result)["cooldownUntil"]
    return waits, store


def test_429_doubles_from_60_seconds_and_caps_at_15_minutes(sim):
    waits, _ = throttled_ticks(sim, hunting(), 6)
    assert waits == [60_000, 120_000, 240_000, 480_000, 900_000, 900_000]


def test_429_reaching_the_cap_alerts_once_per_day(sim):
    store = hunting(rateLimit={"consecutive429": 4, "backoffLevel": 4, "non429Streak": 0, "currentWaitSeconds": 480})
    first = sim([oci_step(post=[{"outcome": "throttle"}]), tick(NOW)], store=store)["results"][0]
    assert [m["kind"] for m in messages(first)] == ["alert"]
    assert claim_of(first)["alerted"]["longWait"]
    again = sim([oci_step(post=[{"outcome": "throttle"}]), tick(NOW + 15 * MINUTE)], store=first["store"])["results"][0]
    assert messages(again) == []


def test_retry_after_is_honoured_even_above_15_minutes(sim):
    assert wait_of(respond_raw(sim, hunting(), 429, {"retry-after": "300"}, {"code": "TooManyRequests", "message": "Too many"})) == 300_000
    assert wait_of(respond_raw(sim, hunting(), 429, {"retry-after": "1200"}, {"code": "TooManyRequests", "message": "Too many"})) == 1_200_000


def test_alternating_500_429_preserves_backoff_protection(sim):
    first = respond_raw(sim, hunting(), 429, {}, {"code": "TooManyRequests", "message": "Too many"})
    second = respond(sim, first["store"], "launch-500-out-of-capacity.json", at=NOW + 2 * MINUTE)
    third = respond_raw(sim, second["store"], 429, {}, {"code": "TooManyRequests", "message": "Too many"}, at=NOW + 4 * MINUTE)
    assert wait_of(third, NOW + 4 * MINUTE) == 120_000


# ---- stop after success, due checks and counters ---------------------------------------------

def test_due_only_once_the_wait_has_passed(sim):
    out = sim([tick(NOW + 59_999), tick(NOW + 60_000)], store=hunting(cooldownUntil=NOW + 60_000))
    assert out["results"][0]["requests"] == []
    assert out["results"][1]["requests"]


def test_a_claim_stops_the_claimer(sim):
    store = hunting()
    store["claim"].update(phase="CLAIMED", instanceId="ocid1.instance.oc1..example")
    out = sim([tick(NOW + DAY)], store=store)
    assert out["results"][0]["requests"] == []


def test_a_configuration_error_stops_the_claimer(sim):
    stopped = respond(sim, hunting(), "launch-401-not-authenticated.json")
    out = sim([tick(NOW + DAY)], store=stopped["store"])
    assert out["results"][0]["requests"] == []


def test_changed_settings_do_not_start_a_stopped_claimer(sim):
    # Round 1 lifted a stop when the settings changed; round 2 stops stay until a manual clear or a new HUNTER_CLAIM_ID.
    stopped = respond(sim, hunting(), "launch-401-not-authenticated.json")
    out = sim([tick(NOW + DAY, env={"HUNTER_OCI_A1_OCPUS": "2"})], store=stopped["store"])
    assert out["results"][0]["requests"] == []
    assert claim_of(out["results"][0])["phase"] == "STOPPED_CONFIG"


def test_a_stop_is_lifted_by_the_manual_clear(sim):
    stopped = respond(sim, hunting(), "launch-401-not-authenticated.json")
    cleared = json.loads(json.dumps(stopped["store"]))
    cleared["claim"]["phase"] = "HUNTING"
    out = sim([edit(cleared), tick(NOW + DAY)], store=stopped["store"])
    assert posts(out)


def test_a_stop_from_round_1_static_data_needs_the_manual_clear(sim):
    # Round 1 lifted an old stop by itself; round 2 sees round-1 state and stops UNCERTAIN (no claim id in it).
    out = sim([tick(NOW), tick(NOW + DAY)], store={"stopped": True})
    assert claim_of(out["results"][-1])["phase"] == "UNCERTAIN"
    assert not posts(out)


def test_a_claim_is_never_lifted_by_changed_settings(sim):
    store = hunting()
    store["claim"].update(phase="CLAIMED")
    out = sim([tick(NOW + MINUTE, env={"HUNTER_OCI_A1_OCPUS": "2"})], store=store)
    assert out["results"][0]["requests"] == []
    assert claim_of(out["results"][0])["phase"] == "CLAIMED"


def test_the_requested_size_comes_from_the_environment(sim):
    out = sim([oci_step(post=[{"outcome": "capacity"}]), tick(NOW)], store=hunting(), env={"HUNTER_OCI_A1_OCPUS": "2", "HUNTER_OCI_A1_MEMORY_GB": "12"})
    assert json.loads(posts(out)[0]["body"])["shapeConfig"] == {"ocpus": 2, "memoryInGBs": 12}


def test_out_of_capacity_keeps_the_claimer_due(sim):
    result = respond(sim, hunting(), "launch-500-out-of-capacity.json")
    out = sim([tick(NOW + 60_000)], store=result["store"])
    assert posts(out)


def test_counters_count_each_outcome_across_attempts(sim):
    # Round 1 also sent a 503 here; it is now ambiguous and ends the launches, so it is left out.
    store, at = hunting(), NOW
    for name in ["launch-500-out-of-capacity.json", "launch-429-throttled.json", "launch-500-out-of-capacity.json", "launch-200-instance.json"]:
        result = respond(sim, store, name, at=at)
        store, at = result["store"], claim_of(result)["cooldownUntil"]
    assert store["claim"]["counters"] == {
        "costGuardChecks": 4, "attempts": 4, "responsesReceived": 4, "outOfCapacity": 2, "rateLimited": 1, "acceptedLaunches": 1,
    }


def test_shape_summary_reports_and_resets_the_counters(sim):
    store = hunting(summaryDay="2026-10-23", counters={"attempts": 5, "outOfCapacity": 2, "rateLimited": 1, "errors": 1, "success": 1},
                    alerted={"longWait": "2026-10-23"})
    store["claim"].update(phase="CLAIMED")
    out = sim([tick(NOW)], store=store)
    [summary] = messages(out["results"][0])
    assert summary["kind"] == "summary"
    assert summary["title"] == "Claimer summary (2026-10-23)"
    assert summary["body"] == "Claimer · 5 attempts · 2 out of capacity · 1 rate limited · 1 errors · 0 cost guard refusals · claimed"
    claim = claim_of(out["results"][0])
    assert claim["counters"] == {}
    assert claim["alerted"] == {"longWait": "2026-10-23"}
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", claim["summaryDay"])


def test_code_nodes_do_not_use_the_url_global():
    # The n8n Code node sandbox (1.123.87) has no URL global; `new URL(...)` fails there with
    # "URL is not defined" although it works under plain node in these tests.
    for path in sorted((ROOT / "workflows").glob("*.json")):
        workflow = json.loads(path.read_text(encoding="utf-8"))
        for node in workflow["nodes"]:
            assert "new URL(" not in node.get("parameters", {}).get("jsCode", ""), (path.name, node["name"])
