import { useChannelBoard } from "@vortoone/client";
import type { ComposerDraftValue } from "@vortoone/client/lib/composer-drafts";
import { Button } from "@vortoone/ui";
import { useTranslation } from "react-i18next";
import { useOrg } from "./org-context";

type RequestDraft = NonNullable<ComposerDraftValue["personRequest"]>;
export type PersonMentionTarget = Pick<RequestDraft, "personId" | "handle" | "label">;

export function PersonMentionIntent({
  target,
  request,
  channelId,
  threadId,
  valid,
  paused,
  onChange,
  onClose,
}: {
  target: PersonMentionTarget;
  request?: RequestDraft;
  channelId: string;
  threadId?: string;
  valid: boolean;
  paused: boolean;
  onChange: (request: RequestDraft) => void;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const { org, me } = useOrg();
  const work = useChannelBoard(org.id, channelId, me.user.id, Boolean(request));
  const choices = (work.data?.items ?? []).filter(
    (item) => item.kind === "assignment" && item.issueNumber != null && item.messageId &&
      (item.threadId ?? null) === (threadId ?? null),
  );
  return (
    <div className="composer-quote composer-mention-intent">
      {request ? (
        <>
          <span className="composer-quote__who">
            {t(`mentions.intent.selected.${request.kind}`, { name: target.label })}
          </span>
          {(choices.length > 0 || request.workRef) && (
            <label>
              {t("mentions.intent.work")}
              <select
                className="ac-input"
                value={request.workRef ?? ""}
                onChange={(event) => onChange({ ...request, workRef: event.currentTarget.value || undefined })}
              >
                <option value="">{t("mentions.intent.noWork")}</option>
                {request.workRef && !choices.some((item) => item.id === request.workRef) && (
                  <option value={request.workRef}>{t("mentions.intent.linkedWork")}</option>
                )}
                {choices.map((item) => <option key={item.id} value={item.id}>{item.title}</option>)}
              </select>
            </label>
          )}
          {paused ? (
            <span role="status">{t("mentions.intent.disabled")}</span>
          ) : !valid && <span role="status">{t("mentions.intent.restoreTarget", { handle: target.handle })}</span>}
        </>
      ) : (
        <>
          <span className="composer-quote__who">{target.label}</span>
          <Button size="sm" variant="ghost" onClick={() => onChange({ ...target, kind: "help" })}>
            {t("mentions.intent.help")}
          </Button>
          <Button size="sm" variant="ghost" onClick={() => onChange({ ...target, kind: "decision" })}>
            {t("mentions.intent.decision")}
          </Button>
        </>
      )}
      <Button size="sm" variant="ghost" iconOnly icon="close" aria-label={t("mentions.intent.remove")} onClick={onClose} />
    </div>
  );
}
