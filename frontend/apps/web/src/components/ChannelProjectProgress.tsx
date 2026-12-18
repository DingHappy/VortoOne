import { useEffect, useRef, useState } from "react";
import { keys, type LiveRun, type Message, runsInChannel } from "@vortoone/client";
import { channelProjectRows } from "@vortoone/client/lib/channel-project-progress";
import { progressRows, requestTitle } from "@vortoone/client/lib/channel-run-progress";
import { ChannelRunRow } from "@/components/ChannelRunProgress";
import { channelWorkRefreshMs, channelWorkRows, reviewCount } from "@vortoone/client/lib/channel-work-rows";
import { Icon } from "@vortoone/ui";
import { Link } from "@tanstack/react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { useApi } from "@/api/context";
import { useOrg } from "@/components/org-context";
import { useDirectory } from "@/hooks/useDirectory";
import { reconcileChannelRuns, useLiveStore, useStreams } from "@/realtime/context";
import "./channel-project-progress.css";

const sameRuns = (a: LiveRun[], b: LiveRun[]) => a.length === b.length && a.every((r, i) => r === b[i]);

/**
 * The channel's work under way (or a thread's): its runs, and its assignments' phases from the board. Read only; what
 * keeps it fresh is `ChannelProjectSync`'s.
 */
export function useChannelWork(channel: string, thread?: string) {
  const { org, me } = useOrg();
  const api = useApi();
  const runs = useStreams(s => runsInChannel(s, channel).filter(r => !!r.projectWork || !!r.runProgress), sameRuns);
  const rows = channelProjectRows(runs, channel, thread);
  const observed = progressRows(runs, channel, thread);
  const board = useQuery({
    queryKey: keys.channelBoard(org.id, channel, me.user.id),
    queryFn: ({ signal }) => api.chat.board(org.id, channel, signal),
    staleTime: 5_000,
    gcTime: 0,
    retry: false,
    // Refresh pending decisions made on another device. Idle channels don't poll.
    refetchInterval: query => query.state.status === "success" &&
      channelWorkRefreshMs(query.state.data?.items ?? [], thread),
  });
  const shown = new Set(observed.map(r => r.projectWork?.issueNumber));
  const work = [
    ...observed,
    ...channelWorkRows(rows, board.isError ? [] : board.data?.items ?? [], thread).filter(r => !shown.has(r.issueNumber)),
  ];
  return { rows, active: rows.length > 0 || observed.length > 0, board, work };
}

/**
 * What keeps the channel's work and its conversation fresh while it is open (a run's progress, a delivery's state, the
 * messages a local channel gets with no socket event). Draws nothing: where the rows are shown is the caller's (the
 * conversation's strip in a thread, the work panel in a channel, UI 2.0 decision 8).
 */
export function ChannelProjectSync({ channel, thread }: { channel: string; thread?: string }) {
  const { org, me } = useOrg();
  const api = useApi();
  const live = useLiveStore();
  const qc = useQueryClient();
  const { rows, active, board } = useChannelWork(channel, thread);
  // The initial snapshot and mention acknowledgements seed the store. Refresh only
  // while a visible assignment is running. A channel and its side panel share reads.
  useQuery({
    queryKey: ["org", org.id, "channel", channel, "project-progress", me.user.id],
    enabled: active,
    queryFn: () => reconcileChannelRuns(api, live, org.id, channel),
    refetchInterval: 2_500,
    staleTime: 2_000,
    gcTime: 0,
    retry: false,
  });
  // A local channel can receive the final reply without a socket event. Refresh
  // its messages and issue only on a transition, never on each board read.
  const previousDrafts = useRef(new Map<string, string>());
  useEffect(() => {
    if (!board.data) return;
    const next = new Map<string, string>();
    const topics = new Set<string>();
    let changed = false;
    for (const item of board.data.items) {
      if (!item.textDelivery || !item.issueNumber) continue;
      // Source edits can withdraw the draft's figures without changing its revision.
      const stamp = [item.state, item.pendingAdditions, item.deliveryRevision, item.reviewConcerns].join(":");
      next.set(item.id, stamp);
      if (!previousDrafts.current.has(item.id) || previousDrafts.current.get(item.id) === stamp) continue;
      changed = true;
      const topic = item.threadId || item.messageId;
      if (topic) topics.add(topic);
    }
    previousDrafts.current = next;
    if (!changed) return;
    void qc.invalidateQueries({ queryKey: keys.issues(org.id) });
    void qc.invalidateQueries({ queryKey: keys.channelThreads(org.id, channel, "all") });
    void qc.invalidateQueries({ queryKey: keys.messages(org.id, channel), exact: true });
    for (const id of topics) void qc.invalidateQueries({ queryKey: keys.thread(org.id, channel, id) });
  }, [board.data, qc, org.id, channel]);
  const previous = useRef<number[]>([]);
  const numbers = rows.map(row => row.issueNumber).join(",");
  useEffect(() => {
    const next = numbers ? numbers.split(",").map(Number) : [];
    const changed = [...previous.current, ...next].filter(n => next.includes(n) !== previous.current.includes(n));
    previous.current = next;
    if (changed.length === 0) return;
    void qc.invalidateQueries({ queryKey: keys.channelBoard(org.id, channel, me.user.id) });
    void qc.invalidateQueries({ queryKey: keys.issues(org.id) });
    for (const n of changed) void qc.invalidateQueries({ queryKey: keys.issue(org.id, n) });
  }, [numbers, qc, org.id, channel, me.user.id]);
  return null;
}

/** The work under way on top of a conversation with no work panel (a thread's): its first rows, the rest on demand. */
export function ChannelProjectProgress({ channel, thread, messages }: {
  channel: string; thread?: string; messages?: Message[];
}) {
  const { t } = useTranslation();
  const [expanded, setExpanded] = useState(false);
  const { work } = useChannelWork(channel, thread);
  const limit = thread ? 1 : 2;
  return (
    <>
      <ChannelProjectSync channel={channel} thread={thread} />
      {work.length > 0 && (
        <div className="channel-project-progress small">
          <ChannelProjectRows channel={channel} thread={thread} messages={messages} limit={expanded ? undefined : limit} />
          {work.length > limit && <button type="button" className="channel-project-progress__more"
            aria-expanded={expanded} onClick={() => setExpanded(value => !value)}>
            {expanded ? t("projectProgress.less") : t("projectProgress.more", { total: work.length })}
            <Icon name={expanded ? "chevronUp" : "chevronDown"} size={14} />
          </button>}
        </div>
      )}
    </>
  );
}

/** The work under way, a row each: a run with its steps, or an assignment at its phase (opens its task). */
export function ChannelProjectRows({ channel, thread, messages, limit }: {
  channel: string; thread?: string; messages?: Message[]; limit?: number;
}) {
  const { org } = useOrg();
  const dir = useDirectory(org.id);
  const { t } = useTranslation();
  const { work } = useChannelWork(channel, thread);
  return (
    <div aria-live="polite" aria-relevant="additions text">
      {(limit === undefined ? work : work.slice(0, limit)).map(row => {
        if ("runId" in row) {
          const source = messages?.find(m => m.id === row.triggerMessageId && m.channelId === channel);
          const agent = dir.anyAgent(row.agentId);
          return <ChannelRunRow key={row.runId} run={row} request={requestTitle(source?.body, agent?.handle)}
            name={agent?.name ?? t("channel.unknownAgent")} />;
        }
        const review = row.phase === "review";
        const count = review ? reviewCount(row) : 0;
        const agent = "agentId" in row ? dir.anyAgent(row.agentId)?.name : row.assigneeName;
        const status = !review ? t(`projectProgress.${row.phase}`)
          : count
            ? t("projectProgress.checkRequirements", { count, version: row.revision })
            : t(`projectProgress.${row.reviewHint ?? "review"}`, { version: row.revision });
        return (
          <Link key={row.issueNumber} className="channel-project-progress__row" data-phase={row.phase}
            to="/org/$orgId/issues/$number" params={{ orgId: org.id, number: String(row.issueNumber) }}>
            <span className="channel-project-progress__icon">
              <Icon name={review ? "document" : row.phase === "queued" ? "clock" : "waiting"} size={16} />
            </span>
            <span className="channel-project-progress__title" title={row.title}>
              <span>#{row.issueNumber}</span> {row.title}
            </span>
            <span className="channel-project-progress__phase">
              {agent && <span>{agent}</span>}
              <strong>{status}</strong>
            </span>
            <Icon name="chevronRight" size={14} />
          </Link>
        );
      })}
    </div>
  );
}
