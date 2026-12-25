import {
  ApiError,
  type Issue,
  useIssueAction,
  type WorkbenchAction,
} from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import { Alert, Button } from "@vortoone/ui";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import type { PanelId } from "./layout";
import { TaskPanels, type TaskPanelHost } from "./TaskPanels";

interface Props {
  host: TaskPanelHost;
  order: readonly PanelId[];
  enabled: boolean;
  onTransition: (issue: Issue) => void;
}

export function TaskHandoff({ host, order, enabled, onTransition }: Props) {
  const { issue, activity, who } = host;
  const { t } = useTranslation();
  const actions = enabled ? (issue.workbenchActions ?? []) : [];
  const mutation = useIssueAction(host.orgId);
  const [draft, setDraft] = useState({ text: "", version: "" });
  const [confirm, setConfirm] = useState<string>();
  const text = draft.text.trim();
  const version = issue.updatedAt;
  // A refresh must not silently retarget a review or an unsent note to a later submission.
  const stale = !!draft.text && draft.version !== version;
  const busy = mutation.isPending;
  const comments = activity.rows
    .filter((row) => row.kind === "comment")
    .sort((a, b) => Date.parse(a.createdAt) - Date.parse(b.createdAt))
    .slice(-3);
  const conflict =
    mutation.error instanceof ApiError && mutation.error.status === 409;
  const submit = (input: WorkbenchAction) => {
    if (
      busy ||
      stale ||
      input.expectedUpdatedAt !== version ||
      !actions.includes(input.action)
    )
      return;
    setConfirm(undefined);
    mutation.mutate(
      { type: "workbench", id: issue.id, input },
      {
        onSuccess: (updated) => {
          if ("text" in input && input.action !== "criterion")
            setDraft({ text: "", version: "" });
          if (input.action !== "comment" && input.action !== "criterion")
            onTransition(updated as Issue);
        },
      },
    );
  };
  const panelHost = actions.includes("criterion")
    ? {
        ...host,
        pending: busy || !!draft.text,
        onCheck: (c: Issue["criteria"][number]) =>
          submit({
            action: "criterion",
            criterionId: c.id,
            text: c.text,
            done: !c.done,
            expectedUpdatedAt: version,
          }),
      }
    : host;
  return (
    <>
      {enabled &&
        (actions.length > 0 ||
          comments.length > 0 ||
          !!draft.text ||
          mutation.isError) && (
          <section
            className="task-handoff"
            aria-label={t("workbench.board.feedback")}
          >
            {comments.length > 0 && (
              <div className="task-feedback">
                {comments.map((row) => (
                  <p key={row.id}>
                    <b>{who(row.author)}</b> {row.text}
                  </p>
                ))}
              </div>
            )}
            {activity.retry && (
              <Button size="sm" onClick={activity.retry}>
                {t("workbench.board.retryFeedback")}
              </Button>
            )}
            {(actions.includes("comment") ||
              actions.includes("submit") ||
              actions.includes("return") ||
              !!draft.text) && (
              <textarea
                rows={2}
                maxLength={2000}
                value={draft.text}
                disabled={busy}
                aria-label={t("workbench.board.feedback")}
                placeholder={t(
                  actions.includes("return")
                    ? "workbench.board.reason"
                    : "workbench.board.note",
                )}
                onChange={(e) => {
                  setConfirm(undefined);
                  setDraft({
                    text: e.target.value,
                    version: draft.text ? draft.version : version,
                  });
                }}
              />
            )}
            {stale && (
              <Alert tone="neutral">
                {t("workbench.board.changed")}
                <Button
                  size="sm"
                  onClick={() => {
                    setDraft({ ...draft, version });
                    mutation.reset();
                  }}
                >
                  {t("workbench.board.keepDraft")}
                </Button>
              </Alert>
            )}
            {mutation.isError && !stale && (
              <Alert tone="danger">
                {conflict
                  ? t("workbench.board.changed")
                  : errorText(t, mutation.error)}
              </Alert>
            )}
            <div className="task-handoff-buttons">
              {actions.includes("start") && (
                <Button
                  size="sm"
                  variant="primary"
                  disabled={busy || !!draft.text}
                  onClick={() =>
                    submit({ action: "start", expectedUpdatedAt: version })
                  }
                >
                  {t("workbench.board.start")}
                </Button>
              )}
              {actions.includes("submit") && (
                <Button
                  size="sm"
                  variant="primary"
                  disabled={busy || stale}
                  onClick={() =>
                    submit({
                      action: "submit",
                      expectedUpdatedAt: version,
                      ...(text && { text }),
                    })
                  }
                >
                  {t("workbench.board.submit")}
                </Button>
              )}
              {actions.includes("accept") && (
                <Button
                  size="sm"
                  variant="primary"
                  disabled={
                    busy || !!draft.text || activity.loading || !!activity.retry
                  }
                  onClick={() =>
                    confirm === version
                      ? submit({ action: "accept", expectedUpdatedAt: version })
                      : setConfirm(version)
                  }
                >
                  {t(
                    confirm === version
                      ? "workbench.board.confirmAccept"
                      : "workbench.board.accept",
                  )}
                </Button>
              )}
              {actions.includes("return") && (
                <Button
                  size="sm"
                  disabled={busy || stale || !text}
                  onClick={() =>
                    submit({
                      action: "return",
                      text,
                      expectedUpdatedAt: version,
                    })
                  }
                >
                  {t("workbench.board.return")}
                </Button>
              )}
              {actions.includes("comment") && (
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={busy || stale || !text}
                  onClick={() =>
                    submit({
                      action: "comment",
                      text,
                      expectedUpdatedAt: version,
                    })
                  }
                >
                  {t("workbench.board.comment")}
                </Button>
              )}
            </div>
          </section>
        )}
      <TaskPanels host={panelHost} order={order} />
    </>
  );
}
