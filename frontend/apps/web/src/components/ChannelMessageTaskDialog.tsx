import {
  type ChannelMessageTaskCandidate,
  type ChannelMessageTaskInput,
  type ChannelMessageTaskResult,
  newClientId,
} from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import { plainLine } from "@vortoone/client/lib/markdown";
import { overLimitText } from "@vortoone/client/lib/message-length";
import { excerpt } from "@vortoone/client/lib/text";
import { Alert, Button, Dialog, DialogBody, DialogFooter, Field, Icon, Input, SearchSelect, Textarea } from "@vortoone/ui";
import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import "./channel-message-task-dialog.css";

const TITLE_LIMIT = 200;
const DESCRIPTION_LIMIT = 20_000;
const choiceKey = (candidate: ChannelMessageTaskCandidate) => `${candidate.type}:${candidate.id}`;

export interface ChannelMessageTaskDialogProps {
  source: { authorName: string; text: string };
  candidates?: readonly ChannelMessageTaskCandidate[];
  candidatesError?: boolean;
  onRetryCandidates?: () => void;
  onCreate: (input: ChannelMessageTaskInput) => Promise<ChannelMessageTaskResult>;
  onCreated: (result: ChannelMessageTaskResult) => void;
  onOpenTask: (issueNumber: number) => void;
  onClose: () => void;
}

/** Mounted for one source message. Conversion and assignment happen only on explicit confirmation. */
export function ChannelMessageTaskDialog({
  source,
  candidates,
  candidatesError,
  onRetryCandidates,
  onCreate,
  onCreated,
  onOpenTask,
  onClose,
}: ChannelMessageTaskDialogProps) {
  const { t, i18n } = useTranslation();
  const [initialTitle] = useState(() => Array.from(plainLine(source.text)).slice(0, 100).join(""));
  const [title, setTitle] = useState(initialTitle);
  const [description, setDescription] = useState("");
  const [assigneeKey, setAssigneeKey] = useState<string>();
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string>();
  const [created, setCreated] = useState<{ result: ChannelMessageTaskResult; agent: boolean }>();
  const titleRef = useRef<HTMLInputElement>(null);
  const pending = useRef(false);
  const attempt = useRef<{ key: string; clientId: string } | null>(null);

  const choices = candidatesError ? undefined : candidates;
  const assignee = choices?.find((candidate) => choiceKey(candidate) === assigneeKey);
  const options = (["person", "agent"] as const).flatMap((type) =>
    (choices ?? []).filter((candidate) => candidate.type === type).map((candidate) => ({
      value: choiceKey(candidate),
      label: candidate.name,
      group: t(`channelMessageTask.candidates.${type}`),
      leading: <Icon name={type} size={16} />,
    })),
  );
  const titleText = title.trim();
  const descriptionText = description.trim();
  const limitError = (value: string, max: number) => {
    if (value.length <= max) return undefined;
    const length = Array.from(value).length;
    return length > max ? overLimitText(t, i18n.language, length, max) : undefined;
  };
  const titleError = limitError(titleText, TITLE_LIMIT);
  const descriptionError = limitError(descriptionText, DESCRIPTION_LIMIT);
  const ready = Boolean(titleText && assignee && !titleError && !descriptionError && !busy);
  const edited = title !== initialTitle || description !== "" || assigneeKey !== undefined;

  const confirm = async () => {
    if (!ready || !assignee || pending.current || created) return;
    const body: Omit<ChannelMessageTaskInput, "clientId"> = {
      title: titleText,
      ...(descriptionText ? { description: descriptionText } : {}),
      assignee: { type: assignee.type, id: assignee.id },
    };
    const key = JSON.stringify(body);
    if (attempt.current?.key !== key) attempt.current = { key, clientId: newClientId() };
    pending.current = true;
    setBusy(true);
    setFailure(undefined);
    try {
      const result = await onCreate({ ...body, clientId: attempt.current.clientId });
      setCreated({ result, agent: assignee.type === "agent" });
    } catch (error) {
      setFailure(errorText(t, error, i18n.language));
    } finally {
      pending.current = false;
      setBusy(false);
    }
  };
  const close = () => {
    if (pending.current) return;
    if (created) onCreated(created.result);
    else onClose();
  };

  const preview = excerpt(source.text, 400, 5);
  const dispatch = created?.result.dispatch;
  const dispatchState = dispatch?.taskId || dispatch?.state === "failed" || dispatch?.state === "canceled"
    ? dispatch.state
    : "notStarted";
  const dispatchProblem = dispatchState === "notStarted" || dispatchState === "failed" || dispatchState === "canceled";
  const assigneeLabel = t("issues.form.assignee");
  const assigneeSearch = t("channelMessageTask.candidates.search");

  return (
    <Dialog
      open
      onOpenChange={(open) => { if (!open) close(); }}
      title={t(created ? "channelMessageTask.createdTitle" : "channelMessageTask.action")}
      closeLabel={t("common.close")}
      initialFocus={titleRef}
      unsaved={busy || (!created && edited)}
      width={520}
    >
      {created ? (
        <>
          <DialogBody>
            <p role="status">{t("issues.form.created", { number: created.result.issue.number })}</p>
            {created.agent && (dispatchProblem ? (
              <Alert>{t(`channelMessageTask.dispatch.${dispatchState}`)}</Alert>
            ) : (
              <p className="muted">{t(`channelMessageTask.dispatch.${dispatchState}`)}</p>
            ))}
          </DialogBody>
          <DialogFooter bar>
            <Button onClick={() => onOpenTask(created.result.issue.number)}>{t("channelBoard.openTask")}</Button>
            <Button variant="primary" onClick={close}>{t("channelMessageTask.done")}</Button>
          </DialogFooter>
        </>
      ) : (
        <>
          <DialogBody aria-busy={busy || undefined}>
            <figure className="channel-message-task__source">
              <figcaption>{t("channelMessageTask.source")} · {source.authorName}</figcaption>
              <blockquote>{preview || t("channelMessageTask.noSourceText")}</blockquote>
            </figure>
            <Field label={t("issues.form.title")} error={titleError}>
              <Input
                ref={titleRef}
                value={title}
                required
                disabled={busy}
                placeholder={t("issues.form.titleShort")}
                onChange={(event) => setTitle(event.target.value)}
              />
            </Field>
            <Field label={assigneeLabel}>
              <SearchSelect
                value={assignee ? assigneeKey : undefined}
                options={options}
                onValueChange={setAssigneeKey}
                aria-label={assigneeLabel}
                labels={{ search: assigneeSearch, searchPlaceholder: assigneeSearch, list: assigneeLabel,
                  noResults: t("channelMessageTask.candidates.noMatches") }}
                placeholder={t("channelMessageTask.candidates.choose")}
                disabled={busy || options.length === 0}
              />
            </Field>
            {candidatesError ? (
              <div className="channel-message-task__candidate-status">
                <Alert>{t("channelMessageTask.candidates.loadFailed")}</Alert>
                {onRetryCandidates && <Button size="sm" onClick={onRetryCandidates}>{t("common.retry")}</Button>}
              </div>
            ) : !choices ? (
              <p className="small muted" role="status">{t("common.loading")}</p>
            ) : choices.length === 0 ? (
              <p className="small muted" role="status">{t("channelMessageTask.candidates.empty")}</p>
            ) : null}
            <Field label={t("channelMessageTask.description")} error={descriptionError}>
              <Textarea rows={3} value={description} disabled={busy} onChange={(event) => setDescription(event.target.value)}
                placeholder={t("channelMessageTask.descriptionPlaceholder")} />
            </Field>
            <p className="small muted ac-iconline"><Icon name="person" size={14} />{t("channelMessageTask.visibility")}</p>
            {assignee?.type === "agent" && (
              <p className="small muted">{t("channelMessageTask.agentNote", { name: assignee.name })}</p>
            )}
            {failure && <Alert>{failure}</Alert>}
          </DialogBody>
          <DialogFooter bar>
            <Button variant="ghost" disabled={busy} onClick={close}>{t("common.cancel")}</Button>
            <Button variant="primary" disabled={!ready} loading={busy} onClick={() => void confirm()}>
              {t("issues.form.create")}
            </Button>
          </DialogFooter>
        </>
      )}
    </Dialog>
  );
}
