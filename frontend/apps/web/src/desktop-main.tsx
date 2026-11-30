/** The full application rendered in its desktop shell, with the upstream routes and layout intact. */
import { desktopMetadata, markDesktopPreview } from "./lib/desktop-metadata";

const wantsDesktopPreview =
  import.meta.env.DEV &&
  (import.meta.env.VITE_DESKTOP_PREVIEW === "1" ||
    new URLSearchParams(window.location.search).get("desktopPreview") === "1");
if (wantsDesktopPreview && !desktopMetadata()) markDesktopPreview();
await import("./main");
