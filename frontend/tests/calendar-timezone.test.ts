import assert from "node:assert/strict";
import test from "node:test";
import { keys } from "../packages/client/src/api/keys";
import { calendarDayInZone, calendarRangeInZone, viewRange } from "../packages/client/src/lib/calendar";
import { toYmd } from "../packages/client/src/lib/format";

test("calendar day boundaries use the chosen zone and include its early appointments", () => {
  const range = viewRange("day", new Date(2027, 2, 12));
  const { from, to } = calendarRangeInZone(range, "Asia/Shanghai");
  assert.equal(from.toISOString(), "2027-03-11T16:00:00.000Z");
  assert.equal(to.toISOString(), "2027-03-12T16:00:00.000Z");
  const appointment = new Date("2027-03-11T17:00:00Z");
  assert(appointment >= from && appointment < to);
});

test("each midnight uses its own offset across daylight saving changes", () => {
  const spring = calendarRangeInZone(viewRange("day", new Date(2027, 2, 14)), "America/New_York");
  assert.equal(spring.from.toISOString(), "2027-03-14T05:00:00.000Z");
  assert.equal(spring.to.toISOString(), "2027-03-15T04:00:00.000Z");
  const autumn = calendarRangeInZone(viewRange("day", new Date(2027, 10, 7)), "America/New_York");
  assert.equal(autumn.from.toISOString(), "2027-11-07T04:00:00.000Z");
  assert.equal(autumn.to.toISOString(), "2027-11-08T05:00:00.000Z");
});

test("today follows the displayed zone even when the selected and local dates differ", () => {
  const instant = new Date("2027-03-14T02:30:00Z");
  assert.equal(toYmd(calendarDayInZone(instant, "America/New_York")), "2027-03-13");
  assert.equal(toYmd(calendarDayInZone(instant, "Asia/Shanghai")), "2027-03-14");
});

test("calendar boundaries exclude the prior day when daylight saving skips midnight", () => {
  const { from, to } = calendarRangeInZone(viewRange("day", new Date(2027, 2, 14)), "America/Havana");
  assert.equal(from.toISOString(), "2027-03-14T05:00:00.000Z");
  assert.equal(to.toISOString(), "2027-03-15T04:00:00.000Z");
});

test("calendar cache entries distinguish ranges with a shared start and their display zones", () => {
  const first = keys.calendarRange("org", "start", "dayEnd", "UTC");
  assert.notDeepEqual(first, keys.calendarRange("org", "start", "weekEnd", "UTC"));
  assert.notDeepEqual(first, keys.calendarRange("org", "start", "dayEnd", "America/New_York"));
});
