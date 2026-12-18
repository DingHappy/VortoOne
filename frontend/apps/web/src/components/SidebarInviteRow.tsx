import { useJoinRequests } from "@vortoone/client";
import { can } from "@vortoone/client/lib/permissions";
import { CountChip, Icon } from "@vortoone/ui";
import { useNavigate } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";
import { useInviteDialog } from "./invite/InviteDialog";
import { useOrg } from "./org-context";

/**
 * Members' last row (UI 2.0 decision 4): Invite members, for whoever may invite. While requests to join wait it says
 * how many and opens them (Settings › Invites, where they are answered); else the invite dialog.
 */
export function SidebarInviteRow() {
  const { t } = useTranslation();
  const { org } = useOrg();
  const navigate = useNavigate();
  const invite = useInviteDialog();
  const allowed = can(org, "invite_people");
  const requests = useJoinRequests(org.id, allowed).data?.length ?? 0;
  if (!allowed) return null;
  const toInvites = () =>
    void navigate({ to: "/org/$orgId/settings/$section", params: { orgId: org.id, section: "invites" } });
  return (
    <button
      type="button"
      className="sidebar__item sidebar__new-channel"
      onClick={requests > 0 || !invite ? toInvites : () => invite.open()}
    >
      <Icon name="plus" className="sidebar__channel-icon" />
      <span className="sidebar__item-label">{t("sidebarTabs.invite")}</span>
      {requests > 0 && <CountChip className="sidebar__count">{t("sidebarTabs.joinPending", { count: requests })}</CountChip>}
    </button>
  );
}
