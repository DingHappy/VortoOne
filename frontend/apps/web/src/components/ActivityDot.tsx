import { useTranslation } from "react-i18next";
import "./activity-dot.css";

/** What a dot says (UI 2.0): something waits on you, an agent is working, or only something new. */
export type Activity = "wait" | "work" | "new";

/** The dot, and what it means for screen readers. */
export function ActivityDot({ activity }: { activity: Activity }) {
  const { t } = useTranslation();
  return (
    <>
      <span className="activity-dot" data-activity={activity} aria-hidden="true" />
      <span className="ac-visually-hidden">{t(`sidebarTabs.activity.${activity}`)}</span>
    </>
  );
}
