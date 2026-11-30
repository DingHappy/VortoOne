import assert from "node:assert/strict";
import test from "node:test";
import { serverKind, serverName } from "../apps/desktop/src/control/server";
import { hostSupports } from "../apps/desktop/src/host/types";
import { baseName, shortPath } from "../apps/desktop/src/ui/time";
import { DOCS_SITE, DOWNLOAD_URL, docsUrl } from "../packages/i18n/src/docs";

test("loopback servers are classified as local rather than cloud, even on port 3000", () => {
  assert.equal(serverKind("http://localhost:3000"), "here");
  assert.equal(serverKind("http://127.0.0.1:4321"), "here");
  assert.equal(serverName("http://localhost:3000"), "localhost:3000");
  assert.equal(serverKind("https://box.tail1234.ts.net"), "tailnet");
  assert.equal(serverKind("https://home.example.com"), "own");
});

test("docs and download links point to the official VortoOne domain rather than localhost", () => {
  assert.equal(DOCS_SITE, "https://vortoone.com");
  assert.equal(DOWNLOAD_URL, "https://vortoone.com/download/");
  assert.equal(docsUrl("zh-Hans", "getting-started"), "https://vortoone.com/zh/docs/getting-started");
  assert.equal(docsUrl("en", "getting-started"), "https://vortoone.com/docs/getting-started");
});

test("desktop path helpers support macOS, Linux, and Windows paths", () => {
  assert.equal(baseName("/Users/alice/Documents/notes/"), "notes");
  assert.equal(baseName("C:\\Users\\alice\\Documents\\notes\\"), "notes");
  assert.equal(shortPath("/Users/alice/Documents/notes"), "~/Documents/notes");
  assert.equal(shortPath("/home/alice/Documents/notes"), "~/Documents/notes");
  assert.equal(shortPath("C:\\Users\\alice\\Documents\\notes"), "~\\Documents\\notes");
});

test("hostSupports respects explicit false flags and defaults to true when absent", () => {
  assert.equal(hostSupports(null, "autostart"), true);
  assert.equal(
    hostSupports({ version: "0.3.20", os: "macos", arch: "aarch64" }, "autostart"),
    true,
  );
  assert.equal(
    hostSupports(
      {
        version: "0.3.20",
        os: "macos",
        arch: "aarch64",
        capabilities: { autostart: false, versionsWindow: true },
      },
      "autostart",
    ),
    false,
  );
  assert.equal(
    hostSupports(
      {
        version: "0.3.20",
        os: "macos",
        arch: "aarch64",
        capabilities: { autostart: false, versionsWindow: true, modelSettingsWindow: true, computersWindow: true },
      },
      "versionsWindow",
    ),
    true,
  );
  assert.equal(
    hostSupports(
      {
        version: "0.3.20",
        os: "macos",
        arch: "aarch64",
        capabilities: { modelSettingsWindow: false, computersWindow: true },
      },
      "modelSettingsWindow",
    ),
    false,
  );
});
