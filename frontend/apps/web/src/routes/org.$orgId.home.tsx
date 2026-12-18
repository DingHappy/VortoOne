import { createFileRoute } from "@tanstack/react-router";
import { Main } from "@/components/Main";
import { HomePage } from "@/pages/HomePage";

/**
 * A widget of My Home opened in its side panel, from a notification or a link (ADR 0135); `?waiting=all` opens with
 * the whole "Waiting on you" list shown, as "Agora" links to it (UI 2.0: the full list lives on Home).
 */
function homeSearch(search: Record<string, unknown>): { widget?: string; waiting?: "all" } {
  const v = search.widget;
  return {
    ...(typeof v === "string" && v ? { widget: v } : {}),
    ...(search.waiting === "all" ? { waiting: "all" as const } : {}),
  };
}

/** Home: what waits on me, what my agents are doing, my widgets (ADR 0108, ADR 0135). `?widget=<id>` opens one. */
export const Route = createFileRoute("/org/$orgId/home")({
  validateSearch: homeSearch,
  component: function Home() {
    return (
      <Main>
        <HomePage allWaiting={Route.useSearch().waiting === "all"} />
      </Main>
    );
  },
});
