const STALE_CONFIRMATION_CODES = new Set([
  "recommendation.expired",
  "recommendation.changed",
  "invalid",
  "not_found",
  "forbidden",
]);

/** A changed scope invalidates both the token and the draft that produced it. */
export function recommendationRecovery(code?: string) {
  if (code === "recommendation.scope_changed") return "rewrite";
  return code && STALE_CONFIRMATION_CODES.has(code) ? "regenerate" : "retry";
}
