import assert from "node:assert/strict";
import { dirname, join } from "node:path";
import { test } from "node:test";
import { verifyDirectCapabilities } from "./direct-capabilities.mjs";

const frozen = "aioice==0.15.1\r\naiortc==1.17.2\r\nav==19.1.0\r\n";
const valid = { version: 1, direct: true, aiortc: "1.17.2" };

test("the frozen binary runs the offline WebRTC probe from its own directory", () => {
  for (const name of ["vortocode-runtime", "vortocode-runtime.exe"]) {
    const path = join("build with spaces", "runtime", name);
    verifyDirectCapabilities(path, frozen, (file, args, options) => {
      assert.equal(file, path);
      assert.deepEqual(args, ["direct-capabilities"]);
      assert.equal(options.cwd, dirname(path));
      assert.ok(options.timeout > 0);
      return JSON.stringify(valid) + "\r\n";
    });
  }
});

test("a broken frozen binary or a mismatched capability report stops packaging", () => {
  const check = (output) => verifyDirectCapabilities("runtime", frozen, () => output);
  assert.throws(() => verifyDirectCapabilities("runtime", frozen, () => {
    throw new Error("native import failed");
  }), /native import failed/);
  assert.throws(() => check("not JSON"), /direct-capabilities JSON/);
  assert.throws(() => verifyDirectCapabilities("runtime", "av==19.1.0", () => JSON.stringify(valid)),
    /Missing aiortc/);
  for (const report of [null, {}, { ...valid, version: 2 }, { ...valid, direct: false },
    { ...valid, direct: "true" }, { ...valid, aiortc: "1.16.0" }]) {
    assert.throws(() => check(JSON.stringify(report)), /WebRTC check/);
  }
});
