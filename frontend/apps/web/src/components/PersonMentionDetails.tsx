import type { AppNotification, MentionRequestMutation } from "@vortoone/client";
import {
  newClientId,
  useMentionRequest,
  useMentionRequestAction,
} from "@vortoone/client";
import { Link } from "@tanstack/react-router";
import { formatFullDate } from "@vortoone/client/lib/format";
import { Button, Spinner } from "@vortoone/ui";
import type { ReactNode } from "react";
import { useRef } from "react";
import { useTranslation } from "react-i18next";
import { useDirectory } from "@/hooks/useDirectory";
import { ErrorState } from "./Loading";
import { useOrg } from "./org-context";
import { PersonMentionDraft } from "./PersonMentionDraft";

export function PersonMentionDetails({
  notice,
  expanded,
  busy,
  onToggle,
  onReply,
  onUseDraft,
  replying,
}: {
  notice: AppNotification;
  expanded: boolean;
  busy: boolean;
  onToggle: () => void;
  onReply: () => void;
  onUseDraft: (draft: string) => void;
  replying: boolean;
}) {
  const { t, i18n } = useTranslation();
  const { org, me } = useOrg();
  const directory = useDirectory(org.id);
  const projected = notice.request;
  const detail = useMentionRequest(org.id, me.user.id, projected?.id ?? "", expanded && Boolean(projected));
  const act = useMentionRequestAction(org.id);
  const actionReceipt = useRef<{ key: string; clientId: string } | null>(null);
  const request = detail.data && detail.data.request.revision >= (projected?.revision ?? 0)
    ? detail.data.request : projected;
  const source = request?.source;
  if (!request || !source) return null;
  const messageLink = (id: string, children: ReactNode, threadId: string | null | undefined,
    channelId = source.channelId) => threadId ? (
    <Link className="ac-link" to="/org/$orgId/threads/$threadId"
      params={{ orgId: org.id, threadId }} search={{ m: id }}>{children}</Link>
  ) : (
    <Link className="ac-link" to="/org/$orgId/c/$channelId"
      params={{ orgId: org.id, channelId }} search={{ m: id }}>{children}</Link>
  );
  const run = (action: MentionRequestMutation) => {
    const key = `${request.id}:${request.revision}:${action}`;
    if (actionReceipt.current?.key !== key) actionReceipt.current = { key, clientId: newClientId() };
    act.mutate({ id: request.id, expectedRevision: request.revision, action, clientId: actionReceipt.current.clientId });
  };
  const actions = request.allowedActions.filter((action) => action !== "reply");
  const relatedWork = detail.data?.work;
  return (
    <div className="nt-mention-request">
      {request.state !== "info" && (
        <span className="small muted">{t(`mentions.request.state.${request.state}`)}</span>
      )}
      <div className="nt-mention-request__actions">
        <Button size="sm" variant="ghost" onClick={onToggle} aria-expanded={expanded}>
          {t(expanded ? "notifications.hide" : "mentions.request.details")}
        </Button>
        {(notice.waiting || request.state === "answered") && request.allowedActions.includes("reply") && (
          <Button size="sm" variant="ghost" disabled={busy} onClick={onReply}>
            {t(request.state === "answered" ? "mentions.progress.correct" : "notifications.reply")}
          </Button>
        )}
        {actions.map((action) => (
          <Button key={action} size="sm" variant="ghost" disabled={busy || act.isPending} onClick={() => run(action)}>
            {t(`mentions.request.action.${action}`)}
          </Button>
        ))}
      </div>
      {expanded && (detail.isError ? (
        <ErrorState error={detail.error} onRetry={() => void detail.refetch()} />
      ) : detail.data ? (
        <div className="nt-mention-request__detail">
          {messageLink(detail.data.message.id, t("mentions.request.original"), detail.data.message.threadId)}
          <p>{detail.data.message.body}</p>
          {detail.data.references.map((reference) => (
            <blockquote key={reference.id}>
              {messageLink(reference.id, directory.authorName(reference.author), reference.threadId)}
              <p>{reference.body}</p>
            </blockquote>
          ))}
          {detail.data.agreements?.map((agreement) => (
            <blockquote key={`${agreement.source.messageId}:${agreement.scope}`}>
              {messageLink(agreement.source.messageId, t(`mentions.request.agreement.${agreement.scope}`),
                agreement.source.threadId, agreement.source.channelId)}
              <time className="small muted" dateTime={agreement.createdAt}>
                {formatFullDate(i18n.language, agreement.createdAt)}
              </time>
              <p>{agreement.text}</p>
            </blockquote>
          ))}
          {relatedWork && (
            <div className="nt-mention-request__work">
              <Link className="ac-link" to="/org/$orgId/issues/$number"
                params={{ orgId: org.id, number: String(relatedWork.number) }}>{relatedWork.title}</Link>
              <p>{t(`channelBoard.status.${relatedWork.status}`)}</p>
              {relatedWork.assignee && <p>{t("channelBoard.assignee", { name: directory.authorName(relatedWork.assignee) })}</p>}
              <p className="small muted">
                {messageLink(relatedWork.source.messageId, t("mentions.request.workSource"),
                  relatedWork.source.threadId, relatedWork.source.channelId)}
                {" · "}
                <time dateTime={relatedWork.updatedAt}>{formatFullDate(i18n.language, relatedWork.updatedAt)}</time>
              </p>
            </div>
          )}
          {detail.data.workUnavailable && (
            <p role="status" className="small muted">{t("mentions.request.workUnavailable")}</p>
          )}
          {request.humanReplyId && messageLink(request.humanReplyId, t("mentions.request.humanReply"), source.threadId)}
          {request.proxyReplyId && messageLink(request.proxyReplyId, t("mentions.request.proxyReply"), source.threadId)}
          {detail.data.canDraft && !replying && request.allowedActions.includes("reply") && (
            <PersonMentionDraft key={request.id} requestId={request.id} onUse={onUseDraft} />
          )}
        </div>
      ) : <Spinner />)}
    </div>
  );
}
