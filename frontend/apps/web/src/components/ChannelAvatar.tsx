import type { Channel } from "@vortoone/client";
import { useChannelMembers } from "@vortoone/client";
import { Avatar, Button, cx, Popover } from "@vortoone/ui";
import { type ChangeEvent, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { useTranslation } from "react-i18next";
import { AgentAvatar } from "@/components/AgentAvatar";
import { useOrg } from "@/components/org-context";
import { useDirectory } from "@/hooks/useDirectory";
import { buildCollageSlots } from "@/lib/channel-avatar";
import { STORAGE_KEYS, storage } from "@/lib/storage";
import { useToast } from "@/lib/toast";
import "./channel-avatar.css";

const COVER_EVENT = "vortoone:channel-cover-changed";
const MAX_COVERS = 40;
const COVER_SIZE = 96;

type CoverMap = Record<string, string>;

function readCovers(): CoverMap {
  try {
    const raw = storage.get(STORAGE_KEYS.channelCovers);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return {};
    const out: CoverMap = {};
    for (const [k, v] of Object.entries(parsed)) {
      if (typeof v === "string" && v.startsWith("data:image/")) out[k] = v;
    }
    return out;
  } catch {
    return {};
  }
}

let cachedRaw: string | null | undefined;
let cachedMap: CoverMap = {};

function getCoverSnapshot(key: string): string | null {
  const raw = storage.get(STORAGE_KEYS.channelCovers);
  if (raw !== cachedRaw) {
    cachedRaw = raw;
    cachedMap = readCovers();
  }
  return cachedMap[key] ?? null;
}

function subscribeCovers(onChange: () => void) {
  if (typeof window === "undefined") return () => {};
  const onStorage = (e: StorageEvent) => {
    if (e.key === STORAGE_KEYS.channelCovers) onChange();
  };
  window.addEventListener(COVER_EVENT, onChange);
  window.addEventListener("storage", onStorage);
  return () => {
    window.removeEventListener(COVER_EVENT, onChange);
    window.removeEventListener("storage", onStorage);
  };
}

export function setChannelCover(orgId: string, channelId: string, dataUrl: string | null) {
  const key = `${orgId}:${channelId}`;
  const map = { ...readCovers() };
  if (dataUrl) {
    delete map[key];
    map[key] = dataUrl;
    const keys = Object.keys(map);
    if (keys.length > MAX_COVERS) {
      for (const oldest of keys.slice(0, keys.length - MAX_COVERS)) delete map[oldest];
    }
  } else {
    delete map[key];
  }
  const serialized = JSON.stringify(map);
  storage.set(STORAGE_KEYS.channelCovers, serialized);
  cachedRaw = serialized;
  cachedMap = map;
  if (typeof window !== "undefined") window.dispatchEvent(new Event(COVER_EVENT));
}

export function useChannelCover(orgId: string, channelId: string): string | null {
  const key = `${orgId}:${channelId}`;
  return useSyncExternalStore(
    subscribeCovers,
    () => getCoverSnapshot(key),
    () => null,
  );
}

/** Center-crops and compresses a chosen cover image into a compact 96x96 JPEG data URL. */
function compressCoverFile(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error("read failed"));
    reader.onload = () => {
      const src = typeof reader.result === "string" ? reader.result : "";
      if (!src) return reject(new Error("empty image"));
      const img = new Image();
      img.onerror = () => reject(new Error("decode failed"));
      img.onload = () => {
        const canvas = document.createElement("canvas");
        canvas.width = COVER_SIZE;
        canvas.height = COVER_SIZE;
        const ctx = canvas.getContext("2d");
        if (!ctx) return reject(new Error("canvas unavailable"));
        const side = Math.min(img.width, img.height);
        const sx = (img.width - side) / 2;
        const sy = (img.height - side) / 2;
        ctx.drawImage(img, sx, sy, side, side, 0, 0, COVER_SIZE, COVER_SIZE);
        resolve(canvas.toDataURL("image/jpeg", 0.85));
      };
      img.src = src;
    };
    reader.readAsDataURL(file);
  });
}

function hashSeed(input: string): number {
  let h = 0;
  for (let i = 0; i < input.length; i++) h = (h * 31 + input.charCodeAt(i)) | 0;
  return Math.abs(h);
}

function initialsFor(name: string): string {
  const clean = name.trim();
  if (!clean) return "#";
  const parts = clean.split(/[-_.\s]+/).filter(Boolean);
  if (parts.length > 1) return `${Array.from(parts[0] ?? "")[0] ?? ""}${Array.from(parts[1] ?? "")[0] ?? ""}`.toUpperCase();
  return Array.from(clean).slice(0, 2).join("").toUpperCase();
}

type CollageTile =
  | { kind: "agent"; id: string; name: string }
  | { kind: "person"; id: string; name: string; imageUrl?: string | null };

function ChannelAvatarFace({
  channel,
  size = "sm",
  cover,
  tiles,
  className,
}: {
  channel: Channel;
  size: "sm" | "md" | "lg";
  cover: string | null;
  tiles: CollageTile[];
  className?: string;
}) {
  if (cover) {
    return (
      <span className={cx("ch-avatar", `ch-avatar--${size}`, className)} aria-hidden="true">
        <img src={cover} alt="" className="ch-avatar__img" />
      </span>
    );
  }
  if (tiles.length === 0) {
    return (
      <span className={cx("ch-avatar", `ch-avatar--${size}`, className)} aria-hidden="true">
        <span className="ch-avatar__fallback">{initialsFor(channel.name)}</span>
      </span>
    );
  }
  const slots = buildCollageSlots(tiles);
  const isQuad = slots.length === 4;
  const avatarSize = size === "lg" ? "sm" : "xs";
  return (
    <span
      className={cx("ch-avatar", `ch-avatar--${size}`, isQuad && "ch-avatar--quad", className)}
      data-count={tiles.length}
      data-layout={isQuad ? "quad" : "single"}
      aria-hidden="true"
    >
      {slots.map((tile, index) =>
        tile ? (
          <span key={`${tile.kind}:${tile.id}`} className="ch-avatar__tile">
            {tile.kind === "agent" ? (
              <AgentAvatar agentId={tile.id} name={tile.name} size={avatarSize} framed />
            ) : (
              <Avatar kind="person" name={tile.name} imageUrl={tile.imageUrl} size={avatarSize} framed />
            )}
          </span>
        ) : (
          <span key={`empty:${index}`} className="ch-avatar__tile ch-avatar__tile--empty" />
        ),
      )}
    </span>
  );
}

/**
 * Channel member-collage avatar with optional custom cover image upload (UI 2.0).
 * Replaces the plain `#` symbol in the sidebar and channel header.
 */
export function ChannelAvatar({
  channel,
  size = "sm",
  editable = false,
  fetchMembers = true,
  className,
}: {
  channel: Channel;
  size?: "sm" | "md" | "lg";
  /** Click opens a popover to upload or reset a custom cover image (used in ChannelHeader). */
  editable?: boolean;
  /** Whether to query channel members from the API; falls back to cached/workspace roster when false. */
  fetchMembers?: boolean;
  className?: string;
}) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const dir = useDirectory(org.id);
  const toast = useToast();
  const cover = useChannelCover(org.id, channel.id);
  const members = useChannelMembers(org.id, channel.id, fetchMembers && channel.isMember);
  const [open, setOpen] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);

  const tiles = useMemo<CollageTile[]>(() => {
    const out: CollageTile[] = [];
    const seen = new Set<string>();
    const addAgent = (id: string) => {
      if (out.length >= 4 || seen.has(`a:${id}`)) return;
      const a = dir.agentById.get(id);
      if (!a) return;
      seen.add(`a:${id}`);
      out.push({ kind: "agent", id: a.id, name: a.name });
    };
    const addPerson = (id: string) => {
      if (out.length >= 4 || seen.has(`p:${id}`)) return;
      const m = dir.memberById.get(id);
      if (!m) return;
      seen.add(`p:${id}`);
      out.push({ kind: "person", id: m.userId, name: m.name, imageUrl: m.avatarUrl ?? m.image });
    };

    const roster = members.data ?? [];
    if (roster.length > 0) {
      // Show agents first so slime identities shine in the collage, followed by human teammates.
      for (const entry of roster) if (entry.type === "agent") addAgent(entry.id);
      for (const entry of roster) if (entry.type === "person") addPerson(entry.id);
      return out;
    }

    // Fallback before channel members load: deterministic slice of workspace agents & members.
    const pool: CollageTile[] = [
      ...dir.agents.map((a): CollageTile => ({ kind: "agent", id: a.id, name: a.name })),
      ...dir.members.map(
        (m): CollageTile => ({ kind: "person", id: m.userId, name: m.name, imageUrl: m.avatarUrl ?? m.image }),
      ),
    ];
    if (pool.length === 0) return [];
    const offset = hashSeed(channel.id) % pool.length;
    const count = Math.min(4, pool.length);
    for (let i = 0; i < count; i++) {
      const item = pool[(offset + i) % pool.length];
      if (item) out.push(item);
    }
    return out;
  }, [channel.id, dir.agentById, dir.agents, dir.memberById, dir.members, members.data]);

  const face = <ChannelAvatarFace channel={channel} size={size} cover={cover} tiles={tiles} className={className} />;

  if (!editable) return face;

  const onFile = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    try {
      const dataUrl = await compressCoverFile(file);
      setChannelCover(org.id, channel.id, dataUrl);
      toast.show(t("channelCover.saved"), "success");
      setOpen(false);
    } catch {
      toast.show(t("channelCover.tooLarge"), "error");
    }
  };

  const onReset = () => {
    setChannelCover(org.id, channel.id, null);
    toast.show(t("channelCover.resetDone"), "info");
    setOpen(false);
  };

  return (
    <Popover
      open={open}
      onOpenChange={setOpen}
      side="bottom"
      align="start"
      label={t("channelCover.label")}
      className="ch-cover-pop"
      trigger={
        <button
          type="button"
          className="ch-avatar-btn"
          aria-label={t("channelCover.label")}
          title={t("channelCover.label")}
        >
          {face}
        </button>
      }
    >
      <div className="ch-cover-pop__head">
        <ChannelAvatarFace channel={channel} size="lg" cover={cover} tiles={tiles} />
        <div className="ch-cover-pop__meta">
          <span className="ch-cover-pop__title">{channel.name}</span>
          <span className="ch-cover-pop__hint">{t("channelCover.hint")}</span>
        </div>
      </div>
      <div className="ch-cover-pop__acts">
        <input
          ref={fileRef}
          type="file"
          accept="image/*"
          className="ch-cover-pop__file"
          onChange={(e) => void onFile(e)}
        />
        <Button size="sm" variant="primary" icon="upload" onClick={() => fileRef.current?.click()}>
          {t("channelCover.upload")}
        </Button>
        {cover && (
          <Button size="sm" variant="ghost" icon="refresh" onClick={onReset}>
            {t("channelCover.reset")}
          </Button>
        )}
      </div>
    </Popover>
  );
}
