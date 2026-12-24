import { type Issue, keys, useAgents, useApi } from "@vortoone/client";
import { can } from "@vortoone/client/lib/permissions";
import { DEFAULT_CODEX_SESSION } from "@vortoone/client/lib/personal-codex-sessions";
import { Alert, Button, Icon, Select } from "@vortoone/ui";
import { useQuery } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { type ReactNode, useState } from "react";
import { useTranslation } from "react-i18next";
import { useOrg } from "@/components/org-context";
import { useEscClose } from "@/hooks/useEscClose";
import { mayDiscussIssue, prepareIssueDiscussion } from "@/lib/issue-discussion";
import type { issueSearch } from "@/lib/open-param";

/** Read the route every render, including when a link targets another panel of the same task. */
export function useTaskPanels(number: number, search: ReturnType<typeof issueSearch>) {
  const { org } = useOrg();
  const navigate = useNavigate();
  const show = (panel?: "discussion" | "talk") =>
    void navigate({
      to: "/org/$orgId/issues/$number",
      params: { orgId: org.id, number: String(number) },
      search: panel === "discussion" ? { discussion: true } : panel === "talk" ? { talk: true } : {},
      replace: true,
      resetScroll: false,
    });
  return { show, teamOpen: Boolean(search.m || search.discussion), choosingAgent: Boolean(search.talk) };
}

/** The same controls on the full task and in the board dialog. No work is pulled or assigned here. */
export function TaskDiscussionActions({
  issue,
  open,
  onOpenChange,
  onCriteria,
}: {
  issue: Issue;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCriteria: () => void;
}) {
  const { org } = useOrg();
  const { t } = useTranslation();
  const allowed = can(org, "talk_to_agents") && !org.deletion;
  return (
    <>
      <div className="issue-team__actions">
        {allowed && (
          <Button size="sm" variant="ghost" icon="agent" aria-expanded={open} onClick={() => onOpenChange(!open)}>
            {t("issues.conversation.askPrivately")}
          </Button>
        )}
        {issue.criteria.length > 0 && (
          <Button size="sm" variant="ghost" icon="check" className="tabular" onClick={onCriteria}>
            {t("issues.criteria")}{" "}
            {t("issues.criteriaCount", {
              done: issue.criteria.filter((c) => c.done).length,
              total: issue.criteria.length,
            })}
          </Button>
        )}
        <Button variant="ghost" size="sm" asChild>
          <Link to="/workbench" search={{ orgId: org.id, workId: issue.id }}>
            <Icon name="codeBlock" size={16} />
            {t("issues.conversation.preview")}
          </Link>
        </Button>
      </div>
      {open &&
        (allowed ? (
          <AgentPicker key={issue.id} issue={issue} />
        ) : (
          <div className="issue-team__actions">
            <span role="status" className="small muted">
              {t("issues.conversation.unavailable")}
            </span>
            <Button size="sm" variant="ghost" onClick={() => onOpenChange(false)}>
              {t("common.close")}
            </Button>
          </div>
        ))}
    </>
  );
}

function AgentPicker({ issue }: { issue: Issue }) {
  const { t } = useTranslation();
  const { org, me } = useOrg();
  const navigate = useNavigate();
  const agents = useAgents(org.id);
  const [picked, pick] = useState<string>();
  const choices = (agents.data ?? []).filter((a) => mayDiscussIssue(org, me.user.id, a));
  const assigned = issue.assignee?.type === "agent" ? issue.assignee.id : undefined;
  const selected =
    choices.find((a) => a.id === (picked ?? assigned)) ??
    (!picked && !assigned && choices.length === 1 ? choices[0] : undefined);
  if (agents.isPending)
    return (
      <span role="status" className="small muted">
        {t("common.loading")}
      </span>
    );
  if (agents.isError)
    return (
      <Button size="sm" onClick={() => void agents.refetch()}>
        {t("common.retry")}
      </Button>
    );
  if (!choices.length)
    return (
      <p role="status" className="small muted">
        {t("issues.conversation.unavailable")}
      </p>
    );
  const openDraft = () => {
    if (!selected) return;
    const key = prepareIssueDiscussion(
      { orgId: org.id, userId: me.user.id, agentId: selected.id },
      t("issues.conversation.prompt", { number: issue.number }),
    );
    void navigate({
      to: "/org/$orgId/dm/agent/$agentId",
      params: { orgId: org.id, agentId: selected.id },
      // Personal agents normally open their work overview. This is deliberately a conversation.
      search: selected.personalCodex ? { sessionId: DEFAULT_CODEX_SESSION } : {},
      state: { issueDiscussion: key },
    });
  };
  return (
    <div className="issue-team__picker">
      <p className="small muted">{t("issues.conversation.privateHint")}</p>
      <div className="issue-team__actions">
        <Select
          size="sm"
          value={selected?.id ?? ""}
          onValueChange={pick}
          aria-label={t("issues.conversation.choose")}
          placeholder={t("issues.conversation.choose")}
          options={choices.map((a) => ({ value: a.id, label: `${a.name} · @${a.handle}` }))}
        />
        <Button size="sm" onClick={openDraft} disabled={!selected}>
          {t("issues.conversation.prepare")}
        </Button>
      </div>
    </div>
  );
}

/** Existing task threads are readable immediately. The POST that creates a missing root needs a separate click. */
export function TaskThreadGate({
  issue,
  onClose,
  children,
}: {
  issue: Issue;
  onClose: () => void;
  children: (rootId: string) => ReactNode;
}) {
  const { org } = useOrg();
  const { t } = useTranslation();
  const api = useApi();
  const made = useQuery({
    queryKey: [...keys.issueActivity(org.id, issue.id), "conversation"],
    queryFn: () => api.issues.conversation(org.id, issue.id),
    enabled: false,
    retry: false,
  });
  const at = issue.conversation ?? made.data;
  useEscClose(at ? undefined : onClose);
  if (at) return children(at.rootId);
  const editable = !org.deletion && (org.role === "owner" || can(org, "edit_wiki"));
  return (
    <section className="issue-team__empty">
      <div className="issue-team__actions">
        <strong>{t("issues.conversation.title")}</strong>
        <Button
          variant="ghost"
          size="sm"
          iconOnly
          icon="close"
          onClick={onClose}
          aria-label={t("issues.conversation.close")}
        />
      </div>
      <p className="small muted">{t(editable ? "issues.conversation.createHint" : "issues.conversation.readOnly")}</p>
      {made.isError && <Alert>{t("common.unknownError")}</Alert>}
      {editable && (
        <Button
          size="sm"
          icon="message"
          loading={made.isFetching}
          onClick={() => void made.refetch({ cancelRefetch: false })}
        >
          {t(made.isError ? "common.retry" : "issues.conversation.create")}
        </Button>
      )}
    </section>
  );
}
