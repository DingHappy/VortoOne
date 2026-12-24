import { createFileRoute } from "@tanstack/react-router";
import { Main } from "@/components/Main";
import { TeamPage } from "@/pages/TeamPage";

/** Equipe: the agents grouped by their person, and who consulted whom. */
export const Route = createFileRoute("/org/$orgId/team")({
  validateSearch: (s: Record<string, unknown>): { workspace?: boolean } => ({
    workspace: typeof s.workspace === "boolean" ? s.workspace : undefined,
  }),
  component: function TeamRoute() {
    const { workspace } = Route.useSearch();
    return (
      <Main>
        <TeamPage key={String(workspace)} workspace={workspace} />
      </Main>
    );
  },
});
