import { createFileRoute } from "@tanstack/react-router";
import { Main } from "@/components/Main";
import { issueSearch } from "@/lib/open-param";
import { IssuePage } from "@/pages/IssuePage";

/** One issue. `?m=<message>`: its conversation open at that message (a notice, a link). */
export const Route = createFileRoute("/org/$orgId/issues/$number")({
  validateSearch: issueSearch,
  component: function Page() {
    const { orgId, number } = Route.useParams();
    const search = Route.useSearch();
    return (
      <Main>
        <IssuePage key={`${orgId}:${number}`} number={Number(number)} search={search} />
      </Main>
    );
  },
});
