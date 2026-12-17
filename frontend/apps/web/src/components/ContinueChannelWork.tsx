import { type CodexOverviewWork, newClientId } from "@vortoone/client";
import { Button } from "@vortoone/ui";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";
import { useApi } from "@/api/context";
import { useOrg } from "@/components/org-context";
import { prepareWorkReply, sameChannelWork } from "@/lib/codex-continuation";
import { useToast } from "@/lib/toast";

declare module "@tanstack/react-router" {
  interface HistoryState {
    codexWorkReply?: string;
  }
}

/** A channel task is continued at its source, never by silently starting a private session. */
export function ContinueChannelWork({ work, agentId, disabled, instruction, onPrepared }: {
  work: CodexOverviewWork; agentId: string; disabled?: boolean; instruction?: string;
  onPrepared?: () => void;
}) {
  const { org, me } = useOrg();
  const api = useApi();
  const cache = useQueryClient();
  const navigate = useNavigate();
  const toast = useToast();
  const { t } = useTranslation();
  const follow = useMutation({
    meta: { silent: true },
    mutationFn: async () => {
      const issue = await api.issues.get(org.id, Number(work.number));
      const threadId = work.threadId || work.messageId;
      const run = issue.channelDispatch;
      if (!threadId || !work.messageId || !run?.taskId || !sameChannelWork(work, issue, agentId)) {
        throw new Error("work_changed");
      }
      const key = newClientId();
      prepareWorkReply(key, { userId: me.user.id, instruction, onPrepared, target: {
        orgId: org.id, agentId, issueId: issue.id, status: issue.status, messageId: work.messageId,
        taskId: run.taskId, revision: run.revision, deliveryId: run.channelDeliveryId,
        channelId: work.channelId, threadId, number: issue.number,
      } });
      await navigate({ to: "/org/$orgId/threads/$threadId", params: { orgId: org.id, threadId },
        search: { reply: true }, state: { codexWorkReply: key } });
    },
    onError: () => {
      toast.show(t("codexFocus.unavailable"), "warning");
      void cache.invalidateQueries({ queryKey: ["org", org.id, "codex-overview", me.user.id, agentId] });
    },
  });
  return <Button type="button" size="sm" disabled={disabled} loading={follow.isPending}
    aria-label={`${t(work.status === "in_review" ? "codexFocus.continue" : "codexFocus.add")} #${work.number}`}
    title={t("codexFocus.return", { number: work.number })} onClick={() => follow.mutate()}>
    {t(work.status === "in_review" ? "codexFocus.continue" : "codexFocus.add")}
  </Button>;
}
