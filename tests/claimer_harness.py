"""Shared helpers for the claim-oracle-a1 tests.

Two ways to run the workflow's Code nodes under node, with no network:
- run_node: one node body on its own (the signer and list tests), with a recorded-route HTTP helper.
- simulate: whole executions through tests/claimer_sim.cjs, which follows the workflow's connections, keeps
  static data the way n8n does (snapshot at start, whole overwrite at end) and answers from a mock OCI.
"""
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures" / "oracle"
WORKFLOW_PATH = ROOT / "workflows" / "claim-oracle-a1.json"
WORKFLOW = json.loads(WORKFLOW_PATH.read_text(encoding="utf-8"))
SIM = ROOT / "tests" / "claimer_sim.cjs"

BASE = "https://iaas.oci.test"
HOST = "iaas.oci.test"
COMPARTMENT = "ocid1.compartment.oc1..example"
AD = "EXAMPLE-AD-1"
CLAIM = "claim-a"
NEXT_PAGE = "page-2-example"
NOW = 1_800_000_000_000  # fixed clock in milliseconds, so waits are exact
MINUTE = 60_000
TENANCY = "ocid1.tenancy.oc1..example"
USER = "ocid1.user.oc1..example"
FINGERPRINT = "aa:bb:cc:dd:ee:ff:00:11:22:33:44:55:66:77:88:99"
WEBHOOK = "https://discord.test/webhook/123456/fake-token-value"
ENV = {
    "HUNTER_OCI_API_BASE": BASE,
    "HUNTER_OCI_TENANCY_OCID": TENANCY,
    "HUNTER_OCI_USER_OCID": USER,
    "HUNTER_OCI_KEY_FINGERPRINT": FINGERPRINT,
    "HUNTER_OCI_COMPARTMENT_OCID": COMPARTMENT,
    "HUNTER_OCI_AVAILABILITY_DOMAIN": AD,
    "HUNTER_OCI_SUBNET_OCID": "ocid1.subnet.oc1..example",
    "HUNTER_OCI_IMAGE_OCID": "ocid1.image.oc1..example",
    "HUNTER_OCI_SSH_PUBLIC_KEY": "ssh-ed25519 AAAAEXAMPLE vm-hunter-test",
    "HUNTER_CLAIM_ID": CLAIM,
    "HUNTER_DISCORD_WEBHOOK_URL": WEBHOOK,
    "N8N_CONCURRENCY_PRODUCTION_LIMIT": "1",
    "GENERIC_TIMEZONE": "",
}
REQUEST = {"shape": "VM.Standard.A1.Flex", "ocpus": 4, "memoryInGBs": 24, "bootVolumeSizeInGBs": 50, "displayName": "vm-hunter-a1"}
LIST_INSTANCES = f"GET /20160918/instances?compartmentId={COMPARTMENT}"
LIST_BOOT = f"GET /20160918/bootVolumes?compartmentId={COMPARTMENT}&availabilityDomain={AD}"
LIST_BLOCK = f"GET /20160918/volumes?compartmentId={COMPARTMENT}"
LAUNCH = "POST /20160918/instances"

# Runs one Code node body (or a jitter expression) under node. Standard library only; no network.
RUNNER = r'''
const fs = require('fs');
const scenario = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
Date.now = () => scenario.now;
Math.random = () => scenario.random ?? 0;

async function main() {
  if (scenario.expression) {
    const results = scenario.expression.randoms.map((value) => {
      const fakeMath = Object.create(Math);
      fakeMath.random = () => value;
      return new Function('Math', `return ${scenario.expression.code};`)(fakeMath);
    });
    return { result: results };
  }
  const requests = [];
  const helpers = {
    httpRequest: async (options) => {
      const target = options.url.slice(scenario.env.HUNTER_OCI_API_BASE.length);
      requests.push({ method: options.method, target, headers: options.headers ?? {}, body: options.body ?? null });
      const route = scenario.routes[`${options.method} ${target}`];
      if (!route) throw Object.assign(new Error(`no recorded route for ${options.method} ${target}`), { code: 'ECONNREFUSED' });
      return { statusCode: route.status, headers: route.headers, body: route.body };
    },
  };
  const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
  const body = new AsyncFunction('$input', '$env', '$getWorkflowStaticData', 'require', '$execution', '$mode', scenario.code);
  const first = { json: scenario.input };
  const result = await body.call({ helpers }, { first: () => first, all: () => [first] }, scenario.env, () => scenario.staticData, require,
    { mode: scenario.execMode }, scenario.mode);
  return { result, staticData: scenario.staticData, requests };
}

main().then(
  (out) => process.stdout.write(JSON.stringify(out)),
  (error) => { process.stderr.write(String((error && error.stack) || error)); process.exit(1); },
);
'''


def node_code(name):
    """The jsCode of one Code node in the workflow."""
    for node in WORKFLOW["nodes"]:
        if node["name"] == name:
            return node["parameters"]["jsCode"]
    raise KeyError(name)


def node_parameter(name, key):
    for node in WORKFLOW["nodes"]:
        if node["name"] == name:
            return node["parameters"][key]
    raise KeyError(name)


def fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def page(items, next_page=""):
    """One list response: the array, plus opc-next-page when another page follows."""
    return {"status": 200, "headers": {"opc-next-page": next_page} if next_page else {}, "body": items}


def a1(ocpus, memory, state="RUNNING", shape="VM.Standard.A1.Flex", tag=None, id=None, ad=AD):
    """A listed instance. tag=None means untagged; tag='claim-a' carries vmhunter-claim=claim-a."""
    item = dict(fixture("list-instances.json")["body"][0])
    item.update(shape=shape, lifecycleState=state, shapeConfig={"ocpus": float(ocpus), "memoryInGBs": float(memory)}, availabilityDomain=ad)
    if tag is not None:
        item["freeformTags"] = {"vmhunter-claim": tag}
    if id is not None:
        item["id"] = id
    return item


def volume(size, state="AVAILABLE"):
    item = dict(fixture("list-boot-volumes.json")["body"][0])
    item.update(sizeInGBs=size, lifecycleState=state)
    return item


def guard_routes(instances=None, boot=None, block=None):
    return {
        LIST_INSTANCES: instances or page([]),
        LIST_BOOT: boot or page([]),
        LIST_BLOCK: block or page([]),
    }


def first_json(res):
    return res["result"][0]["json"]


def plan_context(claim=None, request=None, **extra):
    """The item Plan hands on, for running Cost guard or Launch instance on their own."""
    view = {"phase": "HUNTING", "claimId": CLAIM, "seq": 0, "seqIssuedAt": NOW, "bodyHash": None, **(claim or {})}
    return {"action": "oci", "startedAt": NOW, "today": "2027-01-15", "claimId": CLAIM, "request": request or REQUEST,
            "configProblems": [], "claim": view, **extra}


def run_node(tmp_path, scenario):
    runner = tmp_path / "runner.cjs"
    runner.write_text(RUNNER, encoding="utf-8")
    scenario_file = tmp_path / "scenario.json"
    scenario_file.write_text(json.dumps(scenario), encoding="utf-8")
    done = subprocess.run(["node", str(runner), str(scenario_file)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


# ---- whole executions -------------------------------------------------------------------------

def tick(at=NOW, random=0, **run):
    """One production execution at time `at`. run keys: env, mode, execMode, crashAfter, crashBefore."""
    return {"now": at, "random": random, "run": run}


def parallel(at=NOW, *runs, random=0):
    """Executions that start together from the same static data snapshot."""
    return {"now": at, "random": random, "parallel": list(runs) or [{}, {}]}


def oci_step(**change):
    """Change the mock OCI: instances (added), post/script (queued), setState {id|tag|'*': state}, createdHiddenLists, pageSize."""
    return {"oci": change}


def edit(store):
    """Replace the stored static data, as the owner does by export, edit and import (docs/vm-setup.md)."""
    return {"store": store}


def simulate(tmp_path, key, steps, *, store=None, oci=None, env=None, now=NOW):
    scenario = {
        "workflow": str(WORKFLOW_PATH),
        "env": {**ENV, "HUNTER_OCI_PRIVATE_KEY_PEM": key.read_text(encoding="utf-8"), **(env or {})},
        "store": store or {},
        "oci": oci or {},
        "now": now,
        "steps": steps,
    }
    scenario_file = tmp_path / "sim-scenario.json"
    scenario_file.write_text(json.dumps(scenario), encoding="utf-8")
    done = subprocess.run(["node", str(SIM), str(scenario_file)], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def claim_of(result):
    return result["store"].get("claim", {})


def posts(sim):
    return [r for result in sim["results"] for trace in result.get("parallel", [result]) for r in trace["requests"] if r["method"] == "POST"]


def messages(result):
    return [m for trace in result.get("parallel", [result]) for m in trace["messages"]]


def all_messages(sim):
    return [m for result in sim["results"] for m in messages(result)]


def errors(sim):
    return [trace["error"] for result in sim["results"] for trace in result.get("parallel", [result]) if trace["error"]]


def hunting(seq=0, **fields):
    """A stored claim in HUNTING for CLAIM, ready to talk to OCI at NOW."""
    return {"claim": {"claimId": CLAIM, "phase": "HUNTING", "seq": seq, "seqIssuedAt": NOW, "bodyHash": None, "ambiguousSince": None,
                      "instanceId": None, "verifyDeadline": None, "cooldownUntil": 0, "summaryDay": "2027-01-15",
                      "counters": {}, "lifetime": {}, "alerted": {}, **fields}}
