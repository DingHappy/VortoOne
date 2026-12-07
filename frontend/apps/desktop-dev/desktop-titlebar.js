// Appearance metadata for the native main window; no runner or account-management capabilities.
window.__agentesDesktop = window.__vortooneDesktop = Object.freeze({
  platform,
  personalCodexHandoff: platform === "mac",
  renderer: "gpu",
  desktopSetupModelSettings: true,
  desktopQuickModelSettings: true,
  desktopDeepSeekModelSettings: true,
  desktopHomeModelSettings: true,
  desktopMicrophoneSettings: platform === "mac",
  personalOpenCodeHandoff: platform === "mac",
  personalOpenCodeDesktopHandoff: desktopOpenCode,
});
