import assert from "node:assert/strict";
import { after, test } from "node:test";
import { QueryClient, QueryObserver } from "@tanstack/react-query";
import type { DevicesList } from "@vortoone/client";
import i18next from "i18next";
import React, { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { I18nextProvider } from "react-i18next";

// The root test runner transpiles JSX in workspace dependencies with the classic transform.
const previousReact = Object.getOwnPropertyDescriptor(globalThis, "React");
Object.defineProperty(globalThis, "React", {
  configurable: true,
  value: React,
});
after(() => {
  if (previousReact) Object.defineProperty(globalThis, "React", previousReact);
  else Reflect.deleteProperty(globalThis, "React");
});
const { DeviceListResult } =
  await import("../apps/web/src/components/devices/DeviceListResult");

const translation = i18next.createInstance();
await translation.init({
  lng: "en",
  resources: { en: { translation: { common: { retry: "Retry" } } } },
});

const cached: DevicesList = { devices: [], requests: [] };
const cachedRows = createElement("div", null, "Previously loaded devices");

function render(devices: Parameters<typeof DeviceListResult>[0]["devices"]) {
  return renderToStaticMarkup(
    createElement(
      I18nextProvider,
      { i18n: translation },
      createElement(DeviceListResult, { devices, children: cachedRows }),
    ),
  );
}

test("a failed device refresh keeps the cached list and renders Retry until recovery", async (t) => {
  const client = new QueryClient();
  t.after(() => client.clear());
  const queryKey = ["devices"];
  client.setQueryData(queryKey, cached);
  let offline = true;
  const observer = new QueryObserver(client, {
    enabled: false,
    queryKey,
    queryFn: async () => {
      if (offline) throw new Error("Network interrupted");
      return cached;
    },
    retry: false,
  });

  const failed = await observer.refetch();
  assert.equal(failed.isRefetchError, true);
  assert.match(render(failed), /Previously loaded devices/);
  assert.match(render(failed), /<button[^>]*>Retry<\/button>/);

  offline = false;
  const recovered = render(await observer.refetch());
  assert.match(recovered, /Previously loaded devices/);
  assert.doesNotMatch(recovered, /Retry/);
});

test("a failed first device load renders Retry without a device list", async (t) => {
  const client = new QueryClient();
  t.after(() => client.clear());
  const observer = new QueryObserver<DevicesList>(client, {
    enabled: false,
    queryKey: ["devices"],
    queryFn: async () => {
      throw new Error("Network interrupted");
    },
    retry: false,
  });

  const failed = await observer.refetch();
  assert.equal(failed.isLoadingError, true);
  assert.match(render(failed), /<button[^>]*>Retry<\/button>/);
  assert.doesNotMatch(render(failed), /Previously loaded devices/);
});
