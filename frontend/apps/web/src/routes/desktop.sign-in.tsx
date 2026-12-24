import type { SignInProvider } from "@vortoone/client";
import { earlyAccessToken } from "@vortoone/client/lib/guards";
import { createFileRoute } from "@tanstack/react-router";
import { DesktopSignInPage } from "@/pages/DesktopSignInPage";

const PROVIDERS: (SignInProvider | "oidc")[] = ["google", "github", "apple", "oidc"];

/**
 * The Mac app's social sign-in, in the browser (ADR 0036): the app opens this here instead of loading it. `error`:
 * the provider or the server refused it (Better Auth's code).
 */
export const Route = createFileRoute("/desktop/sign-in")({
  validateSearch: (
    search: Record<string, unknown>,
  ): { provider?: SignInProvider | "oidc"; oidcId?: string; request?: string; done?: string; error?: string; access?: string } => ({
    provider: PROVIDERS.find((p) => p === search.provider),
    oidcId: typeof search.oidcId === "string" && search.oidcId.length <= 64 ? search.oidcId : undefined,
    request:
      typeof search.request === "string" && /^[A-Za-z0-9_-]{43}$/.test(search.request) ? search.request : undefined,
    done: search.done === "1" || search.done === 1 ? "1" : undefined,
    error: typeof search.error === "string" ? search.error : undefined,
    access: earlyAccessToken(search.access),
  }),
  component: function DesktopSignIn() {
    const { provider, oidcId, request, done, error, access } = Route.useSearch();
    return <DesktopSignInPage {...{ provider, oidcId, request, error, access }} done={done === "1"} />;
  },
});
