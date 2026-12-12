import { useEffect, useRef } from "react";
import { keys, type LiveRun, runsInChannel } from "@vortoone/client";
import { channelProjectRows } from "@vortoone/client/lib/channel-project-progress";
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

export function ChannelProjectProgress({ channel, thread }: { channel: string; thread?: string }) {
  const { org, me } = useOrg();
  const dir = useDirectory(org.id);
  const { t } = useTranslation();
  const api = useApi();
  const live = useLiveStore();
  const qc = useQueryClient();
  const runs = useStreams(s => runsInChannel(s, channel).filter(r => !!r.projectWork), sameRuns);
  const rows = channelProjectRows(runs, channel, thread);
  const active = rows.length > 0;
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
  if (!active) return null;
  return (
    <div className="channel-project-progress small" aria-live="polite">
      {rows.map(row => (
        <Link key={row.issueNumber} className="channel-project-progress__row" to="/org/$orgId/issues/$number"
          params={{ orgId: org.id, number: String(row.issueNumber) }}>
          <Icon name={row.phase === "queued" ? "clock" : "waiting"} size={16} />
          <strong>#{row.issueNumber}</strong>
          <span className="channel-project-progress__title">{row.title}</span>
          <span className="channel-project-progress__phase">
            {dir.anyAgent(row.agentId)?.name ?? t("channel.unknownAgent")} · {t(`projectProgress.${row.phase}`)}
          </span>
        </Link>
      ))}
    </div>
  );
}
