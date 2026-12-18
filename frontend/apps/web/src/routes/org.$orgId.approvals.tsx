import { createFileRoute } from "@tanstack/react-router";
import { Main } from "@/components/Main";
import { openSearch } from "@/lib/open-param";
import { ApprovalsPage } from "@/pages/ApprovalsPage";

/** `?history`: open on every request, decided ones included (Settings › Your account › Approvals, UI 2.0). */
export const Route = createFileRoute("/org/$orgId/approvals")({
  validateSearch: (search: Record<string, unknown>): { open?: string | number; history?: true } => ({
    ...openSearch(search),
    ...(search.history === true || search.history === "1" ? { history: true as const } : {}),
  }),
  component: function Page() {
    const { history } = Route.useSearch();
    return (
      <Main>
        <ApprovalsPage history={history} />
      </Main>
    );
  },
});
