import { strict as assert } from "node:assert";
import test from "node:test";
import { buildSync } from "esbuild";

function load(name, fetch, window) {
  const bundle = buildSync({
    entryPoints: ["src/lib/" + name + ".ts"], bundle: true, format: "cjs",
    platform: "node", write: false,
    define: { "import.meta.env.VITE_API_BASE_URL": JSON.stringify("http://localhost:8002/") },
  }).outputFiles[0].text;
  const module = { exports: {} };
  new Function("module", "fetch", "window", bundle)(module, fetch, window);
  return module.exports;
}

test("model and session requests keep credentials on the UI's loopback host", async () => {
  const requests = [];
  const { api, request, identify } = load("api", async (url, init) => {
    requests.push({ url, ...init });
    return Response.json({});
  }, { location: { hostname: "127.0.0.1" } });
  identify({ id: "alice" });
  await api("/models", "POST", { model: "demo" });
  await request("/api/v1/auth/session", "GET", undefined, undefined, true);
  identify(null);
  await api("/models");
  assert.equal(requests[0].url, "http://127.0.0.1:8002/api/v1/models");
  assert.equal(requests[0].credentials, "include");
  assert.equal(requests[0].cache, "no-store");
  assert.equal(requests[0].headers["X-CodeSentry-Account"], "alice");
  assert.equal(requests[0].headers["Content-Type"], "application/json");
  assert.equal(requests[1].headers["X-CodeSentry-Account"], undefined);
  assert.equal(requests[2].headers["X-CodeSentry-Account"], undefined);
});

test("a late 401 for another account cannot clear the current login", async () => {
  const events = [];
  const { identify, requireOk } = load("api", undefined, {
    location: { hostname: "localhost" }, dispatchEvent: e => events.push(e.type),
  });
  identify({ id: "bob" });
  const unauthorized = () => Response.json({ detail: "请先登录" }, { status: 401 });
  await assert.rejects(requireOk(unauthorized(), "alice"), /请先登录/);
  assert.deepEqual(events, []);
  await assert.rejects(requireOk(unauthorized(), "bob"), /请先登录/);
  assert.deepEqual(events, ["codesentry:expired"]);
});

function source(path, text) {
  const file = new File([text], path.split("/").pop());
  Object.defineProperty(file, "webkitRelativePath", { value: path });
  return file;
}

test("project imports strip the root and skip secrets, dependencies, binary and oversize files", async () => {
  const { readSources } = load("projects");
  const result = await readSources([
    source("demo/lib/main.py", "你好\n"),
    source("demo/.env", "ignored"),
    source("demo/.git/config", "ignored"),
    source("demo/cert.key", "ignored"),
    source("demo/node_modules/package/index.ts", "ignored"),
    source("demo/build/module.js", "ignored"),
    source("demo/data.csv", "\0"),
    source("demo/data.dat", new Uint8Array([0xff])),
    source("demo/huge.log", "x".repeat(1000001)),
  ]);
  assert.deepEqual(result, { root: "demo", sources: [{ path: "lib/main.py", content: "你好\n" }], skipped: 8 });
  await assert.rejects(readSources([source("demo/.env", "ignored")]), /没有可导入/);
});
