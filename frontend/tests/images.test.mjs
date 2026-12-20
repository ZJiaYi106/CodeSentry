import assert from "node:assert/strict";
import test from "node:test";
import { buildSync } from "esbuild";

const mod = { exports: {} };
new Function("module", buildSync({
  entryPoints: ["src/lib/images.ts"], bundle: true, write: false, platform: "node", format: "cjs",
}).outputFiles[0].text)(mod);
const { pastedImages, imageError } = mod.exports;
const file = { type: "image/png", size: 3072 };
const item = { kind: "file", type: file.type, getAsFile: () => file };

test("paste handles both clipboard representations once and leaves text alone", () => {
  assert.deepEqual(pastedImages({ files: [file], items: [item] }), [file]);
  assert.deepEqual(pastedImages({ files: [], items: [item] }), [file]);
  assert.deepEqual(pastedImages({ files: [file, file] }), [file, file]);
  assert.deepEqual(pastedImages({ items: [{ kind: "string", type: "text/plain" }] }), []);
});

test("image count, individual and total sizes and raster type limits", () => {
  const large = { ...file, size: 5 * 1024 * 1024 };
  assert.equal(imageError([file, file, large, large]), "");
  assert.match(imageError([file, file, file, file, file]), /4 张/);
  assert.match(imageError([large, large, large]), /12 MB/);
  assert.match(imageError([{ ...large, size: large.size + 1 }]), /5 MB/);
  assert.match(imageError([{ ...file, type: "image/svg+xml" }]), /PNG/);
});
