import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

/** Resize the two visible panes. The same divider follows the stacked layout. */
export function PaneDivider() {
  const { t } = useTranslation();
  const divider = useRef<HTMLDivElement>(null);
  const [stacked, setStacked] = useState(false);
  const [position, setPosition] = useState(50);

  useEffect(() => {
    const el = divider.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => setStacked(el.offsetWidth > el.offsetHeight));
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  useEffect(() => {
    const el = divider.current?.parentElement;
    el?.style.setProperty("--wb-split", position + "%");
    return () => { el?.style.removeProperty("--wb-split"); };
  }, [position]);

  const move = (value: number) => setPosition(Math.max(30, Math.min(70, Math.round(value))));
  return (
    <div className="wb-divider" ref={divider} role="separator" tabIndex={0}
      aria-label={t("workbench.tabs.resize")} aria-orientation={stacked ? "horizontal" : "vertical"}
      aria-valuenow={position} aria-valuemin={30} aria-valuemax={70}
      onDoubleClick={() => move(50)}
      onPointerDown={(event) => {
        if (event.button === 0) event.currentTarget.setPointerCapture(event.pointerId);
      }}
      onPointerMove={(event) => {
        if (!event.currentTarget.hasPointerCapture(event.pointerId)) return;
        const box = event.currentTarget.parentElement!.getBoundingClientRect();
        move(100 * (stacked ? (event.clientY - box.top) / box.height : (event.clientX - box.left) / box.width));
      }}
      onKeyDown={(event) => {
        if (event.key === (stacked ? "ArrowUp" : "ArrowLeft")) move(position - 5);
        else if (event.key === (stacked ? "ArrowDown" : "ArrowRight")) move(position + 5);
        else if (event.key === "Home") move(30);
        else if (event.key === "End") move(70);
        else if (event.key === "Enter") move(50);
        else return;
        event.preventDefault();
      }}
    />
  );
}
