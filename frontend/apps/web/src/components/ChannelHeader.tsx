import type { Channel } from "@vortoone/client";
import { CountBadge, Icon } from "@vortoone/ui";
import { useTranslation } from "react-i18next";
import { ChannelAvatar } from "@/components/ChannelAvatar";
import { ChannelPinsButton } from "@/components/ChannelPins";
import { useChannelWork } from "@/components/ChannelProjectProgress";
import { QueueButton } from "@/components/ComputerQueue";
import { useChannelMenu } from "@/components/entity-menus";
import { NavToggle } from "@/components/NavDrawer";
import { HeaderSearch } from "@/components/search/HeaderSearch";
import { ChannelThreadsButton } from "@/components/threads/ThreadLines";
import { entityMenu } from "@/lib/entity-menu";
import "./channel-header.css";

/**
 * A channel's header, as Discord's: `#` and the name, the topic beside it while it fits whole, then icon buttons
 * (threads with their count, pins, the channel's settings, members) and the workspace search's icon.
 */
export function ChannelHeader({
  channel,
  isMember,
  queueMachine,
  memberCount,
  onDetails,
  onSearch,
  searching,
  membersOpen,
  onMembers,
  boardOpen,
  onBoard,
}: {
  channel: Channel;
  isMember: boolean;
  /** The computer the channel's agents share: who waits in line for it shows first. */
  queueMachine: string | null;
  memberCount: number;
  /** The cog: the channel's details dialog (description, members, archive…). */
  onDetails: () => void;
  /** Enter in the search: its results in the panel. */
  onSearch: () => void;
  /** Its results are showing: the search stays open. */
  searching: boolean;
  /** The members column (a sheet on a phone) is showing. */
  membersOpen: boolean;
  onMembers: () => void;
  boardOpen: boolean;
  onBoard?: () => void;
}) {
  const { t } = useTranslation();
  const channelEntries = useChannelMenu();
  const settings = t("shell.sidebarMenu.channelSettings");
  return (
    <header className="channel__header">
      <NavToggle />
      <div className="ac-actline channel__line">
        <div className="channel__head-text" {...entityMenu(() => channelEntries(channel))}>
          <h1 className="channel__title">
            <ChannelAvatar channel={channel} size="md" editable />
            <span>{channel.name}</span>
          </h1>
          {channel.topic && (
            <span className="channel__topic">
              <span>{channel.topic}</span>
            </span>
          )}
        </div>
        <div className="channel__acts">
          <QueueButton machineId={queueMachine} />
          {onBoard && <ChannelWorkButton channelId={channel.id} open={boardOpen} onToggle={onBoard} />}
          {isMember && <ChannelThreadsButton channelId={channel.id} channelName={channel.name} />}
          {isMember && <ChannelPinsButton channelId={channel.id} channelName={channel.name} />}
          <button
            type="button"
            className="ac-btn ac-btn--ghost ac-btn--icon channel__icon channel__cog"
            aria-label={settings}
            title={settings}
            onClick={onDetails}
          >
            <Icon name="cog" />
          </button>
          {memberCount > 0 && (
            <button
              type="button"
              className="ac-btn ac-btn--ghost ac-btn--icon channel__icon channel__members-toggle"
              aria-label={t("channel.membersButton", { count: memberCount })}
              aria-pressed={membersOpen}
              title={t(membersOpen ? "channel.header.hideMembers" : "channel.header.showMembers")}
              onClick={onMembers}
            >
              <Icon name="members" />
            </button>
          )}
          {isMember && channel.canRead === undefined &&
            <HeaderSearch channelId={channel.id} onOpen={onSearch} searching={searching} />}
        </div>
      </div>
    </header>
  );
}

/**
 * Channel work (UI 2.0 decision 8): opens its panel, and says how much work is under way there, as the strip over the
 * conversation did before it moved into the panel. Only where the channel has one (a team's).
 */
function ChannelWorkButton({ channelId, open, onToggle }: { channelId: string; open: boolean; onToggle: () => void }) {
  const { t } = useTranslation();
  const working = useChannelWork(channelId).work.length;
  return (
    <button
      type="button"
      className="ac-btn ac-btn--ghost ac-btn--icon channel__icon channel__board-toggle"
      aria-label={working > 0 ? t("channelWork.buttonWorking", { count: working }) : t("channelWork.title")}
      aria-pressed={open}
      title={t("channelWork.title")}
      onClick={onToggle}
    >
      <Icon name="list" />
      <span className="channel__board-label">{t("channelWork.title")}</span>
      {working > 0 && (
        <CountBadge className="channel__icon-count" aria-hidden="true">
          {working}
        </CountBadge>
      )}
    </button>
  );
}
