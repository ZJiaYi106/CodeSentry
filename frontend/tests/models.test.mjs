import assert from "node:assert/strict";
import test from "node:test";
import { buildSync } from "esbuild";

const module = { exports: {} };
const bundle = buildSync({
  entryPoints: ["src/lib/models.ts"], bundle: true, write: false, platform: "node", format: "cjs",
}).outputFiles[0].text;
new Function("module", bundle)(module);
const { recommend, ms, speed, checkSummary, savedModels, effortLabel, modelEndpoint } = module.exports;

test("self-service OpenAI relays show the effective versioned root and respect explicit paths", () => {
  const host = "https://relay.example.org:8443";
  assert.deepEqual(modelEndpoint(" " + host + "/ ", "openai"), {
    url: host + "/v1", canVersion: true, sameEndpoint: false,
  });
  assert.equal(modelEndpoint(host, "openai", undefined, false).url, host);
  for (const base of [host + "/v1", host + "/api/v4", "http://127.0.0.1:8080"]) {
    assert.equal(modelEndpoint(base + "/", "openai").url, base);
  }
  assert.equal(modelEndpoint(host, "anthropic").url, host);
  assert.equal(modelEndpoint(host, "hermes").url, host);
});

test("editing a saved root never moves the key to a different route, host or protocol", () => {
  const base = "https://relay.example.org";
  const saved = { provider: "openai", base_url: base, has_key: true };
  assert.deepEqual(modelEndpoint(base + "/", "openai", saved), {
    url: base, canVersion: false, sameEndpoint: true,
  });
  assert.equal(modelEndpoint(base + "/v1", "openai", saved).sameEndpoint, false);
  assert.equal(modelEndpoint(base, "anthropic", saved).sameEndpoint, false);
  assert.equal(modelEndpoint("https://another.example.org", "openai", saved).sameEndpoint, false);
});

function candidate(id, ttft_ms, tps, latency_ms = 1000) {
  return { id, label: id, check: { ok: true, checked_at: Date.now() / 1000, ttft_ms, tps, latency_ms } };
}

test("performance recommendation uses first visible text plus time for another 99 tokens", () => {
  const first = candidate("quick first, slow decode", 20, 9);
  const second = candidate("balanced", 100, 100);
  const third = candidate("slow first, quick decode", 1600, 250);
  const best = recommend([first, second, third]);
  assert.equal(best.item, second);
  assert.equal(best.time, 1090);
  assert.match(best.reason, /1\.09 s/);
});

test("a failed, expired or untested provider never wins", () => {
  const expired = candidate("old", 2, 300);
  expired.check.checked_at -= 86401;
  const failed = candidate("broken", 1, 400);
  failed.check.ok = false;
  const unknown = { id: "unknown" };
  assert.equal(recommend([expired, failed, unknown]), undefined);
  assert.equal(checkSummary(expired.check), "结果已过期");
  assert.equal(checkSummary(failed.check), "连接失败");
  assert.equal(checkSummary(unknown.check), "未测速");
});

test("buffered replies are compared by latency only when streaming metrics are absent", () => {
  const full = candidate("complete", 100, 12);
  const partial = candidate("some", 80, null);
  const buffered = candidate("none", null, null, 20);
  assert.equal(recommend([buffered, partial, full]).item, full);
  assert.equal(recommend([buffered, partial]).item, partial);
  assert.equal(recommend([buffered]).time, 20);
  assert.equal(ms(null), "—");
  assert.equal(ms(0), "0 ms");
  assert.equal(speed(buffered.check), "—");
  assert.equal(speed({ ...full.check, estimated: true }), "≈12.0");
});

test("saved profile comparison keeps each profile ID, strength and diagnostic together", () => {
  const { check } = candidate("model", 10, 50);
  const [m] = savedModels([{ id: "a", model: "model", label: "A", last_test: check, reasoning_effort: "high" }]);
  assert.equal(m.id, "a");
  assert.equal(m.check, check);
  assert.match(m.info, /思考 高/);
  assert.equal(effortLabel("auto"), "自动");
  assert.equal(effortLabel("medium"), "中");
});

test("coding recommendations use only checked tasks in this project, mode, revision and effort", () => {
  const models = ["a", "b"].map(id => ({id, revision: "r", reasoning_effort:"medium"}));
  const trial = (model_id, verification, extra = {}) => ({
    model_id, model_revision: "r", verification, project_id: "p", mode: "agent",
    outcome: verification === "passed" ? "success" : "partial", status: "completed",
    reasoning_effort: "medium", ...extra,
  });
  const stats = tasks => module.exports.codingStats(models, tasks, "p", "agent");
  const tasks = [
    trial("a","passed",{attempts:2}), trial("a","passed"), trial("a","failed"),
    trial("b","passed"), trial("b","failed"), trial("b","blocked"),
    trial("a","failed",{model_revision:"old"}), trial("a","failed",{reasoning_effort:"low"}),
    trial("b","passed",{project_id:"other"}), trial("b","passed",{mode:"single"}),
  ];
  assert.equal(stats(tasks).best, undefined);
  tasks.push(trial("b","failed"));
  assert.equal(stats(tasks).best, "a");
  assert.equal(stats(tasks).byId.get("a").repaired, 1);
  assert.equal(stats(tasks).byId.get("b").count, 3);
});
