import { useSyncExternalStore } from "react";
import { storage } from "../../lib/storage";
import { parseLayout, type WorkspaceLayout } from "./layout";

const change = "vortoone:workbench-layout";

function subscribe(update: () => void) {
  window.addEventListener(change, update);
  window.addEventListener("storage", update);
  return () => {
    window.removeEventListener(change, update);
    window.removeEventListener("storage", update);
  };
}

export function useLayout(key: string) {
  const raw = useSyncExternalStore(
    subscribe,
    () => storage.get(key),
    () => null,
  );
  return parseLayout(raw);
}

export function saveLayout(key: string, layout: WorkspaceLayout | null) {
  const raw = layout && JSON.stringify(layout);
  if (raw) {
    if (!parseLayout(raw)) return false;
    storage.set(key, raw);
  } else storage.remove(key);
  if (storage.get(key) !== raw) return false;
  window.dispatchEvent(new Event(change));
  return true;
}
