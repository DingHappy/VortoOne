import assert from "node:assert/strict";
import test from "node:test";
import type { AppNotification } from "@vortoone/client";
import type { TFunction } from "i18next";
import { desktopNotice } from "../apps/web/src/lib/desktop";

const t = ((key: string) => key) as TFunction;
const notification = {
  id: "notice", kind: "mission_blocked", source: { missionId: "mission", ciRunId: "880" },
  latest: { title: "private title", text: "private repo" }, waiting: true, count: 1,
  actors: [], readAt: "now", doneAt: null, snoozedUntil: null, createdAt: "now", updatedAt: "now",
} satisfies AppNotification;

test("a CI follow-up alerts the subscriber without exposing project details", () => {
  assert.deepEqual(desktopNotice(t, "home", notification), {
    title: "desktopNotice.waiting",
    body: "notifications.work.pushCi",
    path: "/org/home/notifications?open=notice&work=true",
  });
  assert.equal(desktopNotice(t, "home", { ...notification, doneAt: "now" }), null);
  assert.equal(desktopNotice(t, "home", { ...notification, count: 2 }), null);
  assert.equal(desktopNotice(t, "home", { ...notification, source: { missionId: "mission" } }), null);
});