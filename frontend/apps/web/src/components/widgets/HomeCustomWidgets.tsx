import { useChannels, useIssues, useRoutines, useWorkingRuns } from "@vortoone/client";
import { WORKING_POLL_MS } from "@vortoone/client/lib/working";
import { Button, Chip, Dialog, DialogBody, Icon, type IconName } from "@vortoone/ui";
import { Link } from "@tanstack/react-router";
import { useMemo, useSyncExternalStore } from "react";
import { useTranslation } from "react-i18next";
import { useDirectory } from "@/hooks/useDirectory";
import { STORAGE_KEYS, storage } from "@/lib/storage";
import "./home-widgets.css";

export type CustomWidgetKind = "tasks" | "routines" | "channels" | "team" | "memo";

export interface HomeCustomWidget {
  id: string;
  kind: CustomWidgetKind;
  span: 1 | 2;
  note?: string;
}

const EVENT = "vortoone:home-widgets-changed";
const CATALOG: readonly { kind: CustomWidgetKind; icon: IconName; defaultSpan: 1 | 2 }[] = [
  { kind: "tasks", icon: "issues", defaultSpan: 2 },
  { kind: "routines", icon: "routines", defaultSpan: 2 },
  { kind: "channels", icon: "channel", defaultSpan: 2 },
  { kind: "team", icon: "agent", defaultSpan: 2 },
  { kind: "memo", icon: "edit", defaultSpan: 2 },
];

const VALID_KINDS = new Set<string>(CATALOG.map((c) => c.kind));
const EMPTY: HomeCustomWidget[] = [];
const snapCache = new Map<string, { raw: string | null; list: HomeCustomWidget[] }>();

function storageKey(userId: string, orgId: string) {
  return `${STORAGE_KEYS.homeWidgets}.${userId}.${orgId}`;
}

function parseList(raw: string | null): HomeCustomWidget[] {
  if (!raw) return EMPTY;
  try {
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return EMPTY;
    const out: HomeCustomWidget[] = [];
    for (const item of parsed) {
      if (!item || typeof item !== "object") continue;
      if (typeof item.id !== "string" || !VALID_KINDS.has(item.kind)) continue;
      out.push({
        id: item.id,
        kind: item.kind as CustomWidgetKind,
        span: item.span === 1 ? 1 : 2,
        note: typeof item.note === "string" ? item.note : undefined,
      });
    }
    return out;
  } catch {
    return EMPTY;
  }
}

function getSnapshot(key: string): HomeCustomWidget[] {
  const raw = storage.get(key);
  const prev = snapCache.get(key);
  if (prev && prev.raw === raw) return prev.list;
  const list = parseList(raw);
  snapCache.set(key, { raw, list });
  return list;
}

function writeList(key: string, next: HomeCustomWidget[]) {
  const raw = JSON.stringify(next);
  storage.set(key, raw);
  snapCache.set(key, { raw, list: next });
  if (typeof window !== "undefined") window.dispatchEvent(new Event(EVENT));
}

function subscribe(onChange: () => void) {
  if (typeof window === "undefined") return () => {};
  const onStorage = (e: StorageEvent) => {
    if (e.key?.startsWith(STORAGE_KEYS.homeWidgets)) onChange();
  };
  window.addEventListener(EVENT, onChange);
  window.addEventListener("storage", onStorage);
  return () => {
    window.removeEventListener(EVENT, onChange);
    window.removeEventListener("storage", onStorage);
  };
}

export function useHomeCustomWidgets(userId: string, orgId: string) {
  const key = storageKey(userId, orgId);
  const widgets = useSyncExternalStore(
    subscribe,
    () => getSnapshot(key),
    () => EMPTY,
  );
  const add = (kind: CustomWidgetKind) => {
    const spec = CATALOG.find((c) => c.kind === kind);
    const id = `${kind}-${Date.now().toString(36)}`;
    writeList(key, [...widgets, { id, kind, span: spec?.defaultSpan ?? 2 }]);
  };
  const remove = (id: string) => {
    writeList(
      key,
      widgets.filter((w) => w.id !== id),
    );
  };
  const toggleSpan = (id: string) => {
    writeList(
      key,
      widgets.map((w) => (w.id === id ? { ...w, span: w.span === 2 ? 1 : 2 } : w)),
    );
  };
  const move = (id: string, delta: -1 | 1) => {
    const i = widgets.findIndex((w) => w.id === id);
    const j = i + delta;
    if (i < 0 || j < 0 || j >= widgets.length) return;
    const next = [...widgets];
    const current = next[i];
    const target = next[j];
    if (!current || !target) return;
    next[i] = target;
    next[j] = current;
    writeList(key, next);
  };
  const updateNote = (id: string, note: string) => {
    writeList(
      key,
      widgets.map((w) => (w.id === id ? { ...w, note } : w)),
    );
  };
  return { widgets, add, remove, toggleSpan, move, updateNote };
}

export function HomeCustomWidgetPicker({
  open,
  onClose,
  onPick,
}: {
  open: boolean;
  onClose: () => void;
  onPick: (kind: CustomWidgetKind) => void;
}) {
  const { t } = useTranslation();
  return (
    <Dialog
      open={open}
      onOpenChange={(o) => !o && onClose()}
      title={t("homeWidgets.pickerTitle")}
      description={t("homeWidgets.pickerDesc")}
      closeLabel={t("common.close")}
      width={540}
    >
      <DialogBody>
        <div className="hw-picker">
          {CATALOG.map((item) => (
            <button
              key={item.kind}
              type="button"
              className="hw-picker__item"
              onClick={() => {
                onPick(item.kind);
                onClose();
              }}
            >
              <span className="hw-picker__head">
                <Icon name={item.icon} size={16} />
                <span>{t(`homeWidgets.kinds.${item.kind}.title`)}</span>
              </span>
              <span className="hw-picker__desc">{t(`homeWidgets.kinds.${item.kind}.desc`)}</span>
            </button>
          ))}
        </div>
      </DialogBody>
    </Dialog>
  );
}

export function HomeCustomWidgetGrid({
  orgId,
  widgets,
  arranging,
  onMove,
  onToggleSpan,
  onRemove,
  onUpdateNote,
}: {
  orgId: string;
  widgets: HomeCustomWidget[];
  arranging: boolean;
  onMove: (id: string, delta: -1 | 1) => void;
  onToggleSpan: (id: string) => void;
  onRemove: (id: string) => void;
  onUpdateNote: (id: string, note: string) => void;
}) {
  if (widgets.length === 0) return null;
  return (
    <div className="hw-grid">
      {widgets.map((w, idx) => (
        <CustomWidgetCard
          key={w.id}
          orgId={orgId}
          widget={w}
          arranging={arranging}
          canLeft={idx > 0}
          canRight={idx < widgets.length - 1}
          onLeft={() => onMove(w.id, -1)}
          onRight={() => onMove(w.id, 1)}
          onToggleSpan={() => onToggleSpan(w.id)}
          onRemove={() => onRemove(w.id)}
          onUpdateNote={(note) => onUpdateNote(w.id, note)}
        />
      ))}
    </div>
  );
}

function CustomWidgetCard({
  orgId,
  widget,
  arranging,
  canLeft,
  canRight,
  onLeft,
  onRight,
  onToggleSpan,
  onRemove,
  onUpdateNote,
}: {
  orgId: string;
  widget: HomeCustomWidget;
  arranging: boolean;
  canLeft: boolean;
  canRight: boolean;
  onLeft: () => void;
  onRight: () => void;
  onToggleSpan: () => void;
  onRemove: () => void;
  onUpdateNote: (note: string) => void;
}) {
  const { t } = useTranslation();
  const icon = CATALOG.find((c) => c.kind === widget.kind)?.icon ?? "grid";
  return (
    <article className="hw-card" data-span={widget.span}>
      <div className="hw-card__head">
        <span className="hw-card__title">
          <Icon name={icon} size={16} />
          <span>{t(`homeWidgets.kinds.${widget.kind}.title`)}</span>
        </span>
        <div className="hw-card__acts">
          {arranging ? (
            <>
              <Button
                size="sm"
                variant="ghost"
                iconOnly
                icon="chevronLeft"
                aria-label={t("homeWidgets.moveEarlier")}
                disabled={!canLeft}
                onClick={onLeft}
              />
              <Button
                size="sm"
                variant="ghost"
                iconOnly
                icon="chevronRight"
                aria-label={t("homeWidgets.moveLater")}
                disabled={!canRight}
                onClick={onRight}
              />
              <Button size="sm" variant="ghost" onClick={onToggleSpan}>
                {widget.span === 2 ? "M" : "S"}
              </Button>
              <Button
                size="sm"
                variant="ghost"
                iconOnly
                icon="trash"
                aria-label={t("homeWidgets.remove")}
                onClick={onRemove}
              />
            </>
          ) : (
            <WidgetHeaderLink orgId={orgId} kind={widget.kind} />
          )}
        </div>
      </div>
      {widget.kind === "tasks" && <TasksPulseBody orgId={orgId} />}
      {widget.kind === "routines" && <RoutinesHealthBody orgId={orgId} />}
      {widget.kind === "channels" && <ActiveChannelsBody orgId={orgId} />}
      {widget.kind === "team" && <TeamPulseBody orgId={orgId} />}
      {widget.kind === "memo" && (
        <textarea
          className="hw-memo"
          aria-label={t("homeWidgets.kinds.memo.title")}
          placeholder={t("homeWidgets.memoPlaceholder")}
          value={widget.note ?? ""}
          onChange={(e) => onUpdateNote(e.target.value)}
        />
      )}
    </article>
  );
}

function WidgetHeaderLink({ orgId, kind }: { orgId: string; kind: CustomWidgetKind }) {
  const { t } = useTranslation();
  if (kind === "tasks") {
    return (
      <Link className="hw-card__link" to="/org/$orgId/issues" params={{ orgId }}>
        {t("home.seeAll")}
      </Link>
    );
  }
  if (kind === "routines") {
    return (
      <Link className="hw-card__link" to="/org/$orgId/routines" params={{ orgId }}>
        {t("home.seeAll")}
      </Link>
    );
  }
  if (kind === "team") {
    return (
      <Link className="hw-card__link" to="/org/$orgId/team" params={{ orgId }}>
        {t("home.seeAll")}
      </Link>
    );
  }
  return null;
}

function TasksPulseBody({ orgId }: { orgId: string }) {
  const { t } = useTranslation();
  const issues = useIssues(orgId);
  const stats = useMemo(() => {
    const list = (issues.data ?? []).filter((i) => i.status !== "done" && i.status !== "canceled");
    const today = new Date().toISOString().slice(0, 10);
    return {
      p0: list.filter((i) => i.priority === "urgent").length,
      p1: list.filter((i) => i.priority === "high").length,
      inProgress: list.filter((i) => i.status === "in_progress").length,
      overdue: list.filter((i) => Boolean(i.dueDate && i.dueDate < today)).length,
    };
  }, [issues.data]);
  return (
    <div className="hw-stats">
      <div className="hw-stat" data-tone={stats.p0 > 0 ? "danger" : undefined}>
        <span className="hw-stat__val">{stats.p0}</span>
        <span className="hw-stat__label">{t("issues.priority.urgent")}</span>
      </div>
      <div className="hw-stat" data-tone={stats.p1 > 0 ? "warn" : undefined}>
        <span className="hw-stat__val">{stats.p1}</span>
        <span className="hw-stat__label">{t("issues.priority.high")}</span>
      </div>
      <div className="hw-stat">
        <span className="hw-stat__val">{stats.inProgress}</span>
        <span className="hw-stat__label">{t("homeWidgets.metrics.inProgress")}</span>
      </div>
      <div className="hw-stat" data-tone={stats.overdue > 0 ? "danger" : undefined}>
        <span className="hw-stat__val">{stats.overdue}</span>
        <span className="hw-stat__label">{t("homeWidgets.metrics.overdue")}</span>
      </div>
    </div>
  );
}

function RoutinesHealthBody({ orgId }: { orgId: string }) {
  const { t } = useTranslation();
  const routines = useRoutines(orgId);
  const stats = useMemo(() => {
    const list = routines.data ?? [];
    return {
      active: list.filter((r) => r.active && r.state !== "failing").length,
      failing: list.filter((r) => r.state === "failing" || r.failuresInRow > 0).length,
      paused: list.filter((r) => !r.active && r.trigger.type !== "once").length,
      guarded: list.filter((r) => r.access === "read").length,
    };
  }, [routines.data]);
  return (
    <div className="hw-stats">
      <div className="hw-stat" data-tone={stats.active > 0 ? "ok" : undefined}>
        <span className="hw-stat__val">{stats.active}</span>
        <span className="hw-stat__label">{t("homeWidgets.metrics.activeRoutines")}</span>
      </div>
      <div className="hw-stat" data-tone={stats.failing > 0 ? "danger" : undefined}>
        <span className="hw-stat__val">{stats.failing}</span>
        <span className="hw-stat__label">{t("homeWidgets.metrics.failingRoutines")}</span>
      </div>
      <div className="hw-stat">
        <span className="hw-stat__val">{stats.paused}</span>
        <span className="hw-stat__label">{t("homeWidgets.metrics.pausedRoutines")}</span>
      </div>
      <div className="hw-stat">
        <span className="hw-stat__val">{stats.guarded}</span>
        <span className="hw-stat__label">{t("routines.safety.readOnly")}</span>
      </div>
    </div>
  );
}

function ActiveChannelsBody({ orgId }: { orgId: string }) {
  const { t } = useTranslation();
  const channels = useChannels(orgId);
  const top = useMemo(() => {
    return [...(channels.data ?? [])]
      .filter((c) => c.isMember)
      .sort((a, b) => (b.mentionCount ?? 0) - (a.mentionCount ?? 0) || (b.unreadCount ?? 0) - (a.unreadCount ?? 0))
      .slice(0, 4);
  }, [channels.data]);
  if (top.length === 0) return <p className="hw-empty">{t("homeWidgets.channelsEmpty")}</p>;
  return (
    <ul className="hw-list">
      {top.map((c) => (
        <li key={c.id}>
          <Link className="hw-list__link" to="/org/$orgId/c/$channelId" params={{ orgId, channelId: c.id }}>
            <span className="hw-list__name">{c.name}</span>
            {(c.mentionCount ?? 0) > 0 ? (
              <Chip tone="waiting">@{c.mentionCount}</Chip>
            ) : (c.unreadCount ?? 0) > 0 ? (
              <Chip tone="info">{c.unreadCount}</Chip>
            ) : null}
          </Link>
        </li>
      ))}
    </ul>
  );
}

function TeamPulseBody({ orgId }: { orgId: string }) {
  const { t } = useTranslation();
  const dir = useDirectory(orgId);
  const runs = useWorkingRuns(orgId, true, WORKING_POLL_MS);
  const workingCount = useMemo(() => {
    const ids = new Set((runs.data ?? []).map((r) => r.agentId));
    return ids.size;
  }, [runs.data]);
  return (
    <div className="hw-stats">
      <div className="hw-stat" data-tone={workingCount > 0 ? "ok" : undefined}>
        <span className="hw-stat__val">{workingCount}</span>
        <span className="hw-stat__label">{t("homeWidgets.metrics.workingAgents")}</span>
      </div>
      <div className="hw-stat">
        <span className="hw-stat__val">{dir.agents.length}</span>
        <span className="hw-stat__label">{t("sidebarTabs.agents")}</span>
      </div>
      <div className="hw-stat">
        <span className="hw-stat__val">{dir.members.length}</span>
        <span className="hw-stat__label">{t("sidebarTabs.members")}</span>
      </div>
      <div className="hw-stat">
        <span className="hw-stat__val">{Math.max(0, dir.agents.length - workingCount)}</span>
        <span className="hw-stat__label">{t("homeWidgets.metrics.idleAgents")}</span>
      </div>
    </div>
  );
}
