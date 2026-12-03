export function keyOrigin(value) {
  const base = value.trim();
  const match = /^https?:\/\/([^/?#]+)(?:\/|$)/i.exec(base);
  if (!match || /[@%]|:$/.test(match[1]) || /[\s\x00-\x1f\x7f\\]|%(?![\da-f]{2})/i.test(base)) return null;
  try {
    return /[?#]/.test(base) ? null : new URL(base).origin;
  } catch {
    return null;
  }
}

// The native client appends its own operation path. Preserve any version or gateway prefix.
export function pastedModelEndpoint(value) {
  const base = value.trim();
  if (base.length > 2048) return null;
  const origin = keyOrigin(base);
  if (!origin) return null;
  const path = new URL(base).pathname.replace(/\/+$/, "");
  return origin + path.replace(/\/(?:models|chat\/completions|responses)$/, "");
}
