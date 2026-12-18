import { createFileRoute } from "@tanstack/react-router";
import { WikiPage } from "@/pages/WikiPage";

/**
 * The Knowledge base's home (the wiki's); `?new=Título` opens "Nova página" (a missing `[[link]]`), `?view=graph|trash`
 * the graph or the trash (from Drive's tree).
 */
export const Route = createFileRoute("/org/$orgId/wiki")({
  validateSearch: (search: Record<string, unknown>): { new?: string; view?: "graph" | "trash" } => ({
    ...(typeof search.new === "string" ? { new: search.new } : {}),
    ...(search.view === "graph" || search.view === "trash" ? { view: search.view } : {}),
  }),
  component: function Page() {
    const { new: newTitle, view } = Route.useSearch();
    return (
      <main className="shell__main shell__main--wiki">
        <WikiPage newTitle={newTitle} view={view} />
      </main>
    );
  },
});
