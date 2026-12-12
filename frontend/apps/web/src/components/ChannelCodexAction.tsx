import type { Agent, ChannelCodexIntent, ChannelCodexOverride, Message, PersonalCodexModelChoice } from "@vortoone/client";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { tokenizeBody } from "../chat/body";
import { codexMention, projectMentions } from "../chat/codex-mention";

type Choice = {
  key: string;
  intent?: ChannelCodexIntent;
  model?: PersonalCodexModelChoice;
  confirmed?: boolean;
};

type ComposerScope = {
  enabled: boolean;
  single: boolean;
  loadingRoster?: boolean;
  userId: string;
  orgId: string;
  channelId: string;
  threadId?: string;
  quoteId?: string;
  draft: string;
  agents: Agent[];
  people: { handle: string }[];
};

// The action is local to one composer and one recipient. Only a sent, retryable message
// persists it. Restoring a draft or moving to another quote must not grant write access.
export function useChannelCodexChoice(scope: ComposerScope) {
  const { enabled, single, draft, agents, people, userId, orgId, channelId, threadId, quoteId } = scope;
  // No model or action is known while the first directory request is in flight.
  const pending = Boolean(enabled && scope.loadingRoster && draft.includes("@") &&
    tokenizeBody(draft).some(token => token.type === "mention"));
  const target = enabled && single && !pending ? codexMention(draft, agents, people) : undefined;
  const shared = enabled && !target && !pending ? projectMentions(draft, agents) : undefined;
  const [choice, setChoice] = useState<Choice>();
  const forAgent = (agent: Agent, quote?: string) => JSON.stringify([
    userId, orgId, channelId, threadId, quote, agent.id, agent.personalCodexProject, agent.writesCode,
  ]);
  const key = target ? forAgent(target, quoteId)
    : shared ? JSON.stringify([userId, orgId, channelId, threadId, quoteId, shared.key]) : "";
  const current = choice?.key === key ? choice : undefined;
  useEffect(() => {
    setChoice(previous => previous?.key === key ? previous : undefined);
  }, [key]);

  const intent = target?.writesCode ? current?.intent ?? "consult" : undefined;
  const model = current?.model;
  const override: ChannelCodexOverride | undefined = target && model
    ? { agentId: target.id, model: model.model, effort: model.effort, ...(intent && { intent }) }
    : target && intent ? { agentId: target.id, intent } : undefined;
  const reset = () => setChoice(undefined);

  function prepareRevision(handle: string, message: Message) {
    const agent = agents.find(a => a.id === message.author.id && a.handle === handle);
    if (!enabled || !single || draft.trim() || !threadId || message.threadId !== threadId ||
      message.channelId !== channelId || message.author.type !== "agent" ||
      !agent?.personalCodex || !agent.writesCode || agent.canTalk === false) return;
    setChoice({ key: forAgent(agent, message.id), intent: "develop" });
  }

  return {
    target, intent, model, override, shared, prepareRevision, reset,
    pending, blocked: pending || Boolean(shared && !current?.confirmed),
    confirm: () => setChoice({ key, confirmed: !current?.confirmed }),
    setIntent: (intent: ChannelCodexIntent) => setChoice({ ...current, key, intent }),
    setModel: (model?: PersonalCodexModelChoice) => setChoice({ ...current, key, model }),
  };
}

export function ChannelCodexAction({ choice }: { choice: ReturnType<typeof useChannelCodexChoice> }) {
  const { t } = useTranslation();
  const { intent, shared } = choice;
  if (shared) return (
    <div className="codex-action-shared">
      <span role="status">{t("projectProgress.shared", { names: shared.names })}</span>
      <button type="button" aria-pressed={!choice.blocked} onClick={choice.confirm}>
        {choice.blocked ? t("projectProgress.confirmShared") : t("projectProgress.cancelShared")}
      </button>
    </div>
  );
  if (!intent) return null;
  return (
    <div className="codex-action">
      <div className="codex-choice-scope" role="group" aria-label={t("projectProgress.action")}>
        <button type="button" aria-pressed={intent === "consult"} onClick={() => choice.setIntent("consult")}>
          {t("projectProgress.consult")}
        </button>
        <button type="button" aria-pressed={intent === "develop"} onClick={() => choice.setIntent("develop")}>
          {t("projectProgress.develop")}
        </button>
      </div>
      <span role="status">{intent === "consult" ? t("projectProgress.consultHint") : t("projectProgress.developHint")}</span>
    </div>
  );
}
