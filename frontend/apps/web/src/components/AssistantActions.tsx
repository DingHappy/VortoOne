import { Link } from "@tanstack/react-router";
import type { Message } from "@vortoone/client";
import { Icon } from "@vortoone/ui";
import { useTranslation } from "react-i18next";
import { useOrg } from "./org-context";
import "./assistant-actions.css";

/** Use only routes from the workspace. A model response cannot supply a destination. */
export function AssistantActions({ message }: { message: Message }) {
  const { org } = useOrg();
  const { t } = useTranslation();
  const view = message.meta?.personalView;
  if (view !== "waiting" && view !== "team" && view !== "board") return null;
  const target = {
    waiting: { to: "/org/$orgId/waiting", label: t("shell.waiting"), icon: "question" },
    team: { to: "/org/$orgId/team", label: t("shell.team"), icon: "agent" },
    board: { to: "/org/$orgId/issues", label: t("issues.title"), icon: "issues" },
  } as const;
  const { to, label, icon } = target[view];
  return (
    <Link className="assistant-action" to={to} params={{ orgId: org.id }}>
      <Icon name={icon} size={16} />
      {label}
      <Icon name="chevronRight" size={14} />
    </Link>
  );
}
