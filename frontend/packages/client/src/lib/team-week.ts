/** The morning and evening reports' schedule (Settings › right hand): its hour and day in the reader's language. */

/** "17:00" / "5:00 PM": an hour of the day in the reader's language. */
export const hourText = (locale: string, hour: number) =>
  new Intl.DateTimeFormat(locale, { hour: "numeric", minute: "2-digit", timeZone: "UTC" }).format(
    new Date(Date.UTC(2026, 10, 1, hour)),
  );

/** "Monday": a day of the week (0 = Sunday) in the reader's language. */
export const dayText = (locale: string, day: number) =>
  new Intl.DateTimeFormat(locale, { weekday: "long", timeZone: "UTC" }).format(
    new Date(Date.UTC(2026, 10, 1 + day, 12)),
  );
