import { createFileRoute } from "@tanstack/react-router";
import { Main } from "@/components/Main";
import { CodexSessionsPage } from "@/pages/CodexSessionsPage";

export const Route = createFileRoute("/org/$orgId/codex-sessions")({
  validateSearch: (search: Record<string, unknown>): { agentId?: string } => {
    return typeof search.agentId === "string" ? { agentId: search.agentId } : {};
  },
  component: function Page() {
    const search = Route.useSearch();
    return <Main><CodexSessionsPage {...search} /></Main>;
  },
});
