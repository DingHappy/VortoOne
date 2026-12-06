import type { Agent } from "@vortoone/client";
import {
  useAiStatus,
  useComputerSetup,
  useMessages,
  useRightHandWave,
} from "@vortoone/client";
import { formatTime } from "@vortoone/client/lib/format";
import { agentGrammar } from "@vortoone/client/lib/grammar";
import { aiStateOf, noAiCardOf } from "@vortoone/client/lib/no-ai";
import { can } from "@vortoone/client/lib/permissions";
import {
  introCards,
  introLeadKey,
  isRightHand,
  offersTeamSetup,
  welcomeOpen,
} from "@vortoone/client/lib/right-hand";
import { modeKey } from "@vortoone/client/lib/workspace-mode";
import { AgentSticker, Button, Message, MessageText, WAVE_SECONDS } from "@vortoone/ui";
import { useTranslation } from "react-i18next";
import { MESSAGE_STICKER } from "@/chat/ChatMedia";
import { AgentAvatar } from "@/components/AgentAvatar";
import { usePlanHold } from "@/components/ai/ConnectAiSteps";
import { useConnectAi } from "@/components/ConnectAi";
import { useChannelActions } from "@/components/channel-actions";
import { FirstRunCard, useFirstRun } from "@/components/FirstRun";
import { useOrg } from "@/components/org-context";
import { AuthorStatus } from "@/components/Presence";
import { ProfileTrigger } from "@/components/ProfileCard";
import { RequestNote } from "@/components/RequestCard";
import { TextAction } from "@/components/UsagePauseCard";
import { useDirectory } from "@/hooks/useDirectory";
import { lookOf } from "@/lib/look";

/**
 * The top of the right hand's DM (ADR 0137), drawn by the app and never stored, so it costs nothing and works before
 * any AI is connected: its greeting, then, for the workspace's owners, the first-run checklist (ADR 0155 §6), whose
 * rows hold the whole setup. Anyone else gets Connect AI while there is none (`introCards`). With no card left, a line
 * to build the team with it, at any time; a personal workspace's words speak of one person's agents (ADR 0159).
 * Someone it greeted when they joined gets no such line until they answer (`welcomeOpen`): its stored greeting right
 * below asks the one question. On
 * the person's first visit, its waving sticker under the greeting, drawn as a sticker message is and decorative (the
 * greeting already says hello). Its face and name open the profile card, as on any message.
 */
export function RightHandIntro({ agent, channelId }: { agent: Agent; channelId: string }) {
  const { t, i18n } = useTranslation();
  const { org } = useOrg();
  const dir = useDirectory(org.id);
  const status = useAiStatus(org.id);
  const connect = useConnectAi();
  const actions = useChannelActions();
  const wave = useRightHandWave(org.id, agent.id);
  const team = dir.agents.filter((a) => !isRightHand(a));
  const held = usePlanHold() !== null;
  const setup = useComputerSetup(org.id);
  const checklist = useFirstRun(agent).state;
  // A hold is known with the edition: until then no card, so Connect doesn't flash before the checklist.
  const noAi = aiStateOf(status.data, agent.id) === "no_ai";
  const aiKnown = Boolean(status.data) && !setup.isPending;
  const createsAgents = can(org, "create_agents");
  const messages = useMessages(org.id, channelId).data;
  // Its stored greeting of someone who joined asks what they look after: until they answer, nothing else here asks.
  const welcomed = welcomeOpen(messages, org.role === "owner");
  const cards = introCards({
    noAi: noAi && aiKnown,
    held,
    noAiCard: messages?.some((m) => noAiCardOf(m.meta)),
    checklist,
  });
  const profile = { actor: { type: "agent", id: agent.id }, label: t("profile.of", { name: agent.name }) } as const;
  return (
    <Message
      agent
      avatar={
        <ProfileTrigger {...profile} decorative>
          <AgentAvatar agentId={agent.id} name={agent.name} presence />
        </ProfileTrigger>
      }
      author={
        <>
          <ProfileTrigger {...profile} className="profile-trigger--name">
            {agent.name}
          </ProfileTrigger>
          <AuthorStatus actor={profile.actor} />
        </>
      }
      time={<time dateTime={agent.createdAt}>{formatTime(i18n.language, agent.createdAt)}</time>}
    >
      <MessageText>
        {/* The wrapper a typed message's Markdown has (MessageBody): without it, a paragraph keeps the browser's margins. */}
        <div className="md md--message">
          <p>
            <b>{t(modeKey(org, "rightHand.intro.greeting"), agentGrammar(agent.name))}</b>
          </p>
          <p>{t(modeKey(org, introLeadKey(held, team.length > 0)))}</p>
        </div>
      </MessageText>
      {wave && (
        <AgentSticker
          appearance={lookOf(agent)}
          mood="wave"
          playFor={WAVE_SECONDS}
          size={MESSAGE_STICKER}
          className="ac-msg-media"
        />
      )}
      {cards.includes("connect") && connect && (
        <RequestNote
          agent={agent}
          title={t(modeKey(org, "rightHand.intro.connect.title"))}
          hint={t(modeKey(org, "rightHand.intro.connect.hint"))}
          actions={
            <Button size="sm" variant="primary" onClick={() => connect.open({ agentId: agent.id })}>
              {t("rightHand.intro.connect.action")}
            </Button>
          }
        >
          {t("rightHand.intro.connect.text")}
        </RequestNote>
      )}
      <FirstRunCard agent={agent} channelId={channelId} />
      {offersTeamSetup({
        noAi,
        aiKnown,
        createsAgents,
        hasTeam: team.length > 0,
        cards,
        held,
        checklist,
        welcomed,
      }) && (
        <p className="rh-intro__again small muted">
          {t(modeKey(org, "rightHand.intro.again.question"))}{" "}
          <TextAction onClick={() => actions?.resend(t(modeKey(org, "rightHand.intro.again.message")))}>
            {t(modeKey(org, "rightHand.intro.again.action"))}
          </TextAction>
        </p>
      )}
    </Message>
  );
}

