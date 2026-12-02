import assert from "node:assert/strict";
import test from "node:test";
import { wikiUpdateInput } from "../apps/web/src/lib/wiki-rich";
import { createHttpApi } from "../packages/client/src/api/http-client";

test("a Wiki rename sends the heading, body and the original version in one PUT", async () => {
  const page = { title: "Old", folder: "Docs", tags: ["support"], body: "# Old\n\nOld paragraph." };
  const title = "New";
  const body = "# Old\n\nNew paragraph.";
  const input = wikiUpdateInput(page, { title, body, folder: "Team", tags: ["support", "ops"] }, 4);
  assert(input);
  const calls: unknown[] = [];
  const api = createHttpApi({
    fetch: async (url, init) => {
      calls.push({ url, method: init.method, body: JSON.parse(String(init.body)) });
      return Response.json({ slug: "new", version: 5 });
    },
  });
  const saved = await api.wiki.update("workspace", "old", input);
  assert.equal(saved.slug, "new");
  assert.deepEqual(calls, [{
    url: "/api/app/organizations/workspace/wiki/pages/old",
    method: "PUT",
    body: { title, body: "# New\n\nNew paragraph.", folder: "Team", tags: ["support", "ops"], baseVersion: 4 },
  }]);
});

test("title-only edits are versioned, while unchanged titles are omitted from content updates", () => {
  const page = { title: "Old", folder: "", tags: [], body: "A paragraph with no heading." };
  assert.equal(wikiUpdateInput(page, page, 7), null);
  assert.deepEqual(wikiUpdateInput(page, { ...page, title: "New" }, 7), {
    title: "New", body: page.body, baseVersion: 7,
  });
  const content = wikiUpdateInput(page, { ...page, body: "Edited." }, 7);
  assert(content && !("title" in content));
});

test("retrying a rename keeps the other editor's latest body, folder and tags", () => {
  const original = { title: "Old", body: "# Old\n\nOriginal paragraph.", folder: "Docs", tags: ["support"] };
  const draft = { ...original, title: "New" };
  const latest = { ...original, body: "# Old\n\nNew paragraph.", folder: "Team", tags: ["support", "ops"] };

  assert.deepEqual(wikiUpdateInput(latest, draft, 8, original), {
    baseVersion: 8, title: "New", body: "# New\n\nNew paragraph.",
  });
  const newer = { ...latest, body: "# Old\n\nAnother paragraph.", tags: ["newest"] };
  assert.deepEqual(wikiUpdateInput(newer, draft, 9, original), {
    baseVersion: 9, title: "New", body: "# New\n\nAnother paragraph.",
  });
});

test("retrying preserves an independent rename and applies the fields the draft explicitly cleared", () => {
  const original = { title: "Old", body: "# Old\n\nOriginal paragraph.", folder: "Docs", tags: ["support"] };
  const latest = { ...original, title: "New", body: "# New\n\nOriginal paragraph.", tags: ["ops"] };
  const draft = { ...original, body: "# Old\n\nEdited paragraph.", folder: "", tags: [] };

  assert.deepEqual(wikiUpdateInput(latest, draft, 8, original), {
    baseVersion: 8, body: "# New\n\nEdited paragraph.", folder: "", tags: [],
  });
  assert.equal(wikiUpdateInput(latest, original, 8, original), null);
});

test("legacy stale drafts can preview every pending replacement before confirmation", () => {
  const latest = { title: "Current", body: "Current body.", folder: "Team", tags: ["ops"] };
  const draft = { title: "Recovered", body: "Recovered body.", folder: "", tags: [] };

  assert.deepEqual(wikiUpdateInput(latest, draft, 8, null), { ...draft, baseVersion: 8 });
});
