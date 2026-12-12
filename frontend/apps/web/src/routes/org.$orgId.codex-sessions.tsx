import { createFileRoute } from "@tanstack/react-router";
import { Main } from "@/components/Main";
import { CodexSessionsPage } from "@/pages/CodexSessionsPage";

const sessionIdPattern = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const localRefPattern = /^[A-Za-z0-9_.-]{8,512}$/;

export const Route = createFileRoute("/org/$orgId/codex-sessions")({
  validateSearch: (search: Record<string, unknown>): {
    agentId?: string; backend?: "opencode"; sessionId?: string; create?: true; source?: "local"; ref?: string;
  } => {
    if (search.backend === "opencode") {
      const sessionId = typeof search.sessionId === "string" && sessionIdPattern.test(search.sessionId)
        ? search.sessionId : undefined;
      return { backend: "opencode", sessionId };
    }
    if (search.source === "local") {
      const ref = typeof search.ref === "string" && localRefPattern.test(search.ref) ? search.ref : undefined;
      return { source: "local", ref };
    }
    return {
      ...(typeof search.agentId === "string" && { agentId: search.agentId }),
      ...(search.create === true && { create: true as const }),
    };
  },
  component: function Page() {
    const search = Route.useSearch();
    return <Main><CodexSessionsPage {...search} /></Main>;
  },
});
