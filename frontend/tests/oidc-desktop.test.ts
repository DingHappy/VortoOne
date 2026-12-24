import assert from "node:assert/strict";
import test from "node:test";
import { browserSignInUrl, challengeOf, newVerifier } from "../apps/web/src/lib/desktop";
import { createWorkbenchClient } from "../packages/client/src/api/workbench-client";

test("desktop OIDC sends only the provider and request ID through the system browser", async () => {
  const verifier = newVerifier();
  const requestId = newVerifier();
  const provider = { id: "oidc_corp", name: "Company", issuer: "https://login.example" };
  const link = new URL(browserSignInUrl(provider, requestId, "unused"), "https://work.example");
  assert.equal(link.pathname, "/desktop/sign-in");
  assert.deepEqual(Object.fromEntries(link.searchParams), {
    provider: "oidc",
    oidcId: provider.id,
    request: requestId,
  });
  assert.match(await challengeOf(verifier), /^[A-Za-z0-9_-]{43}$/);
  const back = `/desktop/sign-in?provider=oidc&request=${requestId}&done=1`;
  const api = createWorkbenchClient({
    baseOrigin: "",
    fetch: async (input, init) => {
      assert.equal(input, "/api/auth/oidc/start");
      assert.deepEqual(JSON.parse(String(init?.body)), { providerId: provider.id, returnTo: back, desktopRequestId: requestId });
      return Response.json({ providerId: provider.id, authorizationUrl: provider.issuer + "/authorize" });
    },
  });
  const result = await api.startOidcLogin(provider.id, back, requestId);
  assert.equal(result.authorizationUrl, provider.issuer + "/authorize");
  assert.equal(browserSignInUrl("google", requestId, "existing"), `/desktop/sign-in?provider=google&request=${requestId}&access=existing`);
});
