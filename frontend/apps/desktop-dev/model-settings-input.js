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

export function setModelEndpoint(service, address) {
  const previous = service.baseUrl.trim().replace(/\/+$/, "");
  const next = address.trim().replace(/\/+$/, "");
  service.baseUrl = address;
  if (previous === next) return false;

  const hadModels = service.models.size > 0 || service.manualValue.trim().length > 0;
  service.lookup = undefined;
  service.models.clear();
  service.manualValue = "";
  return hadModels;
}
