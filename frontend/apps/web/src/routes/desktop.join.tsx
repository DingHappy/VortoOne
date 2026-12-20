import { createFileRoute } from "@tanstack/react-router";
import { DesktopJoinPage } from "@/pages/DesktopJoinPage";

export const Route = createFileRoute("/desktop/join")({
  validateSearch: (s: Record<string, unknown>): { add?: boolean } =>
    s.add === true ? { add: true } : {},
  component: DesktopJoinPage,
});
