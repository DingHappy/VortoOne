import type { WorkbenchEnterpriseWorkItem } from "@vortoone/client";
import type { TFunction } from "i18next";

export type TaskIntent = "plan" | "review" | "progress";

// Keep space for the user's edits below the API's 32,000 character limit.
function quoted(text: string, t: TFunction): string {
  const source = text
    .trim()
    .replace(/\r\n?|[\u2028\u2029]/g, "\n")
    .replace(/^/gm, "> ");
  if (source.length <= 28_000) return source;
  return source.slice(0, 28_000).replace(/[\uD800-\uDBFF]$/, "") + "\n> " + t("workbench.taskChat.truncated");
}

export function buildTaskPrompt(task: WorkbenchEnterpriseWorkItem, intent: TaskIntent, t: TFunction): string {
  const { status, priority } = task;
  const stage =
    status === "in_progress" ||
    status === "in_review" ||
    status === "todo" ||
    status === "done" ||
    status === "canceled"
      ? t(`issues.status.${status}`)
      : status;
  const urgency =
    priority === "low" || priority === "normal" || priority === "high" || priority === "urgent"
      ? t(`issues.priority.${priority}`)
      : priority;
  const criteria = (task.criteria ?? []).filter((item) => item?.text?.trim());
  const completed = criteria.filter((item) => item.done === true).length;

  // Use only the visible task fields. Keep external text out of translation templates.
  const context = [
    `#${task.number} ${task.title}`,
    [stage, urgency, task.dueDate].filter(Boolean).join(" · "),
    "",
    criteria.length
      ? t("workbench.taskChat.criteria", { completed, total: criteria.length })
      : t("workbench.taskChat.noCriteria"),
    ...criteria.map((item) => `- [${item.done === true ? "x" : " "}] ${item.text.trim()}`),
    "",
    task.description?.trim() || t("workbench.taskChat.noDescription"),
  ].join("\n");
  const instruction =
    intent === "plan"
      ? t("workbench.taskChat.planPrompt")
      : intent === "review"
        ? t("workbench.taskChat.reviewPrompt")
        : t("workbench.taskChat.progressPrompt");
  return [instruction, t("workbench.taskChat.reference"), quoted(context, t)].join("\n\n");
}

export function buildFollowUp(text: string, t: TFunction): string {
  return [t("workbench.session.followUpPrompt"), t("workbench.session.quotedReply"), quoted(text, t)].join("\n\n");
}
