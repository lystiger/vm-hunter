'use strict';
// Runs workflows/claim-oracle-a1.json the way n8n 1.123.87 runs it, against a mock OCI, with no network.
//
// Static data follows n8n (iterations/r2/runs/codex-pretest-n8n.md, rows 1-2): an execution reads a copy of the
// stored object taken when it starts, and replaces the stored object whole when it ends, only if it changed and
// only if it did not crash. Two executions started together therefore both read the same snapshot, and the one
// that ends last wins. Only the Apply node may write: every other node gets a read-only view, and a write throws.
//
// The mock OCI keeps instances, boot and block volumes, pages its lists, hides new instances for a number of
// lists (eventual consistency), and honours opc-retry-token: a POST with a token that already created an
// instance returns that instance and creates nothing (F1); the same token with a different body answers 409.
//
// Usage: node claimer_sim.cjs scenario.json  ->  JSON on stdout. See tests/claimer_harness.py.
const fs = require('fs');
const crypto = require('crypto');

const scenario = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const workflow = JSON.parse(fs.readFileSync(scenario.workflow, 'utf8'));
const nodes = Object.fromEntries(workflow.nodes.map((node) => [node.name, node]));
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
const clone = (value) => (value === undefined ? undefined : JSON.parse(JSON.stringify(value)));
const sha256 = (text) => crypto.createHash('sha256').update(text).digest('hex');

let clock = scenario.now;
let random = 0;
Date.now = () => clock;
Math.random = () => random;

let store = clone(scenario.store ?? {});
const oci = {
  instances: [], bootVolumes: [], blockVolumes: [], pageSize: 50, createdHiddenLists: 0, createdState: 'PROVISIONING',
  post: [], script: [], tokens: {}, posts: [], created: 0, lists: 0,
};
mutateOci(scenario.oci ?? {});

function mutateOci(change) {
  for (const key of ['pageSize', 'createdHiddenLists', 'createdState']) if (key in change) oci[key] = change[key];
  for (const key of ['bootVolumes', 'blockVolumes']) if (key in change) oci[key] = clone(change[key]);
  if (change.instances) oci.instances.push(...clone(change.instances));
  if (change.post) oci.post.push(...clone(change.post));
  if (change.script) oci.script.push(...clone(change.script));
  for (const [selector, state] of Object.entries(change.setState ?? {})) {
    for (const instance of oci.instances) {
      if (selector === '*' || instance.id === selector || instance.freeformTags?.['vmhunter-claim'] === selector) instance.lifecycleState = state;
    }
  }
}

function view(instance) {
  const { hiddenLists, ...rest } = instance;
  return clone(rest);
}

function timeout() {
  return Object.assign(new Error('timeout of 30000ms exceeded'), { code: 'ECONNABORTED' });
}

function header(headers, name) {
  for (const [key, value] of Object.entries(headers ?? {})) if (key.toLowerCase() === name) return value;
  return undefined;
}

// A scripted answer for the next request whose "METHOD /path" starts with match; it is used once.
function scripted(method, target) {
  const index = oci.script.findIndex((entry) => `${method} ${target}`.startsWith(entry.match));
  if (index < 0) return null;
  const [entry] = oci.script.splice(index, 1);
  if (entry.throw) throw timeout();
  return { statusCode: entry.status ?? 200, headers: entry.headers ?? {}, body: entry.body };
}

function listPage(items, target) {
  const page = Number((target.match(/[?&]page=p(\d+)/) ?? [0, 0])[1]);
  const slice = items.slice(page * oci.pageSize, (page + 1) * oci.pageSize);
  const more = (page + 1) * oci.pageSize < items.length;
  return { statusCode: 200, headers: more ? { 'opc-next-page': `p${page + 1}` } : {}, body: slice };
}

function listInstances(target) {
  const first = !/[?&]page=/.test(target);
  if (first) {
    oci.lists += 1;
    oci.visible = oci.instances.filter((i) => !(i.hiddenLists > 0)).map(view);
    for (const instance of oci.instances) if (instance.hiddenLists > 0) instance.hiddenLists -= 1;
  }
  return listPage(oci.visible, target);
}

function launch(options) {
  const token = header(options.headers, 'opc-retry-token');
  const bodyHash = sha256(options.body);
  const body = JSON.parse(options.body);
  oci.posts.push({ token, tag: body.freeformTags?.['vmhunter-claim'] ?? null, bodyHash, at: clock });
  const known = token && oci.tokens[token];
  if (known) {
    if (known.bodyHash !== bodyHash) return { statusCode: 409, headers: {}, body: { code: 'Conflict', message: 'The retry token was used with a different request.' } };
    return { statusCode: 200, headers: { 'opc-request-id': 'MOCK-REPLAY' }, body: view(oci.instances.find((i) => i.id === known.instanceId)) };
  }
  const step = oci.post.shift() ?? { outcome: 'capacity' };
  const create = () => {
    oci.created += 1;
    const instance = {
      id: `ocid1.instance.oc1..mock${oci.created}`, displayName: body.displayName, compartmentId: body.compartmentId,
      availabilityDomain: body.availabilityDomain, shape: body.shape, shapeConfig: clone(body.shapeConfig),
      lifecycleState: oci.createdState, freeformTags: clone(body.freeformTags ?? {}), timeCreated: new Date(clock).toISOString(),
      hiddenLists: oci.createdHiddenLists,
    };
    oci.instances.push(instance);
    if (token) oci.tokens[token] = { instanceId: instance.id, bodyHash };
    return instance;
  };
  switch (step.outcome) {
    case 'capacity': return { statusCode: 500, headers: { 'opc-request-id': 'MOCK-500' }, body: { code: 'InternalError', message: 'Out of host capacity.' } };
    case 'throttle': return { statusCode: 429, headers: step.headers ?? {}, body: { code: 'TooManyRequests', message: 'Too many requests for the user' } };
    case 'status': return { statusCode: step.status, headers: step.headers ?? {}, body: step.body ?? {} };
    case 'timeout': throw timeout();
    case 'create': return { statusCode: 200, headers: { 'opc-request-id': 'MOCK-200' }, body: view(create()) };
    case 'create-lost': create(); throw timeout();
    case 'create-no-id': create(); return { statusCode: 200, headers: {}, body: {} };
    case 'create-status': create(); return { statusCode: step.status, headers: {}, body: step.body ?? {} };
    default: throw new Error(`unknown POST outcome ${step.outcome}`);
  }
}

async function httpRequest(options, env, trace) {
  const base = env.HUNTER_OCI_API_BASE;
  if (!options.url.startsWith(base)) throw new Error(`request outside the mock OCI: ${options.method}`);
  const target = options.url.slice(base.length);
  trace.requests.push({ method: options.method, target, headers: clone(options.headers ?? {}), body: options.body ?? null });
  await Promise.resolve(); // let a parallel execution run between requests
  const answer = scripted(options.method, target);
  if (answer) return answer;
  const path = target.split('?')[0];
  if (options.method === 'POST' && path === '/20160918/instances') return launch(options);
  if (options.method === 'GET' && path === '/20160918/instances') return listInstances(target);
  if (options.method === 'GET' && path === '/20160918/bootVolumes') return listPage(oci.bootVolumes, target);
  if (options.method === 'GET' && path === '/20160918/volumes') return listPage(oci.blockVolumes, target);
  throw new Error(`no mock route for ${options.method} ${path}`);
}

function readOnly(value) {
  if (value === null || typeof value !== 'object') return value;
  return new Proxy(value, {
    get: (target, key) => readOnly(target[key]),
    set: () => { throw new Error('only the Apply node may write static data'); },
    deleteProperty: () => { throw new Error('only the Apply node may write static data'); },
    defineProperty: () => { throw new Error('only the Apply node may write static data'); },
  });
}

// The IF nodes here compare one $json field with a string, strict types, as n8n's IF v2 does.
function ifOutputs(node, items) {
  const condition = node.parameters.conditions.conditions[0];
  const field = condition.leftValue.match(/^=\{\{ \$json\.(\w+) \}\}$/)[1];
  const outputs = [[], []];
  for (const item of items) {
    const left = item.json[field];
    if (typeof left !== 'string') throw new Error(`${node.name}: ${field} is not a string`);
    const equal = left === condition.rightValue;
    const pass = condition.operator.operation === 'equals' ? equal : !equal;
    outputs[pass ? 0 : 1].push(item);
  }
  return outputs;
}

async function runNode(node, items, context) {
  const type = node.type.split('.').pop();
  if (type === 'scheduleTrigger') return [[{ json: {} }]];
  if (type === 'if') return ifOutputs(node, items);
  if (type === 'wait') {
    const expression = node.parameters.amount.match(/\{\{\s*(.+?)\s*\}\}/)[1];
    context.trace.jitter.push(new Function('Math', `return ${expression};`)(Math));
    return [items];
  }
  if (type === 'executeWorkflow') {
    context.trace.messages.push(...items.map((item) => clone(item.json)));
    return [items];
  }
  if (type === 'code') {
    const staticData = node.name === 'Apply' ? context.snapshot : readOnly(context.snapshot);
    const fn = new AsyncFunction('$input', '$env', '$getWorkflowStaticData', 'require', '$execution', '$mode', node.parameters.jsCode);
    const input = { first: () => items[0], all: () => items };
    const helpers = { httpRequest: (options) => httpRequest(options, context.env, context.trace) };
    const result = await fn.call({ helpers }, input, context.env, () => staticData, require, { mode: context.execMode }, context.mode);
    return [clone(result)];
  }
  throw new Error(`the simulator does not run ${node.type}`);
}

async function execute(run) {
  const env = { ...scenario.env, ...(run.env ?? {}) };
  for (const [key, value] of Object.entries(env)) if (value === null) delete env[key];
  const context = {
    env, mode: 'mode' in run ? run.mode : 'trigger', execMode: 'execMode' in run ? run.execMode : 'production',
    snapshot: clone(store), trace: { requests: [], messages: [], jitter: [], outputs: {}, crashed: null, saved: false, error: null },
  };
  const before = JSON.stringify(context.snapshot);
  const trigger = workflow.nodes.find((node) => node.type.endsWith('Trigger'));
  const queue = [[trigger.name, []]];
  try {
    while (queue.length) {
      const [name, items] = queue.shift();
      if (run.crashBefore === name) { context.trace.crashed = `before ${name}`; return context.trace; }
      const outputs = await runNode(nodes[name], items, context);
      context.trace.outputs[name] = clone(outputs.flat());
      if (run.crashAfter === name) { context.trace.crashed = `after ${name}`; return context.trace; }
      const slots = workflow.connections[name]?.main ?? [];
      outputs.forEach((out, index) => {
        if (out.length) for (const target of slots[index] ?? []) queue.push([target.node, out]);
      });
    }
  } catch (error) {
    // n8n saves changed static data on a handled error too (F5); Apply only writes at its end, so nothing changed.
    context.trace.error = String(error.message);
  }
  if (JSON.stringify(context.snapshot) !== before) {
    store = context.snapshot;
    context.trace.saved = true;
  }
  return context.trace;
}

async function main() {
  const results = [];
  for (const step of scenario.steps) {
    if ('now' in step) clock = step.now;
    if ('random' in step) random = step.random;
    if (step.oci) mutateOci(step.oci);
    if (step.store !== undefined) store = clone(step.store);
    if (step.run) results.push({ ...(await execute(step.run)), store: clone(store) });
    if (step.parallel) {
      const traces = await Promise.all(step.parallel.map(execute));
      results.push({ parallel: traces, store: clone(store) });
    }
  }
  const instances = oci.instances.map(view);
  process.stdout.write(JSON.stringify({ results, store, oci: { instances, posts: oci.posts, lists: oci.lists } }));
}

main().catch((error) => {
  process.stderr.write(String((error && error.stack) || error));
  process.exit(1);
});
