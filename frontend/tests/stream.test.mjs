import { strict as assert } from "node:assert";
import test from "node:test";
import { setImmediate as flush } from "node:timers/promises";
import { buildSync } from "esbuild";

// Run the actual hook with a local state container and a queue of HTTP responses.
const bundle = buildSync({
  entryPoints: ["src/hooks/useSSE.ts"],
  bundle: true, platform: "node", format: "cjs", external: ["react"], write: false,
  define: { "import.meta.env.VITE_API_BASE_URL": JSON.stringify("http://localhost:8123/") },
}).outputFiles[0].text;

function mount(t, ...responses) {
  const calls = [];
  const slots = [];
  let index = 0;
  let cleanup;
  const hooks = {
    useState(initial) {
      const i = index++;
      if (!(i in slots)) slots[i] = initial;
      return [slots[i], (next) => {
        slots[i] = typeof next === "function" ? next(slots[i]) : next;
      }];
    },
    useRef(initial) { return slots[index++] ??= { current: initial }; },
    useEffect(effect) { cleanup ??= effect(); },
    useCallback(fn) { return fn; },
  };
  const fetch = async (url, options) => {
    calls.push({ url, ...options });
    const next = responses.shift();
    if (next instanceof Error) throw next;
    return next;
  };
  const mod = { exports: {} };
  new Function("require", "module", "exports", "fetch", bundle)(() => hooks, mod, mod.exports, fetch);
  const read = () => {
    index = 0;
    return mod.exports.useSSE();
  };
  t.after(() => cleanup?.());
  return { read, calls };
}

const created = (id = "t1") => Response.json({ task_id: id }, { status: 201 });
const headers = { "Content-Type": "text/event-stream; charset=utf-8" };
const event = (name, payload) => "event: " + name + "\r\ndata: " + JSON.stringify(payload) + "\r\n\r\n";
const done = event("done", { task_id: "t1" });

test("image attachments are confined to the submitted turn", async t => {
  const { read, calls } = mount(t, created(), stream(done), created("next"), stream(done));
  const images = ["data:image/png;base64,YQ=="];
  await read().startTask("图片", undefined, undefined, { images, model_id: "my-model", mode: "ask" });
  await flush();
  await read().startTask("追问", undefined, "t1");
  await flush();
  assert.deepEqual(JSON.parse(calls[0].body).images, images);
  assert.equal(JSON.parse(calls[2].body).images, undefined);
});
const pending = event("approval_required", {
  id: "a1", tool_name: "run_tests", risk_level: "medium", arguments: { command: "pytest" },
});
const encode = (text) => new TextEncoder().encode(text);
const stream = (text) => new Response(text, { headers });
function liveStream() {
  let writer;
  const response = stream(new ReadableStream({ start(controller) { writer = controller; } }));
  return { response, push: (text) => writer.enqueue(encode(text)) };
}

test("UTF-8, multiline data, comments, CR/LF splits and replay IDs survive byte-sized chunks", async (t) => {
  const progress = 'id: 3\nevent:progress\ndata:{"message":"处理中"}\n\n';
  const text = ": heartbeat\r\n\r\n" + progress + progress + pending +
    'event:summary\rdata:{"changes":"报告",\rdata:"outcome":"degraded"}\r\r' + done;
  const bytes = stream(new ReadableStream({ start(controller) {
    for (const byte of encode(text)) controller.enqueue(Uint8Array.of(byte));
    controller.close();
  } }));
  const { read } = mount(t, created(), bytes);
  await read().startTask("分析");
  await flush();
  const { summary, events, running, error, approvals } = read();
  assert.equal(summary, "报告");
  assert.equal(approvals[0].tool, "run_tests");
  assert.equal(approvals[0].risk, "medium");
  assert.equal(events.filter((e) => e.content === "处理中").length, 1);
  assert.equal(new Set(events.map((e) => e.id)).size, events.length);
  assert.match(events.at(-1).content, /规则模式/);
  assert.equal(error, null);
  assert.equal(running, false);
});

test("empty workspace uses server defaults, explicit workspace and follow-up are preserved", async (t) => {
  const { read, calls } = mount(t, created(), stream(done), created("next"), stream(done));
  await read().startTask("分析", "  ");
  await flush();
  await read().startTask("继续", " /demo ", "t1");
  await flush();
  assert.equal(calls[0].url, "http://localhost:8123/api/v1/tasks");
  assert.deepEqual(JSON.parse(calls[0].body), { task: "分析" });
  assert.deepEqual(JSON.parse(calls[2].body), { task: "继续", workspace_root: "/demo", followup_of: "t1" });
});

test("a failed task creation releases input and never subscribes with a missing ID", async (t) => {
  const { read, calls } = mount(t, new Error("offline"),
    Response.json({ detail: [{ msg: "too long" }] }, { status: 422 }), Response.json({}));
  for (const reason of [/offline/, /too long/, /ID/]) {
    await read().startTask("分析");
    assert.match(read().error, reason);
    assert.equal(read().running, false);
    assert.equal(read().taskId, null);
  }
  assert.equal(calls.length, 3);
});

test("reconnect after HTTP errors, invalid stream type and premature EOF replays only the same task", async (t) => {
  const { read, calls } = mount(t, created(), Response.json({ detail: "missing" }, { status: 404 }),
    Response.json({}), stream(pending), stream(pending + event("approval_resolved", { id: "a1", status: "rejected" }) + done));
  await read().startTask("分析");
  for (const reason of [/missing/, /事件流/, /中断/]) {
    await flush();
    assert.match(read().error, reason);
    assert.equal(read().canReconnect, true);
    assert.equal(read().connected, false);
    assert.equal(read().running, false);
    read().reconnect();
  }
  await flush();
  assert.equal(read().error, null);
  assert.deepEqual(read().approvals.map((a) => a.status), ["rejected"]);
  assert.equal(calls.length, 5);
  assert.ok(calls.slice(1).every(({ url }) => url.endsWith("/tasks/t1/stream")));
});

test("first error is terminal and a failed report stays visible", async (t) => {
  const { read } = mount(t, created(), stream(
    event("summary", { changes: "已执行的工作", outcome: "failed" }) +
    event("error", { message: "demo-error" }) + done + event("error", {}),
  ));
  await read().startTask("分析");
  await flush();
  assert.equal(read().error, "demo-error");
  assert.equal(read().summary, "已执行的工作");
  assert.equal(read().running, false);
  assert.equal(read().canReconnect, false);
  assert.ok(!read().events.some((e) => e.content.includes("任务完成")));
});

test("candidate test failure keeps the partial report and one tool record per event ID", async (t) => {
  const tool = event("tool_call", {
    tool: "run_tests", success: false,
    data: { target: "candidate", command: "pytest", exit_code: 1 },
  }).replace("\r\n\r\n", "\r\nid: t1-1\r\n\r\n");
  const { read } = mount(t, created(), stream(tool + tool +
    event("summary", { changes: "候选版本测试失败", outcome: "partial" }) +
    event("error", { message: "未通过", outcome: "partial" })));
  await read().startTask("修改");
  await flush();
  assert.equal(read().toolCalls.length, 1);
  assert.match(read().events[0].content, /候选版本.*退出码 1/);
  assert.equal(read().outcome, "partial");
  assert.equal(read().error, "未通过");
});

test("approval stays pending on HTTP failure or wrong confirmation, then accepts one server decision", async (t) => {
  const live = liveStream();
  const { read, calls } = mount(t, created(), live.response,
    Response.json({ detail: "retry" }, { status: 404 }),
    Response.json({ approval: { id: "other", status: "approved" } }),
    Response.json({ approval: { id: "a1", status: "approved" } }),
  );
  await read().startTask("分析");
  live.push(pending);
  await flush();
  for (const reason of [/retry/, /未确认/]) {
    await read().resolveApproval("t1", "a1", "approve");
    assert.equal(read().approvals[0].status, "pending");
    assert.match(read().approvals[0].error, reason);
    assert.equal(read().approvals[0].submitting, false);
  }
  await Promise.all(["approve", "reject"].map((action) => read().resolveApproval("t1", "a1", action)));
  assert.equal(calls.length, 5);
  assert.equal(read().approvals[0].status, "approved");
  live.push(event("approval_resolved", { id: "a1", status: "approved" }) + pending + done);
  await flush();
  assert.equal(read().approvals[0].status, "approved");
  assert.equal(read().approvals[0].arguments.command, "pytest");
  assert.equal(read().events.filter((e) => e.type === "approval").length, 2);
});

test("a stale task response cannot replace a newer stream", async (t) => {
  let complete;
  const first = new Promise((resolve) => { complete = resolve; });
  const { read, calls } = mount(t, first, created("new"), stream(done));
  const old = read().startTask("旧任务");
  await read().startTask("新任务");
  complete(created("old"));
  await old;
  await flush();
  assert.equal(read().taskId, "new");
  assert.equal(calls.length, 3);
  assert.ok(calls[0].signal.aborted);
});

test("late approval response cannot affect a new task with the same approval ID", async (t) => {
  let complete;
  const ack = new Promise((resolve) => { complete = resolve; });
  const live = liveStream();
  const { read, calls } = mount(t, created(), live.response, ack, created("new"), stream(pending));
  await read().startTask("旧任务");
  live.push(pending);
  await flush();
  const submission = read().resolveApproval("t1", "a1", "approve");
  await read().startTask("新任务");
  complete(Response.json({ approval: { id: "a1", status: "approved" } }));
  await submission;
  await flush();
  assert.ok(calls[1].signal.aborted);
  assert.equal(read().taskId, "new");
  assert.equal(read().approvals[0].status, "pending");
});
