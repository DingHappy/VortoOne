import { isLoopback } from "@vortoone/client/lib/server";

interface DesktopMetadata {
  platform?: unknown;
  personalCodexHandoff?: unknown;
  renderer?: unknown;
  desktopSetupModelSettings?: unknown;
  desktopHomeModelSettings?: unknown;
  desktopQuickModelSettings?: unknown;
  desktopDeepSeekModelSettings?: unknown;
  desktopMicrophoneSettings?: unknown;
  personalOpenCodeHandoff?: unknown;
  personalOpenCodeDesktopHandoff?: unknown;
  system?: unknown;
  connectorReturn?: unknown;
  workspaces?: unknown;
  servers?: unknown;
  appIcon?: unknown;
  files?: unknown;
  contextMenu?: unknown;
}

interface DesktopMetadataWindow {
  __vortooneDesktop?: DesktopMetadata;
  __agentesDesktop?: DesktopMetadata;
  __vortooneNativeUpdateCheck?: unknown;
}

/** Intercepted by the native live window, which checks the caller's origin and page. */
export const NATIVE_MODEL_SETTINGS_PATH = "/onboarding/native-model-settings";
export const NATIVE_QUICK_MODEL_SETTINGS_PATH = "/onboarding/native-quick-model-settings";
export const NATIVE_MODEL_TESTED_EVENT = "vortoone:desktop-model-tested";
export const NATIVE_UPDATE_CHECK_PATH = "/settings/native-check-update";
export const NATIVE_MICROPHONE_SETTINGS_PATH = "/settings/native-open-microphone";

const NATIVE_UPDATE_CHECK_AVAILABILITY = "vortoone:native-update-check-availability";

/** The page and the native window can come from independently updated versions. */
export const NATIVE_OPEN_CODEX_PATH = "/settings/native-open-codex";
export const NATIVE_OPEN_OPENCODE_PATH = "/settings/native-open-opencode";
export const NATIVE_OPEN_OPENCODE_DESKTOP_PATH = "/settings/native-open-opencode-desktop";

export function desktopMetadata(
  host: DesktopMetadataWindow | undefined = typeof window === "undefined" ? undefined : (window as DesktopMetadataWindow),
) {
  return host?.__vortooneDesktop ?? host?.__agentesDesktop;
}

export function canOpenDesktopModelSettings(managed?: boolean) {
  return managed === true && typeof window !== "undefined" &&
    desktopMetadata()?.desktopHomeModelSettings === true && isLoopback(window.location.origin);
}

export function openDesktopModelSetup(configured: boolean) {
  const quick = !configured && desktopMetadata()?.desktopQuickModelSettings === true;
  window.location.assign(quick ? NATIVE_QUICK_MODEL_SETTINGS_PATH : NATIVE_MODEL_SETTINGS_PATH);
}

export function openDesktopDeepSeekModelSetup() {
  window.location.assign(desktopMetadata()?.desktopDeepSeekModelSettings === true
    ? "/settings/native-configure-deepseek"
    : NATIVE_MODEL_SETTINGS_PATH);
}

export function canOpenDesktopMicrophoneSettings(host?: DesktopMetadataWindow) {
  const metadata = desktopMetadata(host);
  return metadata?.platform === "mac" && metadata.desktopMicrophoneSettings === true;
}

export function nativeUpdateCheckAvailable() {
  return typeof window !== "undefined" && (window as DesktopMetadataWindow).__vortooneNativeUpdateCheck === true;
}

export function subscribeNativeUpdateCheck(changed: () => void) {
  const host = window;
  host.addEventListener(NATIVE_UPDATE_CHECK_AVAILABILITY, changed);
  return () => host.removeEventListener(NATIVE_UPDATE_CHECK_AVAILABILITY, changed);
}

/** Preview startup simulates only appearance. */
export function markDesktopPreview() {
  const host = window as DesktopMetadataWindow;
  host.__agentesDesktop = host.__vortooneDesktop = Object.freeze({ platform: "mac", renderer: "gpu" });
}
