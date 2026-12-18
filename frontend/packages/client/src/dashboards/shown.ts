/**
 * Whether boards have a way in (UI 2.0, owner's call on 2026-12-17). The server keeps only an empty list and a fixed
 * Home layout, and has no route to make a board or pin a widget, so every way in led to an empty page or a failed
 * pin. Until the boards are real: no sidebar tool, no Search entry, no "See all", "+" or Organize on Home, and no
 * "Pin" on a chat chart. The pages stay, so an old link still opens. Turn this on together with the server routes.
 */
export const DASHBOARDS_SHOWN = false;
