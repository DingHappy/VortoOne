import assert from "node:assert/strict";
import test from "node:test";
import { calendarRangeInZone, viewRange } from "../packages/client/src/lib/calendar";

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
