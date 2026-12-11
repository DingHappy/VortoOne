import type { Mission } from "@vortoone/client";
import { useMissionDecisions, useMissionDeliveries, useMissionList } from "@vortoone/client";
import { relativeTime } from "@vortoone/client/lib/format";
import { Chip, GroupHeading, type IconName } from "@vortoone/ui";
import { Link } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";
import { AgentAvatar } from "@/components/AgentAvatar";
import { useOrg } from "@/components/org-context";
import { useDirectory } from "@/hooks/useDirectory";
import "./missions.css";

/**
 * Aprovações, for topic goals (ADR-038 step 7): the decisions and deliveries
 * that wait on you, each a link to its card in the topic. Only goals you own,
 * set or decide in (`status=waiting_you`). Drawn in the Approvals screen's
 * own language: rows.
 */
export function useMissionsWaitingYou() {
  const { org } = useOrg();
  const list = useMissionList(org.id, { status: "waiting_you", limit: 50 });
  const missions: Mission[] = (list.data?.missions ?? []).filter((m) => m.canAct);
  return { list, missions };
}

/** Goals with a decision or delivery waiting on you. */
export const missionsWaiting = (missions: Mission[]) =>
  missions.filter((m) => m.pending.decisions + m.pending.provisional + m.pending.deliveries > 0);

/** The search box: a goal matches by its title, a row by its text too. */
const hit = (query: string, ...texts: string[]) => !query || texts.join(" ").toLowerCase().includes(query);

/** "Esperando você em missões": one row per pending decision or delivery, linking to its card. */
export function MissionsWaitingList({ missions, query = "" }: { missions: Mission[]; query?: string }) {
  const { t } = useTranslation();
  const waiting = missionsWaiting(missions);
  if (waiting.length === 0) return null;
  return (
    <section className="ap-mi" aria-label={t("approvals.missions.waiting")}>
      <GroupHeading title={t("approvals.missions.waiting")} />
      <ul className="list-card ap-mi__list">
        {waiting.map((m) => (
          <MissionWaitingRows key={m.id} mission={m} query={query} />
        ))}
      </ul>
    </section>
  );
}

function MissionWaitingRows({ mission: m, query }: { mission: Mission; query: string }) {
  const { t, i18n } = useTranslation();
  const { org } = useOrg();
  const dir = useDirectory(org.id);
  const agentName = dir.agentById.get(m.agentId)?.name ?? "";
  const decisions = useMissionDecisions(org.id, m.pending.decisions + m.pending.provisional > 0 ? m.id : null);
  const deliveries = useMissionDeliveries(org.id, m.pending.deliveries > 0 ? m.id : null);
  const rows: { key: string; icon: IconName; kind: string; text: string; messageId: string | null; at: string }[] = [
    ...(decisions.data ?? [])
      .filter((d) => d.status !== "taken")
      .map((d) => ({
        key: `d:${d.id}`,
        icon: "waiting" as IconName,
        kind: d.status === "provisional" ? t("approvals.missions.provisional") : t("approvals.missions.decision"),
        text: d.question,
        messageId: d.messageId,
        at: d.createdAt,
      })),
    ...(deliveries.data ?? [])
      .filter((d) => d.status === "pending")
      .map((d) => ({
        key: `v:${d.id}`,
        icon: "checks" as IconName,
        kind: t("approvals.missions.delivery"),
        text: d.summary,
        messageId: d.messageId,
        at: d.createdAt,
      })),
  ].filter((row) => hit(query, row.text, m.title, agentName));
  return (
    <>
      {rows.map((row) => (
        <li key={row.key} className="ap-row ap-mi__row ac-mediarow ac-mediarow--row">
          <span className="ac-mediarow__face">
            <AgentAvatar agentId={m.agentId} name={agentName} size="sm" state="waiting" />
          </span>
          <span className="ac-mediarow__head">
            <b>{row.text}</b>
          </span>
          <span className="ac-mediarow__body ap-row__sub">
            {m.title} · {relativeTime(t, i18n.language, row.at)}
          </span>
          <div className="ap-row__end ac-mediarow__end ac-mediarow__end--wrap">
            <Chip icon={row.icon}>{row.kind}</Chip>
            <Link
              to="/org/$orgId/threads/$threadId"
              params={{ orgId: org.id, threadId: m.threadId }}
              search={row.messageId ? { m: row.messageId } : {}}
              className="ac-btn ac-btn--sm"
            >
              {t("approvals.missions.open")}
            </Link>
          </div>
        </li>
      ))}
    </>
  );
}
