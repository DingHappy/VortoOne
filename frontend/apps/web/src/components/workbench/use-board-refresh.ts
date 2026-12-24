import { useEffect, useEffectEvent } from "react";

// Manual assignments do not always produce a realtime event. Keep one timer
// across searches and selections, but always use the latest query callbacks.
export function useBoardRefresh(enabled: boolean, refresh: () => void) {
  const tick = useEffectEvent(() => {
    if (!document.hidden) refresh();
  });
  useEffect(() => {
    if (!enabled) return;
    const timer = setInterval(tick, 30_000);
    window.addEventListener("focus", tick);
    return () => {
      clearInterval(timer);
      window.removeEventListener("focus", tick);
    };
  }, [enabled]);
}
