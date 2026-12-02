import assert from "node:assert/strict";
import test from "node:test";
import { keys } from "../packages/client/src/api/keys";
import { calendarDate, calendarDayInZone, calendarEditedRange, calendarInstant, calendarRangeInZone, calendarWallDate, calendarYmd, minutesOfDay, viewRange } from "../packages/client/src/lib/calendar";

test("calendar day boundaries use the chosen zone and include its early appointments", () => {
  const range = viewRange("day", calendarDate("2027-03-12"));
  const { from, to } = calendarRangeInZone(range, "Asia/Shanghai");
  assert.equal(from.toISOString(), "2027-03-11T16:00:00.000Z");
  assert.equal(to.toISOString(), "2027-03-12T16:00:00.000Z");
  const appointment = new Date("2027-03-11T17:00:00Z");
  assert(appointment >= from && appointment < to);
});

test("each midnight uses its own offset across daylight saving changes", () => {
  const spring = calendarRangeInZone(viewRange("day", calendarDate("2027-03-14")), "America/New_York");
  assert.equal(spring.from.toISOString(), "2027-03-14T05:00:00.000Z");
  assert.equal(spring.to.toISOString(), "2027-03-15T04:00:00.000Z");
  const autumn = calendarRangeInZone(viewRange("day", calendarDate("2027-11-07")), "America/New_York");
  assert.equal(autumn.from.toISOString(), "2027-11-07T04:00:00.000Z");
  assert.equal(autumn.to.toISOString(), "2027-11-08T05:00:00.000Z");
});

test("today follows the displayed zone even when the selected and local dates differ", () => {
  const instant = new Date("2027-03-14T02:30:00Z");
  assert.equal(calendarYmd(calendarDayInZone(instant, "America/New_York")), "2027-03-13");
  assert.equal(calendarYmd(calendarDayInZone(instant, "Asia/Shanghai")), "2027-03-14");
});

test("calendar boundaries exclude the prior day when daylight saving skips midnight", () => {
  const { from, to } = calendarRangeInZone(viewRange("day", calendarDate("2027-03-14")), "America/Havana");
  assert.equal(from.toISOString(), "2027-03-14T05:00:00.000Z");
  assert.equal(to.toISOString(), "2027-03-15T04:00:00.000Z");
});

test("calendar cache entries distinguish ranges with a shared start and their display zones", () => {
  const first = keys.calendarRange("org", "start", "dayEnd", "UTC");
  assert.notDeepEqual(first, keys.calendarRange("org", "start", "weekEnd", "UTC"));
  assert.notDeepEqual(first, keys.calendarRange("org", "start", "dayEnd", "America/New_York"));
});


test("grid clock and dragging use the selected zone through daylight saving transitions", () => {
  const early = new Date("2027-03-14T06:30:00Z");
  const utc = calendarWallDate(early, "UTC");
  assert.equal(minutesOfDay(utc), 6 * 60 + 30);
  assert.equal(calendarInstant(utc, "UTC").toISOString(), early.toISOString());

  const london = new Date("2027-03-28T00:30:00Z");
  assert.equal(calendarInstant(london, "Europe/London").toISOString(), london.toISOString());
  assert.equal(
    calendarInstant(new Date("2027-03-28T03:15:00Z"), "Europe/London").toISOString(),
    "2027-03-28T02:15:00.000Z",
  );
});

test("resizing an event keeps the second occurrence of 1:30 after daylight saving ends", () => {
  const zone = "America/New_York";
  const original = { start: new Date("2027-11-07T06:30:00Z"), end: new Date("2027-11-07T06:45:00Z") };
  const resized = calendarEditedRange(
    { start: calendarWallDate(original.start, zone), end: new Date("2027-11-07T01:50:00Z") },
    zone, original,
  );
  assert.equal(resized?.start.toISOString(), original.start.toISOString());
  assert.equal(resized?.end.toISOString(), "2027-11-07T06:50:00.000Z");
});

test("a dragged endpoint in the skipped spring hour is refused", () => {
  assert.equal(calendarEditedRange({
    start: new Date("2027-03-14T01:30:00Z"), end: new Date("2027-03-14T02:30:00Z"),
  }, "America/New_York"), null);
});
