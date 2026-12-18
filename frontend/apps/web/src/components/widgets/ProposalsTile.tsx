import type { Proposal } from "@vortoone/client";
import { useProposals } from "@vortoone/client";
import { isOpen, proposalTitle, proposerOf, sortProposals } from "@vortoone/client/lib/proposals";
import { Link } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";
import { AgentAvatar, PersonAvatar } from "@/components/AgentAvatar";
import { useOrg } from "@/components/org-context";
import { useDirectory } from "@/hooks/useDirectory";
import type { MuralTile } from "./HomeMural";

/** How many suggestions the tile shows before "See all". */
const ROWS = 3;

/**
 * Home's "Improvement suggestions" tile (UI 2.0 decision 6): the newest suggestions and where each stands, the whole
 * list one link away. The ones waiting on me are also rows of "Waiting on you"; this tile is where all of them are
 * reached from Home. No tile while there is none, so a new workspace's Home stays calm.
 */
export function useProposalsTile(): MuralTile | null {
  const { t } = useTranslation();
  const { org } = useOrg();
  const dir = useDirectory(org.id);
  const proposals = useProposals(org.id);
  // A stale suggestion asks nothing of anyone, as on the list's own page.
  const list = sortProposals((proposals.data ?? []).filter((p) => !p.stale));
  if (list.length === 0) return null;
  const agentName = (id: string) => dir.agentById.get(id)?.name ?? t("channel.unknownAgent");
  const status = (p: Proposal) =>
    isOpen(p)
      ? p.canDecide
        ? t("approval.waitingYou")
        : p.decider.type === "user"
          ? t("proposals.waitingFor", { name: p.decider.name })
          : t("proposals.waitingAdmin")
      : p.status === "accepted"
        ? t("proposals.accepted")
        : t("proposals.refused");
  return {
    title: t("proposals.title"),
    count: list.filter((p) => isOpen(p) && p.canDecide).length,
    action: (
      <Link className="home-sec__more" to="/org/$orgId/proposals" params={{ orgId: org.id }}>
        {t("home.seeAll")}
      </Link>
    ),
    body: (
      <ul className="home-list">
        {list.slice(0, ROWS).map((p) => {
          const byPerson = p.channelSource && p.requestedBy;
          return (
            <li key={p.id}>
              <Link
                className="home-row ac-mediarow ac-mediarow--row"
                to="/org/$orgId/proposals"
                params={{ orgId: org.id }}
              >
                <span className="ac-mediarow__face">
                  {byPerson && p.requestedBy ? (
                    <PersonAvatar id={p.requestedBy.userId} name={p.requestedBy.name} size="sm" />
                  ) : (
                    <AgentAvatar
                      agentId={proposerOf(p)}
                      name={agentName(proposerOf(p))}
                      size="sm"
                      state={isOpen(p) && p.canDecide ? "waiting" : "idle"}
                    />
                  )}
                </span>
                <span className="ac-mediarow__head">
                  <span className="home-row__title">{proposalTitle(t, p, org, agentName)}</span>
                </span>
                <span className="ac-mediarow__body home-row__body">
                  <span className="home-row__meta">{status(p)}</span>
                </span>
              </Link>
            </li>
          );
        })}
      </ul>
    ),
  };
}
