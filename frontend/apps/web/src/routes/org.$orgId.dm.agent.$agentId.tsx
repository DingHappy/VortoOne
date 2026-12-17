import { isPaidReturn } from "@vortoone/client/lib/billing";
import { codexSessionSearch } from "@vortoone/client/lib/personal-codex-sessions";
import { createFileRoute } from "@tanstack/react-router";
import { agentPanelSearch, threadSearch } from "@/lib/open-param";
import { isLocalCodexOwner } from "@/components/new-agent/PersonalCodexSessions";
import { useOrg } from "@/components/org-context";
import { useDirectory } from "@/hooks/useDirectory";
import { ChannelSkeleton } from "@/pages/ChannelPage";
import { DmPage } from "@/pages/DmPage";

/** Direct message with an agent (sidebar "Agentes"). */
export const Route = createFileRoute("/org/$orgId/dm/agent/$agentId")({
  // `?m=<message>` opens the DM at that message (a search hit); `?paid`: back from paying for the workspace (the hold
  // banner says the payment is being confirmed), where a new workspace opens its right hand's DM (ADR 0137); `?thread=`
  // is the one in its panel, `?agent=` the agent's page there instead.
  validateSearch: (
    search: Record<string, unknown>,
  ): { m?: string; paid?: true; sessionId?: string; agentInbox?: true; workId?: string } & ReturnType<typeof threadSearch> & ReturnType<typeof agentPanelSearch> => ({
    ...threadSearch(search),
    ...agentPanelSearch(search),
    ...codexSessionSearch(search.sessionId),
    ...(search.sessionId === undefined && search.agentInbox === true && {
      agentInbox: true as const, ...((typeof search.workId === "string" && search.workId.length <= 100) && { workId: search.workId }),
    }),
    ...(typeof search.m === "string" && search.m ? { m: search.m } : {}),
    ...(isPaidReturn(search) ? { paid: true as const } : {}),
  }),
  component: function AgentDm() {
    const { agentId } = Route.useParams();
    const search = Route.useSearch();
    const { m, sessionId, workId } = search;
    const { org } = useOrg();
    const dir = useDirectory(org.id);
    // A link to a specific message, thread or native session keeps its original destination.
    const plain = sessionId === undefined && !search.agentInbox && !m && !search.thread && !search.agent && !search.paid;
    const resolve = plain && isLocalCodexOwner(org.role);
    if (resolve && dir.loading) return <ChannelSkeleton dm="agent" />;
    const agentInbox = search.agentInbox || (resolve && dir.agentById.get(agentId)?.personalCodex === true);
    return (
      <DmPage key={JSON.stringify([agentId, sessionId, agentInbox, workId])}
        target={{ agentId, ...(sessionId !== undefined ? { sessionId } : {}), ...(agentInbox && { agentInbox }) }}
        focusMessageId={m} workId={workId} />
    );
  },
});
