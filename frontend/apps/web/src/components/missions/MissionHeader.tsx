import type { Mission, MissionControl, ThreadInfo } from "@vortoone/client";
import { useMissionAct, useMissionControl, useMissionParticipants, useMissionPlan } from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import {
  formatSpan,
  isOpenMission,
  missionCells,
  missionCellTitles,
  planCells,
  planCellTitles,
} from "@vortoone/client/lib/missions";
import { AvatarStack, Button, Icon, Menu, MenuItem, MenuSeparator } from "@vortoone/ui";
import { useNavigate } from "@tanstack/react-router";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useApi } from "@/api/context";
import { ActorAvatar, AgentAvatar, AgentSpinner } from "@/components/AgentAvatar";
import { NavToggle } from "@/components/NavDrawer";
import { useOrg } from "@/components/org-context";
import { useThreadWhere } from "@/components/threads/ThreadView";
import { useDirectory } from "@/hooks/useDirectory";
import { useToast } from "@/lib/toast";
import { MissionStatusChip, MissionStrip, useElapsedNow } from "./MissionBits";
import { CloseMissionDialog, ShareMissionDialog } from "./MissionDialogs";
import { MissionSettingsDialog } from "./MissionSettings";

/**
 * 设了目标的话题：话题头就是目标的头（ADR-038 第 7 步）。第一行：返回、负责的 agent、标题、状态、在哪，
 * 拍板人，「⋯」里是开始、暂停、继续、立刻停下、拍板人、收尾和设置。第二行：计划进度条、正在做、在等谁、
 * 做了多久。往回翻对话时收成一行。还没开始的目标，拍板人在这里点「开始」。
 */
export function MissionThreadHeader({ thread, mission: m }: { thread: ThreadInfo; mission: Mission }) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const dir = useDirectory(org.id);
  const toast = useToast();
  const navigate = useNavigate();
  const where = useThreadWhere(thread);
  const plan = useMissionPlan(org.id, m.id);
  const people = useMissionParticipants(org.id, m.id);
  const control = useMissionControl(org.id);
  const api = useApi();
  const approveAll = useMissionAct(org.id, m.id, () => api.missions.approveProvisional(org.id, m.id));
  const [dialog, setDialog] = useState<"share" | "close" | "settings" | null>(null);
  const compact = useCompactOnScroll();
  const open = isOpenMission(m);
  const since = m.startedAt ?? m.createdAt;
  const now = useElapsedNow(since, open);
  const items = plan.data?.current?.items;
  const cells = items ? planCells(items, { offline: false }) : missionCells(m, { offline: false });
  const titles = items ? planCellTitles(items) : missionCellTitles(m);
  const waiting = m.pending.decisions + m.pending.provisional + (m.pending.deliveries ?? 0);
  const running = m.runningTasks;
  const draft = m.status === "proposed";
  const agentName = dir.agentById.get(m.agentId)?.name ?? "";
  const act = (action: MissionControl) =>
    control.mutate(
      { missionId: m.id, action },
      {
        onSuccess: (out) => {
          if (action === "stop") {
            toast.show(t("missions.toast.stopped", { count: out.canceledTasks ?? 0 }), "info", {
              label: t("missions.actions.resume"),
              run: () => act("resume"),
            });
          } else if (action === "start") toast.show(t("missions.new.created", { name: agentName }));
          else toast.show(t(`missions.toast.${action}`));
        },
        onError: (error) => toast.show(errorText(t, error), "error"),
      },
    );
  const who = [
    ...(people.data?.owner ? [people.data.owner] : []),
    ...(people.data?.setter ? [people.data.setter] : []),
    ...(people.data?.participants ?? []),
  ];
  const canClose = open && (m.canClose === true || m.canCancelDraft === true);
  const canSettings = open && (m.role === "owner" || m.setBy === true);
  const itemsLabel = t("missions.itemsLabel", { done: m.plan.done, count: m.plan.total });
  const strip = (
    <span className="mh__items">
      <b>
        {m.plan.total > 0
          ? t("missions.items", { done: m.plan.done, count: m.plan.total })
          : t("missions.list.noItems")}
      </b>
      <MissionStrip cells={cells} titles={titles} agentId={m.agentId} label={itemsLabel} />
    </span>
  );
  const back = () =>
    void navigate({ to: "/org/$orgId/c/$channelId", params: { orgId: org.id, channelId: thread.channelId } });
  return (
    <header className="channel__header thread-head mh" data-compact={compact || undefined} data-mission={m.id}>
      <div className="mh__row">
        <div className="mh__lead">
          <NavToggle />
          <Button
            size="sm"
            variant="ghost"
            iconOnly
            icon="chevronLeft"
            aria-label={t("threads.view.backTo", { where })}
            title={t("threads.view.backTo", { where })}
            onClick={back}
          />
          <AgentAvatar agentId={m.agentId} name={agentName} size="sm" running={running > 0} />
        </div>
        {/* The title and the header's buttons: the buttons go under a title that can't keep its line beside them. */}
        <div className="mh__main ac-actline">
          <div className="mh__text">
            <div className="mh__line">
              <h1 className="channel__title mh__title">{m.title}</h1>
              <MissionStatusChip mission={m} />
            </div>
            <span className="channel__topic mh__meta">{t("missions.header.meta", { where })}</span>
          </div>
          <span className="mh__mini">{strip}</span>
          <div className="mh__end">
            {open && draft && m.canAct && (
              <Button size="sm" variant="primary" icon="play" loading={control.isPending} onClick={() => act("start")}>
                {t("missions.menu.start")}
              </Button>
            )}
            {who.length > 0 && (
              <button
                type="button"
                className="mi-pill mh__people"
                onClick={() => setDialog("share")}
                aria-label={t("missions.pinned.people", { count: who.length })}
                title={who.map((p) => p.name).join(", ")}
              >
                <AvatarStack aria-label={who.map((p) => p.name).join(", ")}>
                  {who.slice(0, 3).map((p) => (
                    <ActorAvatar key={p.userId} actor={{ type: "person", id: p.userId }} name={p.name} size="xs" />
                  ))}
                </AvatarStack>
                {who.length > 3 && <small>+{who.length - 3}</small>}
              </button>
            )}
            <Menu
              align="end"
              label={t("missions.menu.label")}
              trigger={<Button size="sm" variant="ghost" iconOnly icon="more" aria-label={t("missions.pinned.more")} />}
            >
              {open && m.canAct && draft && (
                <MenuItem icon="play" description={t("missions.menu.startHint")} onSelect={() => act("start")}>
                  {t("missions.menu.start")}
                </MenuItem>
              )}
              {open && m.canAct && (m.status === "active" || m.status === "awaiting_close") && (
                <MenuItem icon="pause" description={t("missions.menu.pauseHint")} onSelect={() => act("pause")}>
                  {t("missions.menu.pause")}
                </MenuItem>
              )}
              {open && m.canAct && m.status === "paused" && (
                <MenuItem icon="play" description={t("missions.menu.resumeHint")} onSelect={() => act("resume")}>
                  {t("missions.menu.resume")}
                </MenuItem>
              )}
              {open && m.canAct && !draft && (
                <MenuItem icon="stop" description={t("missions.menu.stopHint")} onSelect={() => act("stop")}>
                  {t("missions.menu.stop")}
                </MenuItem>
              )}
              <MenuItem icon="members" description={t("missions.menu.shareHint")} onSelect={() => setDialog("share")}>
                {t("missions.menu.share")}
              </MenuItem>
              {canClose && (
                <MenuItem
                  icon="archive"
                  danger
                  description={t(m.canCancelDraft ? "missions.close.draftText" : "missions.menu.closeHint")}
                  onSelect={() => setDialog("close")}
                >
                  {t(m.canCancelDraft ? "missions.close.cancelDraft" : "missions.menu.close")}
                </MenuItem>
              )}
              {canSettings && (
                <>
                  <MenuSeparator />
                  <MenuItem icon="settings" onSelect={() => setDialog("settings")}>
                    {t("missions.menu.settings")}
                  </MenuItem>
                </>
              )}
            </Menu>
          </div>
        </div>
      </div>
      <div className="mh__strip">
        {strip}
        {running > 0 && m.latestStep?.status !== "queued" && (
          <span className="mi-pill">
            <AgentSpinner agentId={m.agentId} />
            {t("missions.pinned.running", { count: running })}
          </span>
        )}
        {waiting > 0 && (
          <span className={m.canAct ? "mi-pill mi-pill--need" : "mi-pill"}>
            <Icon name="waiting" size={14} />
            {t("missions.pinned.waiting", { count: waiting })}
          </span>
        )}
        {open && !draft && (
          <span className="mi-pill">
            <Icon name="clock" size={14} />
            {t("missions.pinned.since", { span: formatSpan(t, (now - Date.parse(since)) / 1000) })}
          </span>
        )}
        {open && m.canAct && m.pending.provisional > 0 && (
          <Button
            size="sm"
            icon="check"
            loading={approveAll.isPending}
            onClick={() =>
              approveAll.mutate(undefined, {
                onSuccess: (out) => toast.show(t("missions.decision.approvedAll", { count: out.length })),
                onError: (error) => toast.show(errorText(t, error), "error"),
              })
            }
          >
            {t("missions.decision.approveAll", { count: m.pending.provisional })}
          </Button>
        )}
      </div>
      <ShareMissionDialog mission={m} open={dialog === "share"} onOpenChange={(o) => setDialog(o ? "share" : null)} />
      {canClose && (
        <CloseMissionDialog mission={m} open={dialog === "close"} onOpenChange={(o) => setDialog(o ? "close" : null)} />
      )}
      {canSettings && (
        <MissionSettingsDialog
          mission={m}
          open={dialog === "settings"}
          onOpenChange={(o) => setDialog(o ? "settings" : null)}
        />
      )}
    </header>
  );
}

/**
 * Folds the header while the person reads back through the conversation
 * (away from the live end, where chats sit) and opens it again at the end.
 * Two thresholds so the header's own change of height can't flip it back.
 */
export function useCompactOnScroll(fold = 240, unfold = 48) {
  const [compact, setCompact] = useState(false);
  useEffect(() => {
    const scroller = document.querySelector<HTMLElement>(".channel__messages");
    if (!scroller) return;
    let frame = 0;
    const read = () => {
      frame = 0;
      const fromEnd = scroller.scrollHeight - scroller.clientHeight - scroller.scrollTop;
      setCompact((c) => (c ? fromEnd > unfold : fromEnd > fold));
    };
    const onScroll = () => {
      if (!frame) frame = requestAnimationFrame(read);
    };
    scroller.addEventListener("scroll", onScroll, { passive: true });
    return () => {
      scroller.removeEventListener("scroll", onScroll);
      if (frame) cancelAnimationFrame(frame);
    };
  }, [fold, unfold]);
  return compact;
}

/**
 * 不是拍板人的人看话题目标：照样能说话，说的话 agent 下一步当资料读到；开始、暂停和拍板由拍板人来做。
 */
export function MissionMemberNote() {
  const { t } = useTranslation();
  return (
    <span className="mi-join">
      <span>{t("missions.memberNote")}</span>
    </span>
  );
}
