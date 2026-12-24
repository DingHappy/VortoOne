import { type Agent, newClientId, type OrgSummary } from "@vortoone/client";
import { mayAsk } from "@vortoone/client/lib/audience";
import { isCoordinationAssistant } from "@vortoone/client/lib/channel-access";
import type { ComposerDraftValue } from "@vortoone/client/lib/composer-drafts";
import { isSidebarAssistant } from "@vortoone/client/lib/sidebar-view";

declare module "@tanstack/react-router" {
  interface HistoryState {
    issueDiscussion?: string;
  }
}

type Scope = { userId: string; orgId: string; agentId: string };

export function mayDiscussIssue(org: OrgSummary, userId: string, agent: Agent) {
  return (
    !agent.former &&
    mayAsk(org, agent) &&
    (!isCoordinationAssistant(agent) || isSidebarAssistant(agent, org.role, userId))
  );
}

// Only a deliberate choice on the task page can prepare a DM. History contains an opaque key, never the text.
let pending: (Scope & { key: string; text: string; until: number }) | undefined;

export function prepareIssueDiscussion(scope: Scope, text: string) {
  const key = newClientId();
  pending = { ...scope, key, text, until: Date.now() + 60_000 };
  return key;
}

export function takeIssueDiscussion(key: string, scope: Scope) {
  const intent = pending;
  if (
    !intent ||
    intent.key !== key ||
    intent.agentId !== scope.agentId ||
    intent.orgId !== scope.orgId ||
    intent.userId !== scope.userId
  )
    return;
  pending = undefined;
  if (intent.until > Date.now()) return intent.text;
}

/** A private discussion must never become a continuation of previously assigned work. */
export function issueDiscussionDraft(current: ComposerDraftValue, text: string): ComposerDraftValue {
  return current.text || current.missionReply || current.missionSendId || current.personRequest || current.workTarget
    ? current
    : { text };
}
