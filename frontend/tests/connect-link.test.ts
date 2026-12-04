import assert from "node:assert/strict";
import test from "node:test";
import type { ComputerDevice } from "@vortoone/client";
import type { TFunction } from "i18next";
import { installedAppPairLink, pairedComputer } from "../apps/web/src/components/devices/pairing";
import { newComputerOf, statusLook, statusPill } from "../packages/client/src/lib/devices";
import { APP_API, connectLink, parseConnectLink, readInstance } from "../packages/client/src/lib/server";

const SERVER = "https://box.tail1234.ts.net";
const TOKEN = "a".repeat(43);

test("a native pairing link is only offered on Mac for a reachable HTTPS workspace", () => {
  const code = "ABCDEFGH2345";
  assert.equal(installedAppPairLink("mac", SERVER, code), `vortoone://pair?server=${encodeURIComponent(SERVER)}&link=${code}`);
  assert.equal(installedAppPairLink("mac", "http://127.0.0.1:3244", code), null);
  assert.equal(installedAppPairLink("mac", "http://home.example.com", code), null);
  assert.equal(installedAppPairLink("windows", SERVER, code), null);
  assert.equal(installedAppPairLink("linux", SERVER, code), null);
});

test("the reported pairing can complete without a permission request form", () => {
  for (const status of ["waiting", "asking", "denied", "expired"] as const) {
    assert.equal(pairedComputer({ status, machineId: "old-machine" }, null), null);
  }
  const approved = { machineId: "approved", name: "Office computer" };
  assert.deepEqual(pairedComputer({ status: "joined", machineId: "registered" }, null), { machineId: "registered" });
  assert.equal(pairedComputer({ status: "asking" }, approved), approved);
  assert.ok(pairedComputer({ status: "joined" }, null));
});

test("the pairing wait only counts a native connector after it comes online", () => {
  const offline: ComputerDevice = {
    id: "desktop", machineKind: "connected", connectorOnly: true, name: "My Mac",
    os: "other", arch: "", hostname: "", cpus: null, memoryGb: null, ownerUserId: "owner",
    belongsToWorkspace: false, spill: { own: false, others: false }, systemMode: false,
    audience: { mode: "owner", userIds: [], roleIds: [] },
    status: { kind: "offline", lastSeenAt: null },
    maxTasks: null, toolchains: {}, lastSeenAt: null, mayUse: false, mayManage: true, phones: [],
  };
  const online: ComputerDevice = { ...offline, status: { kind: "unsupported", reason: "paired_connector_only" } };
  assert.equal(newComputerOf([offline], new Set(), "owner"), undefined);
  assert.equal(newComputerOf([online], new Set(), "owner"), online);
  assert.equal(newComputerOf([online], new Set([online.id]), "owner"), undefined);
  const translate = ((key: string) => key) as TFunction;
  assert.equal(statusLook(online.status), "ready");
  assert.equal(statusPill(translate, online.status), "machines.online");
  assert.equal(newComputerOf([{ ...offline, connectorOnly: undefined }], new Set(), "owner")?.id, offline.id);
});

test("a connect link keeps its one-time sign-in in the fragment and reads back", () => {
  const link = connectLink(SERVER, { token: TOKEN });
  assert.equal(link, `vortoone://connect?server=${encodeURIComponent(SERVER)}#token=${TOKEN}`);
  assert.deepEqual(parseConnectLink(link), { server: SERVER, token: TOKEN });
  assert.equal(connectLink(SERVER), `vortoone://connect?server=${encodeURIComponent(SERVER)}`);
  assert.deepEqual(parseConnectLink(connectLink(SERVER)), { server: SERVER });
});

test("a secret in the query, another scheme, or plain http elsewhere is no link", () => {
  const server = encodeURIComponent(SERVER);
  assert.equal(parseConnectLink(`vortoone://connect?server=${server}&token=${TOKEN}`), null);
  assert.equal(parseConnectLink(`other://connect?server=${server}`), null);
  assert.equal(parseConnectLink(`vortoone://connect?server=${encodeURIComponent("http://box.example.com")}`), null);
  assert.equal(parseConnectLink(`vortoone://connect?server=${server}#token=short`), null);
  const here = `vortoone://connect?server=${encodeURIComponent("http://127.0.0.1:8080")}`;
  assert.deepEqual(parseConnectLink(here, { allowHttp: "loopback" }), { server: "http://127.0.0.1:8080" });
  assert.equal(parseConnectLink(here), null);
});

test("an app and a server work together while their api ranges overlap", async () => {
  const { apiFits } = await import("../packages/client/src/lib/server");
  // The app updated first (speaks 3, still 2): a server on 2 is fine, one on 1 is too old.
  const app = { api: 3, min: 2 };
  assert.deepEqual(apiFits(2, 1, app), { ok: true });
  assert.deepEqual(apiFits(1, 1, app), { ok: false, problem: "server-too-old" });
  // The server updated first (serves 3, no longer below 3): this app on 2 is too old.
  assert.deepEqual(apiFits(4, 3, { api: 2, min: 1 }), { ok: false, problem: "app-too-old" });
  assert.deepEqual(apiFits(4, 2, { api: 2, min: 1 }), { ok: true });
});

test("server discovery recognizes both advertised names and still checks the API", () => {
  for (const name of ["VortoOne", "agentes.chat"]) {
    const instance = { name, api: APP_API };
    assert.deepEqual(readInstance(SERVER, instance), { ok: true, server: SERVER, instance });
    assert.deepEqual(readInstance(SERVER, { name }), { ok: false, server: SERVER, problem: "not-vortoone" });
    assert.deepEqual(
      readInstance(SERVER, { name, api: APP_API + 1, minApi: APP_API + 1 }),
      { ok: false, server: SERVER, problem: "app-too-old" },
    );
  }
});
