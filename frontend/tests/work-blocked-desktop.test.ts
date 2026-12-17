import assert from "node:assert/strict";
import test from "node:test";
import type { AppNotification } from "@vortoone/client";
import { raisesIsland, settledBy } from "@vortoone/client/lib/island";
import { createInstance } from "i18next";
import { desktopNotice } from "../apps/web/src/lib/desktop";

const notification = {
  id: "notice", kind: "work_blocked", waiting: true, count: 1, actors: [],
  source: { channelId: "private", threadId: "topic", messageId: "reply", issueId: "issue", issueNumber: 7 },
  latest: { title: "Private work", text: "Secret request" },
  readAt: "now", doneAt: null, snoozedUntil: null, createdAt: "now", updatedAt: "now",
} satisfies AppNotification;
const event = { type: "notification.upserted", notification, alert: true } as const;

test("desktop translates the generic alert and reopens by notice ID alone", async () => {
  const t = await createInstance().init({ lng: "en", resources: { en: { translation: {
    desktopNotice: { waiting: "Waiting" }, notifications: { work: { pushBlocked: "Check the topic" } },
  } } } });
  assert.deepEqual(desktopNotice(t, "home", notification), {
    title: "Waiting", body: "Check the topic", path: "/org/home/notifications?open=notice&work=true",
  });
  assert.equal(desktopNotice(t, "home", { ...notification, count: 2 }), null);
  assert.equal(desktopNotice(t, "home", { ...notification, doneAt: "now" }), null);
  assert.equal(desktopNotice(t, "home", { ...notification, snoozedUntil: "2099-01-01" }), null);
});

test("foreground stops respect explicit alerts, the visible topic, and removal on retry", () => {
  assert.equal(raisesIsland(event, []), true);
  assert.equal(raisesIsland(event, [{ channelId: "private", threadId: "topic" }]), false);
  assert.equal(raisesIsland(event, [{ channelId: "private", threadId: "another" }]), true);
  assert.equal(raisesIsland({ ...event, alert: false }, []), false);
  assert.equal(raisesIsland({ type: "notification.upserted", notification }, []), false);
  assert.equal(raisesIsland({ ...event, notification: { ...notification, count: 2 } }, []), false);
  assert.equal(settledBy(event), null);
  assert.equal(settledBy({ ...event, notification: { ...notification, doneAt: "now" } }), "notice");
  assert.equal(settledBy({ type: "notification.removed", id: "notice" }), "notice");
});
