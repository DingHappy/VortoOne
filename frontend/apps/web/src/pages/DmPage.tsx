import type { DmTarget } from "@vortoone/client";
import { addDm } from "@vortoone/client";
import { audienceNotice, canTalk, seesDetails } from "@vortoone/client/lib/audience";
import { greetingSuggestions } from "@vortoone/client/lib/chat";
import { isGone } from "@vortoone/client/lib/errors";
import { agentGrammar } from "@vortoone/client/lib/grammar";
import { DEFAULT_CODEX_SESSION, personalCodexDmForChannel } from "@vortoone/client/lib/personal-codex-sessions";
import { isRightHand, rightHandSeenKey } from "@vortoone/client/lib/right-hand";
import { Avatar, Button, EmptyState } from "@vortoone/ui";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useEffect } from "react";
import { Link } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";
import { useApi } from "@/api/context";
import { AudienceChip } from "@/components/AgentAudience";
import { AgentAvatar } from "@/components/AgentAvatar";
import { AgentSetupIntro, useSetupSteps } from "@/components/AgentSetup";
import { useAgentPanelShown, useOpenAgentPanel } from "@/components/agent-panel-context";
import { isCoordinationAssistant, isMainChannelAgent } from "@vortoone/client/lib/channel-access";
import { ModelPickerButton } from "@/components/ai/ModelPicker";
import { MainHarnessPicker } from "@/components/HarnessHubCard";
import { ComputerButton } from "@/components/computer/ComputerDialog";
import { ErrorState } from "@/components/Loading";
import { NavToggle } from "@/components/NavDrawer";
import { PersonalCodexModelButton } from "@/components/new-agent/PersonalCodexDialog";
import { PersonalCodexHandoff } from "@/components/new-agent/PersonalCodexHandoff";
import { isLocalCodexOwner, PersonalCodexSessionPicker, usePersonalCodexSessions } from "@/components/new-agent/PersonalCodexSessions";
import { codexWorkspaceLine, LocalCodexAgentId } from "@/components/new-agent/PersonalCodexWorkspace";
import { useOrg } from "@/components/org-context";
import { ProfileTrigger } from "@/components/ProfileCard";
import { LetMeTalkButton } from "@/components/ReachLines";
import { RightHandIntro } from "@/components/RightHandIntro";
import { HeaderSearch } from "@/components/search/HeaderSearch";
import { AgentTasksPill } from "@/components/tasks/AgentTasksPanel";
import { useDirectory } from "@/hooks/useDirectory";
import { HeaderSearchProvider } from "@/hooks/useWorkspaceSearch";
import { rightHandSeen } from "@/lib/storage";
import { ChannelPage, ChannelSkeleton, type DmSideControl } from "./ChannelPage";
import { CodexAgentInbox } from "./CodexAgentInbox";

/** A direct message with an agent or a person: the channel layout with its own header and empty state. */
export function DmPage({ target, focusMessageId, workId }: { target: DmTarget; focusMessageId?: string; workId?: string }) {
  const { t } = useTranslation();
  const { org, me } = useOrg();
  const api = useApi();
  const qc = useQueryClient();
  const dir = useDirectory(org.id);
  const kind = "agentId" in target ? "agent" : "person";
  const id = "agentId" in target ? target.agentId : target.userId;
  const sessionId = "agentId" in target ? target.sessionId : undefined;
  const agentInbox = "agentId" in target && target.agentInbox === true;
  const agent = "agentId" in target ? dir.agentById.get(target.agentId) : undefined;
  const { query: codexSessions } = usePersonalCodexSessions(agent?.personalCodex ? agent.id : undefined);
  const dm = useQuery({
    queryKey: ["org", org.id, "dm", kind, id, agentInbox ? "agent-inbox" : sessionId ?? DEFAULT_CODEX_SESSION, me.user.id],
    queryFn: async () => {
      const res = await api.dms.open(org.id, target);
      if (agentInbox && res.agentInbox !== true) throw new Error(t("personalCodex.sessions.wrongConversation"));
      if (sessionId !== undefined && sessionId !== DEFAULT_CODEX_SESSION) {
        const scoped = personalCodexDmForChannel(res.channelId);
        if (res.codexSession?.id !== sessionId || scoped?.agentId !== id || scoped.sessionId !== sessionId) {
          throw new Error(t("personalCodex.sessions.wrongConversation"));
        }
      }
      // A DM opened for the first time is in the DM list from its own answer: its search holds to it.
      // The existing agent row continues to represent the original DM.
      if (!agentInbox && res.dm && !personalCodexDmForChannel(res.channelId)) addDm(qc, org.id, res.dm);
      return res;
    },
    staleTime: Number.POSITIVE_INFINITY,
  });

  const person = "userId" in target ? dir.memberById.get(target.userId) : undefined;
  const name = agent?.name ?? person?.name ?? "";
  const rightHand = isRightHand(agent);
  const coordinator = isCoordinationAssistant(agent);
  // A new agent's setup checklist (ADR 0155 §2) for whoever sets it up: its greeting and the checklist on top.
  const setup = useSetupSteps(coordinator ? undefined : agent).length > 0;
  // Its DM is open, from its row or any other way in: its row's "Novo" goes.
  useEffect(() => {
    if (rightHand) rightHandSeen.mark(rightHandSeenKey(me.user.id, org.id));
  }, [rightHand, me.user.id, org.id]);

  if (dm.isError) {
    // An old link to an archived agent, or to someone who left: gone, said as the agent's and channel's pages say it.
    const toAgent = "agentId" in target;
    return (
      <main className="shell__main">
        <div className="page page--mid">
          {isGone(dm.error) ? (
            <EmptyState icon={toAgent ? "agent" : "person"}>
              {toAgent ? t("agent.notFound") : t("errors.said.notInWorkspace")}
            </EmptyState>
          ) : (
            <ErrorState error={dm.error} onRetry={() => void dm.refetch()} />
          )}
        </div>
      </main>
    );
  }
  if (!dm.data || dir.loading) return <ChannelSkeleton dm={kind} />;
  if (agentInbox && agent) return <CodexAgentInbox agent={agent} workId={workId} />;

  const codexSession = codexSessions.data?.sessions.find((row) => row.id === (sessionId ?? DEFAULT_CODEX_SESSION)) ??
    dm.data.codexSession;
  const linkedMessage = Boolean(codexSession?.managed && focusMessageId);
  const localCodex = agent?.personalCodex && seesDetails(agent) && isLocalCodexOwner(org.role) &&
    codexSessions.isSuccess && agent;
  const project = localCodex ? localCodex.personalCodexProject : undefined;
  const owner = agent?.ownerUserId ? dir.memberById.get(agent.ownerUserId) : undefined;
  const role = agent ? agent.role || `@${agent.handle}` : "";
  // The right hand (ADR 0137) says what it is and whose permissions it acts with, never an owner, nor a model: each
  // person's DM with it thinks with their own AI, shown with its maker's logo in the side panel's Como pensa.
  const agentLine = coordinator ? t("coordination.subtitle") : localCodex ? codexWorkspaceLine(t, project) : agent
    ? rightHand
      ? `${t("rightHand.label")} · ${t("rightHand.actsAsYou")}`
      : owner
        ? t("dm.subtitle", { role, owner: owner.name })
        : t("dm.subtitleNoOwner", { role })
    : undefined;
  const header = ({
    onSearch,
    side,
    searching,
  }: {
    onSearch: () => void;
    side: DmSideControl | null;
    searching: boolean;
  }) => (
    <header className="channel__header">
      <NavToggle />
      {/* Who it is with and the header's glyphs: the glyphs go under a name that can't keep its line beside them. */}
      <div className="ac-actline channel__line">
        <DmWho agentId={agent?.id} userId={person?.userId} label={t("profile.of", { name })} tip={agentLine}>
          <div className="dm-who__text">
            {agent ? (
              <AgentAvatar agentId={agent.id} name={agent.name} />
            ) : (
              <Avatar name={name} imageUrl={person?.image} />
            )}
            <h1 className={agent || person ? "channel__title ac-captop" : "channel__title"}>
              <span className="channel__name">{name}</span>
              {agent && <AudienceChip agent={agent} />}
            </h1>
            {agent && (
              <span className="channel__topic channel__topic--line" data-right-hand={rightHand || undefined}>
                {agentLine}
              </span>
            )}
            {person && <span className="channel__topic">{person.email}</span>}
          </div>
        </DmWho>
        <div className="channel__acts">
          {/* Its tasks (ADR 0128), while it has any: they open in the side panel. */}
          {agent && <AgentTasksPill />}
          {/* The sidebar has the computer: only a line of turns waiting for it still shows here. A viewer of its public
              card gets the sidebar's head alone, so the way in stays for one who may still watch the computer. */}
          {agent?.personalCodex ? (
            <>
              {localCodex && <Link className="ac-link small" to="/org/$orgId/dm/agent/$agentId"
                params={{ orgId: org.id, agentId: agent.id }} search={{ agentInbox: true }}>{t("codexFocus.title")}</Link>}
              {codexSession && <PersonalCodexSessionPicker agentId={agent.id} current={codexSession}
                sessions={codexSessions.data?.sessions ?? []} />}
              {linkedMessage ? <Link to="/org/$orgId/dm/agent/$agentId" params={{ orgId: org.id, agentId: agent.id }}
                search={{ sessionId }}>{t("personalCodex.control.managed")}</Link> : <>
                <PersonalCodexHandoff agentId={agent.id} sessionId={sessionId} />
                <PersonalCodexModelButton key={agent.id} agent={agent} />
              </>}
            </>
          ) : agent && !rightHand && (
            <>
              {isMainChannelAgent(agent) && <MainHarnessPicker />}
              <ModelPickerButton agent={agent} className="channel__brain" />
            </>
          )}
          {agent && !rightHand && !agent.personalCodex && <ComputerButton agent={agent} queueOnly={side?.docked && seesDetails(agent)} />}
          {/* The same field as a channel's, held to this DM. */}
          <HeaderSearch channelId={dm.data.channelId} onOpen={onSearch} searching={searching} dm />
          {side && (
            <Button
              size="sm"
              variant="ghost"
              iconOnly
              icon="sidebar"
              className="channel__icon dm-side-toggle"
              aria-label={t("agentSide.label")}
              aria-pressed={side.open}
              title={t(side.open ? "agentSide.hide" : "agentSide.show")}
              onClick={side.toggle}
            />
          )}
        </div>
      </div>
    </header>
  );
  const conversation = (
    <ChannelPage
      channelId={dm.data.channelId}
      focusMessageId={focusMessageId}
      fallback={{
        id: dm.data.channelId,
        name,
        topic: "",
        visibility: "private",
        isMember: true,
        createdAt: "",
      }}
      chrome={{
        header,
        composerTarget: name,
        ...(rightHand && agent
          ? {
              composerLabel: `${t("channel.composerDm", { name })} · ${t("rightHand.composerHint")}`,
              intro: <RightHandIntro agent={agent} channelId={dm.data.channelId} />,
            }
          : setup && agent
            ? { intro: <AgentSetupIntro agent={agent} /> }
            : {}),
        dmAgentId: agent?.id,
        codexSessionId: sessionId,
        ...(sessionId !== undefined && agent && codexSession?.managed && !linkedMessage && {
          codexControl: { agent, session: codexSession },
        }),
        dmPersonId: person?.userId,
        locked:
          linkedMessage ? t("personalCodex.control.originalMessages") :
          codexSession?.archived ? t("personalCodex.sessions.readOnly") : agent && !canTalk(agent)
            ? audienceNotice(t, agent, (uid) => dir.memberById.get(uid)?.name, dir.roleName)
            : undefined,
        lockedAction: agent && !codexSession?.archived && !linkedMessage ? <LetMeTalkButton agent={agent} /> : undefined,
        emptyText: coordinator ? t("coordination.intro") : localCodex
          ? (project ? t("personalCodex.workspace.delivery") : t("personalCodex.workspace.chatOnly"))
          : agent ? t("dm.emptyAgent", agentGrammar(agent.name)) : undefined,
        emptyTitle: coordinator ? t("coordination.heading") : project
          ? t("personalCodex.workspace.projectTitle", { agent: name, project })
          : agent ? t("chat.sayHiAgent", agentGrammar(agent.name)) : t("chat.sayHiPerson", { name }),
        suggestions: coordinator && agent && canTalk(agent)
          ? [t("coordination.plan"), t("coordination.follow"), t("coordination.decide")]
          : agent?.personalCodex
          ? (project && !linkedMessage && !codexSession?.archived && canTalk(agent) ? [
              t("personalCodex.workspace.explore"), t("personalCodex.workspace.tests"), t("personalCodex.workspace.review"),
            ] : [])
          : agent ? greetingSuggestions(t, agent.role) : [],
      }}
    />
  );
  if (!agent?.personalCodex) return conversation;
  return (
    <HeaderSearchProvider scope={{ id: dm.data.channelId, name: codexSession?.title || name, dm: true }}>
      <LocalCodexAgentId.Provider value={localCodex ? localCodex.id : undefined}>
        {conversation}
      </LocalCodexAgentId.Provider>
    </HeaderSearchProvider>
  );
}

/**
 * Who the DM is with, as one button: an agent's page in the panel beside the conversation, a person's profile card
 * (as their name in a message opens). The button lies over the face and lines so the name stays the page's heading.
 */
function DmWho({
  agentId,
  userId,
  label,
  tip,
  children,
}: {
  agentId?: string;
  userId?: string;
  label: string;
  /** The agent's line whole: under the name it keeps one line and may end in "…". */
  tip?: string;
  children: ReactNode;
}) {
  const openPanel = useOpenAgentPanel();
  const shown = useAgentPanelShown();
  return (
    <div className="dm-who">
      {children}
      {agentId ? (
        <button
          type="button"
          className="profile-trigger dm-who__hit"
          aria-label={label}
          aria-expanded={shown === agentId}
          title={tip}
          onClick={() => openPanel?.(agentId)}
        />
      ) : userId ? (
        <ProfileTrigger actor={{ type: "person", id: userId }} label={label} className="dm-who__hit">
          {null}
        </ProfileTrigger>
      ) : null}
    </div>
  );
}
