import assert from "node:assert/strict";
import test from "node:test";
import { QueryClient, QueryObserver } from "@tanstack/react-query";
import { keys } from "../packages/client/src/api/keys";
import { refreshProjectQueries } from "../packages/client/src/api/queries";

test("project changes refresh the mounted Codex status for the current user only", async () => {
  const qc = new QueryClient();
  const orgId = "home";
  const userId = "owner";
  const statusKey = keys.personalCodexStatus(orgId, userId);
  const harnessesKey = keys.harnesses(orgId);
  const unrelatedKeys = [
    keys.personalCodexStatus(orgId, "other-user"),
    keys.personalCodexStatus("other-org", userId),
    [...statusKey, "codex-agent", "session", "default"],
  ];
  let projects: string[] = [];
  qc.setQueryData(statusKey, { projects });
  qc.setQueryData(harnessesKey, { projects });
  for (const queryKey of unrelatedKeys) qc.setQueryData(queryKey, {});

  const status = new QueryObserver(qc, {
    queryKey: statusKey,
    queryFn: async () => ({ projects }),
    staleTime: Infinity,
  });
  const unsubscribe = status.subscribe(() => {});
  try {
    projects = ["repo"];
    await refreshProjectQueries(qc, orgId, userId);
    assert.deepEqual(status.getCurrentResult().data?.projects, ["repo"]);
    assert.equal(qc.getQueryState(harnessesKey)?.isInvalidated, true);

    projects = [];
    await refreshProjectQueries(qc, orgId, userId);
    assert.deepEqual(status.getCurrentResult().data?.projects, []);
    for (const queryKey of unrelatedKeys) {
      assert.equal(qc.getQueryState(queryKey)?.isInvalidated, false);
    }
  } finally {
    unsubscribe();
    qc.clear();
  }
});
