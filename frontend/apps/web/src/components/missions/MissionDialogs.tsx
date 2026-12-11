import type { Mission } from "@vortoone/client";
import {
  keys,
  refreshMission,
  useChannels,
  useCloseMission,
  useCreateMission,
  useEligibleAgents,
  useMissionControl,
  useMissionParticipants,
} from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import {
  Button,
  Dialog,
  DialogBody,
  DialogFooter,
  GroupHeading,
  Icon,
  Locked,
  Menu,
  MenuItem,
  overLimit,
  RadioCard,
  RadioGroup,
  SearchField,
  Select,
  Switch,
  Textarea,
} from "@vortoone/ui";
import { useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { useId, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { useApi } from "@/api/context";
import { ActorAvatar, AgentAvatar } from "@/components/AgentAvatar";
import { useOrg } from "@/components/org-context";
import { useDirectory } from "@/hooks/useDirectory";
import { useTextLimit } from "@/hooks/useTextLimit";
import { useToast } from "@/lib/toast";
import "./missions.css";

/**
 * 话题目标的对话框（ADR-038 第 7 步：Mission 并进话题）：给话题设目标、收尾、管拍板人。
 * 设目标：所有者和成员都能设；负责的 agent 是能推进目标的原生 agent 或 Harness Hub 的团队 agent（服务端标出谁不行、为什么）。
 * 从话题里设就用这个话题；从别处设，先在选的团队频道里用目标开一个话题。设好就开始推进。
 * 拍板人：所有者、设目标的人和所有者点名的「决定」成员；没有加入申请、评论身份。
 */

// ── 设目标 ───────────────────────────────────────────────────────────────────

export function NewMissionDialog({
  open,
  onOpenChange,
  initialGoal = "",
  initialAgentId,
  initialChannelId,
  threadId,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  initialGoal?: string;
  initialAgentId?: string;
  initialChannelId?: string;
  /** 给这个话题设目标；没有就在选的频道里开一个新话题。 */
  threadId?: string;
}) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const api = useApi();
  const dir = useDirectory(org.id);
  const toast = useToast();
  const navigate = useNavigate();
  const channels = useChannels(org.id);
  const create = useCreateMission(org.id);
  const control = useMissionControl(org.id);
  const eligible = useEligibleAgents(org.id, open);
  const choices = (eligible.data ?? []).flatMap((e) => {
    const a = dir.agentById.get(e.agentId);
    return a ? [{ ...a, eligible: e.eligible !== false, reason: e.reason ?? null }] : [];
  });
  const agents = choices.filter((a) => a.eligible);
  const blocked = choices.filter((a) => !a.eligible);
  const [goal, setGoal] = useState(initialGoal);
  const goalLimit = useTextLimit(2000);
  const [agentId, setAgentId] = useState(initialAgentId ?? "");
  // 只有团队频道里能设目标（私信、个人频道不行）
  const teamChannels = (channels.data ?? []).filter((c) => c.isMember && c.id.startsWith("ch_"));
  const [channelId, setChannelId] = useState(
    initialChannelId && teamChannels.some((c) => c.id === initialChannelId) ? initialChannelId : "",
  );
  const where = channelId || teamChannels[0]?.id || "";
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const agent = agents.find((a) => a.id === agentId) ?? agents[0];
  const none = eligible.isSuccess && agents.length === 0;
  const goalId = useId();
  const submit = async () => {
    const text = goal.trim();
    if (!agent || !text || overLimit(goal, goalLimit)) return;
    setError(null);
    setBusy(true);
    try {
      // 不在话题里设：先用目标在频道里开一个话题
      const topic = threadId ?? (await api.chat.post(org.id, where, { body: text })).id;
      const mission = await create.mutateAsync({ agentId: agent.id, goal: text, threadId: topic });
      try {
        await control.mutateAsync({ missionId: mission.id, action: "start" });
        toast.show(t("missions.new.created", { name: agent.name }));
      } catch (e) {
        // 目标已经设好了，只是没能开始：话题头上可以再点开始
        toast.show(errorText(t, e), "error");
      }
      onOpenChange(false);
      setGoal("");
      if (topic !== threadId) {
        void navigate({ to: "/org/$orgId/threads/$threadId", params: { orgId: org.id, threadId: topic } });
      }
    } catch (e) {
      setError(errorText(t, e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title={t("missions.new.title")}
      description={t("missions.new.text")}
      closeLabel={t("common.close")}
    >
      <Locked when={busy}>
        <DialogBody>
          <div className="ac-field">
            <label className="ac-field__label" htmlFor={goalId}>
              {t("missions.new.goal")}
            </label>
            <Textarea
              id={goalId}
              rows={3}
              value={goal}
              limit={goalLimit}
              placeholder={t("missions.new.goalPlaceholder")}
              onChange={(e) => setGoal(e.target.value)}
            />
          </div>
          {none ? (
            <div className="mi-notes mi-agent-empty" role="status">
              <span className="ac-iconline">
                <Icon name="info" size={14} />
                <b>{t("missions.new.noEligibleTitle")}</b>
              </span>
              <span>{t("missions.new.noEligibleText")}</span>
            </div>
          ) : (
            <div className="ac-field">
              <span className="ac-field__label">{t("missions.new.agent")}</span>
              <Select
                aria-label={t("missions.new.agent")}
                value={agent?.id}
                onValueChange={setAgentId}
                placeholder={eligible.isPending ? "…" : undefined}
                options={[...agents, ...blocked].map((a) => ({
                  value: a.id,
                  label: a.name,
                  disabled: !a.eligible,
                  description: a.eligible ? undefined : t(`missions.new.reason.${a.reason ?? "exec_off"}`),
                  leading: <AgentAvatar agentId={a.id} name={a.name} size="sm" />,
                }))}
              />
            </div>
          )}
          {!threadId && (
            <div className="ac-field">
              <span className="ac-field__label">{t("missions.new.channel")}</span>
              <Select
                aria-label={t("missions.new.channel")}
                value={where || undefined}
                onValueChange={setChannelId}
                placeholder={t("missions.new.pickChannel")}
                options={teamChannels.map((c) => ({ value: c.id, label: `#${c.name}` }))}
              />
              <span className="mi-hint">{t("missions.new.homeHint")}</span>
            </div>
          )}
          <div className="mi-notes ac-iconline">
            <Icon name="flag" size={14} />
            <span>{t("missions.new.stops")}</span>
          </div>
          {error && (
            <p className="ac-field__error" role="alert">
              {error}
            </p>
          )}
        </DialogBody>
      </Locked>
      <DialogFooter>
        <Button onClick={() => onOpenChange(false)}>{t("common.cancel")}</Button>
        <Button
          variant="primary"
          disabled={!goal.trim() || overLimit(goal, goalLimit) || !agent || (!threadId && !where)}
          loading={busy}
          onClick={() => void submit()}
        >
          {t("missions.new.start")}
        </Button>
      </DialogFooter>
    </Dialog>
  );
}

// ── 收尾 ─────────────────────────────────────────────────────────────────────

export function CloseMissionDialog({
  mission,
  open,
  onOpenChange,
}: {
  mission: Mission;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const dir = useDirectory(org.id);
  const toast = useToast();
  const close = useCloseMission(org.id);
  const [outcome, setOutcome] = useState<"done" | "canceled">("done");
  const [wiki, setWiki] = useState(true);
  const wikiId = useId();
  const agent = dir.agentById.get(mission.agentId)?.name ?? "";
  const draft = mission.canCancelDraft === true;
  const submittedOutcome = draft ? "canceled" : outcome;
  const saveToWiki = !draft && wiki;
  const submit = () =>
    close.mutate(
      {
        missionId: mission.id,
        outcome: submittedOutcome,
        saveToWiki,
      },
      {
        onSuccess: () => {
          onOpenChange(false);
          toast.show(
            draft
              ? t("missions.close.draftCanceled")
              : saveToWiki
                ? t(`missions.close.toastWiki.${outcome}`, { name: agent, title: mission.title })
                : t(`missions.close.toast.${outcome}`),
          );
        },
        onError: (error) => toast.show(errorText(t, error), "error"),
      },
    );
  if (draft)
    return (
      <Dialog
        open={open}
        onOpenChange={onOpenChange}
        width={520}
        title={t("missions.close.cancelDraft")}
        description={t("missions.close.draftText")}
        closeLabel={t("common.close")}
      >
        <DialogFooter>
          <Button onClick={() => onOpenChange(false)}>{t("common.back")}</Button>
          <Button variant="primary" loading={close.isPending} onClick={submit}>
            {t("missions.close.cancelDraft")}
          </Button>
        </DialogFooter>
      </Dialog>
    );
  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      width={520}
      title={t("missions.close.title")}
      description={t("missions.close.text", {
        title: mission.title,
        done: mission.plan.done,
        total: mission.plan.total,
      })}
      closeLabel={t("common.cancel")}
    >
      <Locked when={close.isPending}>
        <DialogBody>
          <RadioGroup
            value={outcome}
            onValueChange={setOutcome}
            aria-label={t("missions.close.outcome")}
            style={{ display: "grid", gap: 8 }}
          >
            <RadioCard
              value="done"
              id="mission-close-done"
              checked={outcome === "done"}
              title={t("missions.close.done")}
              description={t("missions.close.doneText")}
            />
            <RadioCard
              value="canceled"
              id="mission-close-canceled"
              checked={outcome === "canceled"}
              title={t("missions.close.canceled")}
              description={t("missions.close.canceledText")}
            />
          </RadioGroup>
          <div className="mi-optrow">
            <div>
              <label htmlFor={wikiId}>{t("missions.close.wiki")}</label>
              <small>{t("missions.close.wikiText", { name: agent, title: mission.title })}</small>
            </div>
            <Switch id={wikiId} checked={wiki} onCheckedChange={setWiki} />
          </div>
          {mission.runningTasks > 0 && (
            <div className="mi-notes ac-iconline">
              <Icon name="stop" size={14} />
              <span>{t("missions.close.runningNoComputer", { count: mission.runningTasks })}</span>
            </div>
          )}
        </DialogBody>
      </Locked>
      <DialogFooter>
        <Button onClick={() => onOpenChange(false)}>{t("common.cancel")}</Button>
        <Button variant="primary" loading={close.isPending} onClick={submit}>
          {outcome === "done" ? t("missions.close.confirmDone") : t("missions.close.confirmCanceled")}
        </Button>
      </DialogFooter>
    </Dialog>
  );
}

// ── 拍板人 ───────────────────────────────────────────────────────────────────

/** 谁能拍板：所有者、设目标的人，加上所有者点名的「决定」成员（只有所有者能加、能移除）。 */
export function ShareMissionDialog({
  mission,
  open,
  onOpenChange,
}: {
  mission: Mission;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const { t } = useTranslation();
  const { org, me } = useOrg();
  const api = useApi();
  const qc = useQueryClient();
  const dir = useDirectory(org.id);
  const toast = useToast();
  const people = useMissionParticipants(org.id, mission.id, open);
  const [q, setQ] = useState("");
  const [busy, setBusy] = useState(false);
  const list = people.data;
  const taken = new Set(
    [list?.owner?.userId, list?.setter?.userId, ...(list?.participants ?? []).map((p) => p.userId)].filter(Boolean),
  );
  const query = q.trim().toLowerCase();
  const matches = useMemo(
    () =>
      query
        ? dir.members
            .filter((m) => !taken.has(m.userId))
            .filter((m) => `${m.name} ${m.handle} ${m.email}`.toLowerCase().includes(query))
            .slice(0, 6)
        : [],
    [dir.members, query, taken],
  );
  const manage = mission.canManage;
  const run = async (work: () => Promise<unknown>, done?: string) => {
    setBusy(true);
    try {
      const out = await work();
      if (out && typeof out === "object" && "owner" in out) {
        qc.setQueryData(keys.missionPart(org.id, mission.id, "participants"), out);
      }
      refreshMission(qc, org.id, mission.id, ["participants"]);
      if (done) toast.show(done);
    } catch (error) {
      toast.show(errorText(t, error), "error");
    } finally {
      setBusy(false);
    }
  };
  const you = (userId: string) => (userId === me.user.id ? <small> · {t("missions.share.you")}</small> : null);
  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title={t("missions.share.title")}
      description={t("missions.share.text")}
      closeLabel={t("common.close")}
      width={520}
    >
      <Locked when={busy}>
        <DialogBody>
          {manage && (
            <>
              <SearchField
                size="sm"
                value={q}
                onChange={(e) => setQ(e.target.value)}
                placeholder={t("missions.share.search")}
                aria-label={t("missions.share.search")}
                onClear={() => setQ("")}
                clearLabel={t("filters.clearSearch")}
              />
              {matches.length > 0 && (
                <ul className="mi-people" style={{ marginTop: 8 }}>
                  {matches.map((m) => (
                    <li key={m.userId} className="mi-person">
                      <ActorAvatar actor={{ type: "person", id: m.userId }} name={m.name} size="sm" />
                      <span className="mi-person__name">{m.name}</span>
                      <Button
                        size="sm"
                        icon="plus"
                        onClick={() =>
                          void run(
                            () => api.missions.setParticipant(org.id, mission.id, m.userId, "decide"),
                            t("missions.share.added", { name: m.name }),
                          ).then(() => setQ(""))
                        }
                      >
                        {t("missions.share.add")}
                      </Button>
                    </li>
                  ))}
                </ul>
              )}
              {query && matches.length === 0 && <p className="mi-hint">{t("missions.share.noMatch")}</p>}
            </>
          )}
          <GroupHeading level={3} title={t("missions.share.who")} />
          <ul className="mi-people">
            {list?.owner && (
              <li className="mi-person">
                <ActorAvatar actor={{ type: "person", id: list.owner.userId }} name={list.owner.name} size="sm" />
                <span className="mi-person__name">
                  {list.owner.name}
                  {you(list.owner.userId)}
                </span>
                <span className="mi-hint">{t("missions.share.owner")}</span>
              </li>
            )}
            {list?.setter && (
              <li className="mi-person">
                <ActorAvatar actor={{ type: "person", id: list.setter.userId }} name={list.setter.name} size="sm" />
                <span className="mi-person__name">
                  {list.setter.name}
                  {you(list.setter.userId)}
                </span>
                <span className="mi-hint">{t("missions.share.setter")}</span>
              </li>
            )}
            {(list?.participants ?? []).map((p) => (
              <li key={p.userId} className="mi-person">
                <ActorAvatar actor={{ type: "person", id: p.userId }} name={p.name} size="sm" />
                <span className="mi-person__name">
                  {p.name}
                  {you(p.userId)}
                </span>
                {manage ? (
                  <Menu
                    align="end"
                    label={t("missions.share.more", { name: p.name })}
                    trigger={
                      <Button
                        size="sm"
                        variant="ghost"
                        iconOnly
                        icon="more"
                        aria-label={t("missions.share.more", { name: p.name })}
                      />
                    }
                  >
                    <MenuItem
                      icon="trash"
                      onSelect={() =>
                        void run(
                          () => api.missions.removeParticipant(org.id, mission.id, p.userId),
                          t("missions.share.removed", { name: p.name }),
                        )
                      }
                    >
                      {t("missions.share.remove")}
                    </MenuItem>
                  </Menu>
                ) : (
                  <span className="mi-hint">{t("missions.share.decide")}</span>
                )}
              </li>
            ))}
          </ul>
          <div className="mi-notes ac-iconline">
            <Icon name="lock" size={14} />
            <span>{t("missions.share.seeing")}</span>
          </div>
        </DialogBody>
      </Locked>
      <DialogFooter>
        <Button variant="primary" onClick={() => onOpenChange(false)}>
          {t("missions.share.done")}
        </Button>
      </DialogFooter>
    </Dialog>
  );
}
