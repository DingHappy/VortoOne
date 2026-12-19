import { calendarYmd, type CalItem, type DayEntry, dayEntries, sameDay } from "@vortoone/client/lib/calendar";
import { Popover } from "@vortoone/ui";
import { type DragEvent, type ReactNode, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { dayLabel, EventChip } from "./EventChip";

/** Rows shown per day before "+N mais". */
const PER_DAY = 3;

const movableInMonth = (item: CalItem) => item.kind === "event" || (item.kind === "deadline" && Boolean(item.issueId));

/**
 * Mês: 6 weeks; each day lists its first items as rows (all day first, then
 * by time: the owner's face, the time, the name) and "+N mais" opens the rest
 * in a popover. A routine's runs are rows like the rest. Events and task
 * deadlines can be dragged onto another day cell to reschedule (UI 2.0).
 */
export function MonthView({
  days,
  month,
  items,
  today,
  now,
  focusDay,
  openKey,
  onOpenKey,
  details,
  onFocusDay,
  onMoveDay,
}: {
  days: Date[];
  month: number;
  items: CalItem[];
  today: Date;
  now: Date;
  focusDay: Date;
  openKey: string | null;
  onOpenKey: (key: string | null) => void;
  details: (item: CalItem) => ReactNode;
  onFocusDay: (d: Date) => void;
  onMoveDay?: (item: CalItem, targetDay: Date) => void;
}) {
  const { t, i18n } = useTranslation();
  const weekdays = days.slice(0, 7);
  const dragging = useRef<CalItem | null>(null);
  const [dropDay, setDropDay] = useState<string | null>(null);

  const endDrag = () => {
    dragging.current = null;
    setDropDay(null);
  };

  const onChipDragStart = (item: CalItem) => (e: DragEvent<HTMLButtonElement>) => {
    dragging.current = item;
    e.dataTransfer.effectAllowed = "move";
    e.dataTransfer.setData("application/x-vortoone-cal-item", item.key);
    onOpenKey(null);
  };

  const onCellDragOver = (ymd: string) => (e: DragEvent<HTMLDivElement>) => {
    if (!onMoveDay || !dragging.current) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "move";
    if (dropDay !== ymd) setDropDay(ymd);
  };

  const onCellDragLeave = (ymd: string) => (e: DragEvent<HTMLDivElement>) => {
    if (dropDay !== ymd) return;
    const related = e.relatedTarget;
    if (related instanceof Node && e.currentTarget.contains(related)) return;
    setDropDay(null);
  };

  const onCellDrop = (targetDay: Date) => (e: DragEvent<HTMLDivElement>) => {
    const item = dragging.current;
    endDrag();
    if (!onMoveDay || !item) return;
    e.preventDefault();
    if (sameDay(item.start, targetDay)) return;
    onMoveDay(item, targetDay);
  };

  const row = (e: DayEntry) => {
    const draggable = Boolean(onMoveDay && movableInMonth(e.item));
    return (
      <EventChip
        key={e.key}
        item={e.item}
        variant="line"
        now={now}
        day={e.day}
        open={openKey === e.key}
        onOpenChange={(o) => onOpenKey(o ? e.key : null)}
        details={details(e.item)}
        draggable={draggable}
        onDragStart={draggable ? onChipDragStart(e.item) : undefined}
        onDragEnd={draggable ? endDrag : undefined}
      />
    );
  };
  return (
    <section className="cal-month" aria-label={t("calendar.grid")}>
      <div className="cal-month__head">
        {weekdays.map((d) => (
          <span key={calendarYmd(d)} className="small muted">
            {new Intl.DateTimeFormat(i18n.language, { weekday: "short", timeZone: "UTC" }).format(d).replace(/\.$/, "")}
          </span>
        ))}
      </div>
      <div className="cal-month__grid">
        {days.map((d) => {
          const ymd = calendarYmd(d);
          const list = dayEntries(items, d);
          const rest = list.length - PER_DAY;
          return (
            // biome-ignore lint/a11y/noStaticElementInteractions: month day cell is a drop target for drag-rescheduling
            <div
              key={ymd}
              className="cal-month__cell"
              data-day={ymd}
              data-other={d.getUTCMonth() !== month || undefined}
              data-today={sameDay(d, today) || undefined}
              data-drop={dropDay === ymd || undefined}
              onDragOver={onCellDragOver(ymd)}
              onDragLeave={onCellDragLeave(ymd)}
              onDrop={onCellDrop(d)}
            >
              <button
                type="button"
                className="cal-month__num tabular"
                aria-current={sameDay(d, today) ? "date" : undefined}
                aria-pressed={sameDay(d, focusDay)}
                aria-label={dayLabel(i18n.language, d)}
                onClick={() => onFocusDay(d)}
              >
                {d.getUTCDate()}
              </button>
              {list.slice(0, rest > 0 ? PER_DAY : list.length).map(row)}
              {rest > 0 && (
                <Popover
                  label={dayLabel(i18n.language, d)}
                  side="bottom"
                  className="cal-more"
                  trigger={
                    <button type="button" className="cal-month__more" aria-label={t("calendar.more", { count: rest })}>
                      <span className="cal-more-words">{t("calendar.more", { count: rest })}</span>
                      {/* Where the day is a column of faces, the count alone. */}
                      <span className="cal-more-count">+{rest}</span>
                    </button>
                  }
                >
                  <p className="cal-more__title">{dayLabel(i18n.language, d)}</p>
                  <div className="cal-more__list">{list.map(row)}</div>
                </Popover>
              )}
            </div>
          );
        })}
      </div>
    </section>
  );
}
