import type { ChannelBoard, ChannelBoardItem, Message } from "@vortoone/client";
import { reviewCount } from "@vortoone/client/lib/channel-work-rows";
import { formatFullDate, relativeTime } from "@vortoone/client/lib/format";
import { Button, Chip, type ChipTone, EmptyState, Icon, type IconName, TabPanel, Tabs } from "@vortoone/ui";
import { Link } from "@tanstack/react-router";
import { type ReactNode, useState } from "react";
import { useTranslation } from "react-i18next";
import { useEscClose } from "@/hooks/useEscClose";
import { ErrorState, LoadingList } from "./Loading";
import { SidePanel } from "./SidePanel";
import { ChannelAgreements } from "./ChannelAgreements";
import { ChannelProjectRows, useChannelWork } from "./ChannelProjectProgress";
import { useOrg } from "./org-context";
import { WorkProgressActions } from "./WorkProgressActions";
import "./channel-task-board.css";
import "./threads/threads.css";

const GROUPS = ["pending", "running", "finished"] as const;
type Group = (typeof GROUPS)[number];

const STATE = {
  todo: { group: "pending", icon: "clock", tone: "neutral" },
  in_progress: { group: "running", icon: "waiting", tone: "info" },
  in_review: { group: "pending", icon: "approve", tone: "waiting" },
  paused: { group: "pending", icon: "pause", tone: "neutral" },
  done: { group: "finished", icon: "check", tone: "done" },
  failed: { group: "finished", icon: "alert", tone: "neutral" },
  canceled: { group: "finished", icon: "stop", tone: "neutral" },
} satisfies Record<ChannelBoardItem["state"], { group: Group; icon: IconName; tone: ChipTone }>;

/** The work panel's tabs (UI 2.0 decision 8). */
type WorkTab = "tasks" | "progress" | "review" | "rules";

type OpenSource = {
  onOpenThread: (threadId: string) => void;
  onOpenTask: (issueNumber: number) => void;
  onOpenMessage?: (messageId: string, threadId?: string) => void;
};

export interface ChannelTaskBoardProps extends OpenSource {
  channelName: string;
  channelId: string;
  agreements?: ChannelBoard["agreements"];
  items: readonly ChannelBoardItem[] | undefined;
  context?: ChannelBoard["context"];
  hasMore?: boolean;
  /** The conversation's messages: a run's row in Progress names what it was asked. */
  messages?: Message[];
  loading?: boolean;
  refreshing?: boolean;
  error?: boolean;
  onRefresh: () => void;
  onClose: () => void;
}

/**
 * Channel work (UI 2.0 decision 8): what the channel has under way, beside its conversation, so the conversation's
 * middle is only its messages. Tasks (the tasks and runs associated with it, and its topics), Progress (the work
 * under way, which was a strip over the conversation), Review and delivery (what waits for a review), Agreements
 * (what its agents follow, and the shared background). Read-only, as the board was.
 */
export function ChannelTaskBoard({
  channelName,
  channelId,
  agreements,
  items,
  context,
  hasMore,
  messages,
  loading,
  refreshing,
  error,
  onRefresh,
  onClose,
  ...openSource
}: ChannelTaskBoardProps) {
  const { t, i18n } = useTranslation();
  const { org } = useOrg();
  useEscClose(onClose);
  const [tab, setTab] = useState<WorkTab>("tasks");
  const { work } = useChannelWork(channelId);
  const grouped: Record<Group, ChannelBoardItem[]> = { pending: [], running: [], finished: [] };
  const visibleItems = error ? undefined : items;
  for (const item of visibleItems ?? []) grouped[STATE[item.state].group].push(item);
  const reviewing = (visibleItems ?? []).filter((item) => item.state === "in_review");
  const numbers = new Intl.NumberFormat(i18n.language);
  const busy = Boolean(loading || refreshing);
  const title = t("channelWork.title");
  const count = (n: number) => n || undefined;
  // What the board's read gives each tab but Progress: its loading, its error, else the tab's own.
  const fromBoard = (body: ReactNode) => (
    <div className="channel-task-board__body" aria-busy={busy || undefined}>
      {loading && !error && !visibleItems && <LoadingList count={3} avatar={false} />}
      {error && <ErrorState onRetry={onRefresh} />}
      {visibleItems && body}
    </div>
  );

  return (
    <SidePanel className="channel-task-board" label={title} onClose={onClose}>
      <header className="channel__header thread-head thread-head--panel channel-task-board__head">
        <div className="thread-head__text">
          <h2 className="channel__title">{title}</h2>
          <p className="channel-task-board__channel ac-iconline">
            <Icon name="channel" size={14} />
            <span>{channelName}</span>
          </p>
        </div>
        <Button
          size="sm"
          variant="ghost"
          iconOnly
          icon="refresh"
          loading={busy}
          aria-label={t(busy ? "common.refreshing" : "channelWork.refresh")}
          title={t("channelWork.refresh")}
          onClick={onRefresh}
        />
        <Button size="sm" variant="ghost" iconOnly icon="close" aria-label={t("common.close")} onClick={onClose} />
      </header>

      <Tabs
        value={tab}
        onValueChange={setTab}
        label={t("channelWork.tabs.label")}
        items={[
          { value: "tasks", label: t("channelWork.tabs.tasks"), count: count(grouped.pending.length + grouped.running.length) },
          { value: "progress", label: t("channelWork.tabs.progress"), count: count(work.length) },
          { value: "review", label: t("channelWork.tabs.review"), count: count(reviewing.length) },
          { value: "rules", label: t("channelWork.tabs.rules"), count: count(agreements?.length ?? 0) },
        ]}
      >
        <TabPanel value="tasks">
          {fromBoard(
            <>
              <dl className="channel-task-board__counts">
                {GROUPS.map((group) => (
                  <div key={group}>
                    <dt>{t(`channelBoard.group.${group}`)}</dt>
                    <dd>{numbers.format(grouped[group].length)}</dd>
                  </div>
                ))}
              </dl>
              {visibleItems?.length === 0 ? (
                <EmptyState size="panel" icon="list" title={t("channelBoard.emptyTitle")}>
                  {t("channelBoard.emptyBody")}
                </EmptyState>
              ) : (
                GROUPS.map((group) => grouped[group].length > 0 && (
                  <section className="channel-task-board__group" key={group}>
                    <h3>{t(`channelBoard.group.${group}`)}</h3>
                    <ChannelTaskList items={grouped[group]} channelId={channelId} {...openSource} />
                  </section>
                ))
              )}
              {hasMore && <p className="channel-task-board__limit">{t("channelBoard.recentOnly")}</p>}
              {/* A task's discussion is a topic (UI 2.0 decision 5): this channel's, on the topics' page. */}
              <Link
                to="/org/$orgId/threads"
                params={{ orgId: org.id }}
                search={{ channel: channelId }}
                className="ac-btn ac-btn--ghost channel-task-board__topics"
              >
                <Icon name="thread" />
                <span>{t("channelWork.topics")}</span>
                <Icon name="chevronRight" size={14} />
              </Link>
            </>,
          )}
        </TabPanel>
        <TabPanel value="progress">
          <div className="channel-task-board__body">
            {work.length > 0 ? (
              <div className="channel-project-progress channel-task-board__progress small">
                <ChannelProjectRows channel={channelId} messages={messages} />
              </div>
            ) : (
              <EmptyState size="panel" icon="waiting" title={t("channelWork.progressEmpty")} />
            )}
          </div>
        </TabPanel>
        <TabPanel value="review">
          {fromBoard(
            reviewing.length > 0 ? (
              <ChannelTaskList items={reviewing} channelId={channelId} {...openSource} />
            ) : (
              <EmptyState size="panel" icon="approve" title={t("channelWork.reviewEmpty")} />
            ),
          )}
        </TabPanel>
        <TabPanel value="rules">
          {fromBoard(
            <>
              {agreements?.length ? (
                <ChannelAgreements channelId={channelId} entries={agreements} onOpenMessage={openSource.onOpenMessage} />
              ) : (
                <EmptyState size="panel" icon="document" title={t("channelWork.rulesEmpty")} />
              )}
              {context && (
                <details className="channel-task-board__context">
                  <summary>{t("channelBoard.sharedContext")}</summary>
                  {context.background && <p>{context.background}</p>}
                  {context.memories?.length ? (
                    <ul>{context.memories.map((fact, index) => <li key={index}>{fact}</li>)}</ul>
                  ) : null}
                  <p className="small muted">{t("channelBoard.contextHint")}</p>
                </details>
              )}
            </>,
          )}
        </TabPanel>
      </Tabs>
    </SidePanel>
  );
}

function ChannelTaskList({ items, channelId, ...openSource }: { items: ChannelBoardItem[]; channelId: string } & OpenSource) {
  return (
    <ul className="channel-task-board__list" role="list">
      {items.map((item) => <ChannelTaskRow key={item.id} item={item} channelId={channelId} {...openSource} />)}
    </ul>
  );
}

function ChannelTaskRow({
  item, channelId, onOpenThread, onOpenTask, onOpenMessage,
}: { item: ChannelBoardItem; channelId: string } & OpenSource) {
  const { t, i18n } = useTranslation();
  const { state, title, assigneeName, updatedAt, issueNumber, threadId, messageId, resultPreview } = item;
  const task = issueNumber != null ? {
    label: t("channelBoard.openTask"), onOpen: () => onOpenTask(issueNumber),
  } : undefined;
  const thread = threadId ? {
    label: t("channelBoard.openThread"), onOpen: () => onOpenThread(threadId),
  } : undefined;
  const message = messageId && onOpenMessage ? {
    label: t("channelBoard.openMessage"), onOpen: () => onOpenMessage(messageId, threadId),
  } : undefined;
  const actions = (task ? [task, message ?? thread] : [thread ?? message]).filter((action) => action !== undefined);
  const status = STATE[state];
  const hasTime = !item.textDelivery && Number.isFinite(Date.parse(updatedAt));
  const privateDraft = item.kind === "assignment" && !task;
  const count = task && item.kind === "assignment" && state === "in_review" &&
    item.deliveryRevision && item.deliveryRevision > 0 && Number.isSafeInteger(item.deliveryRevision) ? reviewCount(item) : 0;

  return (
    <li className="channel-task-board__row" data-state={state}>
      <div className="channel-task-board__row-head">
        <h4>{title}</h4>
        <Chip icon={status.icon} tone={status.tone}>
          {count ? t("projectProgress.checkRequirements", { count, version: item.deliveryRevision })
            : item.kind === "run" && state === "todo" ? t("channelBoard.queued") : t(`channelBoard.status.${state}`)}
        </Chip>
      </div>
      <div className="channel-task-board__row-meta">
        <span className="channel-task-board__row-actor">
          <span>{assigneeName ? t("channelBoard.assignee", { name: assigneeName }) : t("channelBoard.unassigned")}</span>
          {privateDraft && (
            <span className="ac-iconline"><Icon name="lock" size={14} />{t("channelBoard.privateDraft")}</span>
          )}
        </span>
        {hasTime && (
          <time dateTime={updatedAt} title={formatFullDate(i18n.language, updatedAt)}>
            {relativeTime(t, i18n.language, updatedAt)}
          </time>
        )}
      </div>
      {item.reviewer && item.reviewState && (
        <p className="small muted">{t("channelMessageTask.feedback", { name: item.reviewer })} · {t(`channelBoard.status.${item.reviewState}`)}</p>
      )}
      {(state === "done" || (state === "in_review" && !item.textDelivery)) && resultPreview && (
        <p className="channel-task-board__result">{resultPreview}</p>
      )}
      {actions.length > 0 && (
        <div className="channel-task-board__actions">
          {actions.map((action) => (
            <Button
              key={action.label}
              variant="link"
              className="channel-task-board__action"
              aria-label={t("channelBoard.openItem", { action: action.label, title })}
              onClick={action.onOpen}
            >
              {action.label}<Icon name="chevronRight" size={14} />
            </Button>
          ))}
        </div>
      )}
      {item.progressRecipientId && (
        <WorkProgressActions channelId={channelId} item={item} onOpenMessage={onOpenMessage} />
      )}
    </li>
  );
}
