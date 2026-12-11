/**
 * Test fake — missions (apps/server/src/routes/app/missions.ts). In-memory
 * missions per organization, empty unless a test creates one (`create`, or
 * `seedMission` from the returned helpers). Reads are not logged (cards read
 * them on every render); changes are.
 */
import type {
  ApiClient,
  BrainKind,
  BrainOption,
  CommandApproval,
  Mission,
  MissionBrain,
  MissionDecision,
  MissionDelivery,
  MissionParticipants,
  MissionPlanVersion,
} from "@vortoone/client";
import { ApiError } from "@vortoone/client";
import { clone, type MockContext, mockId, perOrg } from "./context";

interface Store {
  missions: Mission[];
  decisions: MissionDecision[];
  plans: Map<string, MissionPlanVersion[]>;
  people: Map<string, MissionParticipants["participants"]>;
  deliveries: MissionDelivery[];
  /** The agent's default autonomy (read by "Nova missão"). */
  agentDefaults: Map<string, CommandApproval>;
  /** "Quem faz o trabalho": the brain override and its model, per mission. */
  brains: Map<string, { brain: BrainKind | null; model: string | null }>;
}

export function createFakeMissions(
  ctx: MockContext,
  log: (method: string, ...args: unknown[]) => void,
): ApiClient["missions"] {
  const store = perOrg(
    async (): Promise<Store> => ({
      missions: [],
      decisions: [],
      plans: new Map(),
      people: new Map(),
      deliveries: [],
      agentDefaults: new Map(),
      brains: new Map(),
    }),
  );
  const find = async (orgId: string, missionId: string) => {
    const m = (await store(orgId)).missions.find((x) => x.id === missionId);
    if (!m) throw new ApiError(404, "mission.not_found", "Mission not found");
    return m;
  };
  const touch = (m: Mission, patch: Partial<Mission>) => Object.assign(m, patch);
  const participants = async (orgId: string, m: Mission): Promise<MissionParticipants> => {
    const me = await ctx.lookup.me();
    return {
      owner: m.ownerId ? { userId: m.ownerId, name: me?.user.id === m.ownerId ? me.user.name : "Owner" } : null,
      participants: clone((await store(orgId)).people.get(m.id) ?? []),
    };
  };
  return {
    list: async (orgId, query = {}) => {
      const open = (m: Mission) => ["proposed", "active", "paused", "awaiting_close"].includes(m.status);
      const waiting = (m: Mission) =>
        m.canAct &&
        m.plan.waiting +
          m.pending.decisions +
          m.pending.provisional +
          m.pending.deliveries >
          0;
      const q = query.q?.trim().toLowerCase();
      const scope = (await store(orgId)).missions.filter(
        (m) =>
          (!query.channelId || m.channelId === query.channelId) &&
          (!query.agentId || m.agentId === query.agentId) &&
          (!q || `${m.title} ${m.goal}`.toLowerCase().includes(q)),
      );
      const status = query.status;
      const missions = scope.filter((m) =>
        !status
          ? true
          : status === "open"
            ? open(m)
            : status === "closed"
              ? !open(m)
              : status === "waiting_you"
                ? open(m) && waiting(m)
                : m.status === status,
      );
      return clone({
        missions: missions.slice(0, query.limit ?? 50),
        counts: {
          active: scope.filter(open).length,
          waitingYou: scope.filter((m) => open(m) && waiting(m)).length,
          closed: scope.filter((m) => !open(m)).length,
        },
      });
    },
    eligibleAgents: async (orgId) => {
      const defaults = (await store(orgId)).agentDefaults;
      return (await ctx.lookup.agents(orgId)).map((a) => ({
        agentId: a.id,
        handle: a.handle,
        name: a.name,
        eligible: true,
        reason: null,
        canManage: true,
        machine: { id: "machine_1", name: "MacBook", online: true },
        ready: true,
        executors: ["claude", "codex", "agent"] as ("claude" | "codex" | "agent")[],
        defaultExecutor: "claude" as const,
        codexTooOld: false,
        commandApproval: defaults.get(a.id) ?? ("low_risk_auto" as const),
      }));
    },
    create: async (orgId, input) => {
      log("missions.create", orgId, input);
      const me = await ctx.lookup.me();
      const now = ctx.now().toISOString();
      const mission: Mission = {
        id: mockId("mission"),
        threadId: input.threadId ?? mockId("root"),
        channelId: input.channelId ?? (await ctx.lookup.channels(orgId))[0]?.id ?? "",
        agentId: input.agentId,
        ownerId: me?.user.id ?? null,
        title: input.title ?? input.goal.slice(0, 60),
        goal: input.goal,
        openQuestion: null,
        status: "proposed",
        resumeTasks: true,
        plan: { version: 0, done: 0, total: 0, waiting: 0, doing: 0, items: [] },
        pending: { decisions: 0, provisional: 0, deliveries: 0 },
        runningTasks: 1,
        role: "owner",
        canAct: true,
        canManage: true,
        createdAt: now,
        startedAt: null,
        pausedAt: null,
        closedAt: null,
        closeReason: null,
        wikiPageId: null,
      };
      (await store(orgId)).missions.unshift(mission);
      return clone(mission);
    },
    get: async (orgId, missionId) => clone(await find(orgId, missionId)),
    ofThread: async (orgId, threadId) => {
      const m = (await store(orgId)).missions.find((x) => x.threadId === threadId);
      if (!m) throw new ApiError(404, "mission.not_found", "This thread has no mission");
      return clone(m);
    },
    control: async (orgId, missionId, action) => {
      log("missions.control", orgId, missionId, action);
      const m = await find(orgId, missionId);
      const now = ctx.now().toISOString();
      if (action === "start") {
        if (m.role !== "owner") throw new ApiError(403, "mission.not_owner", "Only the mission's owner can start it");
        touch(m, { status: "active", startedAt: now });
      }
      if (action === "pause") touch(m, { status: "paused", pausedAt: now });
      if (action === "resume") touch(m, { status: "active", pausedAt: null });
      if (action === "stop") {
        const canceledTasks = m.runningTasks;
        touch(m, { status: "paused", pausedAt: now, runningTasks: 0 });
        return { ...clone(m), canceledTasks };
      }
      return clone(m);
    },
    close: async (orgId, missionId, input) => {
      log("missions.close", orgId, missionId, input);
      const m = await find(orgId, missionId);
      touch(m, { status: input.outcome, closedAt: ctx.now().toISOString(), runningTasks: 0 });
      return clone(m);
    },
    message: async (orgId, missionId, text) => {
      log("missions.message", orgId, missionId, text);
      await find(orgId, missionId);
      return { delivered: true };
    },
    participants: async (orgId, missionId) => participants(orgId, await find(orgId, missionId)),
    setParticipant: async (orgId, missionId, userId, role) => {
      log("missions.setParticipant", orgId, missionId, userId, role);
      const m = await find(orgId, missionId);
      const s = await store(orgId);
      const list = s.people.get(m.id) ?? [];
      const member = (await ctx.lookup.members(orgId)).find((x) => x.userId === userId);
      const at = list.findIndex((p) => p.userId === userId);
      const row = { userId, name: member?.name ?? userId, role, addedBy: null, createdAt: ctx.now().toISOString() };
      if (at >= 0) list[at] = row;
      else list.push(row);
      s.people.set(m.id, list);
      return participants(orgId, m);
    },
    removeParticipant: async (orgId, missionId, userId) => {
      log("missions.removeParticipant", orgId, missionId, userId);
      const s = await store(orgId);
      s.people.set(
        missionId,
        (s.people.get(missionId) ?? []).filter((p) => p.userId !== userId),
      );
    },
    brain: async (orgId, missionId) => brainView(await find(orgId, missionId), await store(orgId)),
    setResumeTasks: async (orgId, missionId, resumeTasks) => {
      log("missions.setResumeTasks", orgId, missionId, resumeTasks);
      const m = await find(orgId, missionId);
      if (!m.canAct) throw new ApiError(403, "mission.not_allowed", "Only the owner or a decider");
      touch(m, { resumeTasks });
      return clone(m);
    },
    decisions: async (orgId, missionId) =>
      clone((await store(orgId)).decisions.filter((d) => d.missionId === missionId)),
    deliveries: async (orgId, missionId) =>
      clone((await store(orgId)).deliveries.filter((d) => d.missionId === missionId).reverse()),
    checkDelivery: async (orgId, missionId, deliveryId, itemId, checked) => {
      log("missions.checkDelivery", orgId, missionId, deliveryId, itemId, checked);
      const d = (await store(orgId)).deliveries.find((x) => x.id === deliveryId && x.missionId === missionId);
      const item = d?.checklist.find((c) => c.id === itemId);
      if (!d || !item) throw new ApiError(404, "mission.delivery_item_not_found", "Not found");
      const me = (await ctx.lookup.me())?.user.id ?? "";
      item.checkedBy = checked ? [...new Set([...item.checkedBy, me])] : item.checkedBy.filter((u) => u !== me);
      return clone(d);
    },
    acceptDelivery: async (orgId, missionId, deliveryId, input) => {
      log("missions.acceptDelivery", orgId, missionId, deliveryId, input);
      const m = await find(orgId, missionId);
      const d = (await store(orgId)).deliveries.find((x) => x.id === deliveryId);
      if (!d) throw new ApiError(404, "mission.delivery_not_found", "Not found");
      if (d.status !== "pending") throw new ApiError(409, "mission.delivery_decided", "Already answered");
      const me = await ctx.lookup.me();
      Object.assign(d, {
        status: "accepted",
        saveToWiki: Boolean(input.saveToWiki),
        decidedBy: me?.user.id ?? null,
        decidedAt: ctx.now().toISOString(),
      });
      touch(m, { status: "done", pending: { ...m.pending, deliveries: 0 } });
      return clone(m);
    },
    requestDeliveryChanges: async (orgId, missionId, deliveryId, note) => {
      log("missions.requestDeliveryChanges", orgId, missionId, deliveryId, note);
      const m = await find(orgId, missionId);
      const d = (await store(orgId)).deliveries.find((x) => x.id === deliveryId);
      if (!d) throw new ApiError(404, "mission.delivery_not_found", "Not found");
      if (!note.trim()) throw new ApiError(400, "mission.delivery_note_required", "A note is required");
      const me = await ctx.lookup.me();
      Object.assign(d, {
        status: "changes_requested",
        note,
        decidedBy: me?.user.id ?? null,
        decidedAt: ctx.now().toISOString(),
      });
      touch(m, { status: "active", pending: { ...m.pending, deliveries: 0 } });
      return clone(m);
    },
    choose: async (orgId, missionId, decisionId, option) => {
      log("missions.choose", orgId, missionId, decisionId, option);
      const d = (await store(orgId)).decisions.find((x) => x.id === decisionId);
      if (!d) throw new ApiError(404, "mission.decision_not_found", "Decision not found");
      const me = await ctx.lookup.me();
      Object.assign(d, {
        status: "taken",
        chosen: option,
        chosenBy: me?.user.id ?? null,
        chosenAt: ctx.now().toISOString(),
      });
      return clone(d);
    },
    approveProvisional: async (orgId, missionId) => {
      log("missions.approveProvisional", orgId, missionId);
      const list = (await store(orgId)).decisions.filter(
        (d) => d.missionId === missionId && d.status === "provisional",
      );
      for (const d of list) d.status = "taken";
      return clone(list);
    },
    summary: async (orgId, missionId) => {
      const m = await find(orgId, missionId);
      return {
        missionId,
        text: "",
        plan: { done: m.plan.done, total: m.plan.total, doing: 0, waiting: m.plan.waiting },
        running: m.runningTasks,
        pendingDecisions: m.pending.decisions,
        provisionalDecisions: m.pending.provisional,
      };
    },
    plan: async (orgId, missionId) => {
      const history = clone((await store(orgId)).plans.get(missionId) ?? []);
      return { missionId, current: history[0] ?? null, history };
    },
  };
}

const FAKE_BRAIN_OPTIONS: BrainOption[] = [
  { kind: "model", available: true, models: [], defaultModel: null },
  {
    kind: "claude_code",
    available: true,

    models: [
      { value: "opus", label: "Opus" },
      { value: "sonnet", label: "Sonnet", recommended: true },
      { value: "haiku", label: "Haiku" },
    ],
    defaultModel: "sonnet",
  },
  {
    kind: "codex",
    available: true,

    models: [
      { value: "gpt-6-sol", label: "GPT-6 Sol", recommended: true },
      { value: "gpt-6-luna", label: "GPT-6 Luna" },
    ],
    defaultModel: "gpt-6-sol",
  },
];

function brainView(m: Mission, s: Store): MissionBrain {
  const cur = s.brains.get(m.id) ?? { brain: null, model: null };
  const effectiveBrain: BrainKind = cur.brain ?? "model";
  const option = FAKE_BRAIN_OPTIONS.find((o) => o.kind === effectiveBrain);
  return clone({
    missionId: m.id,
    brain: cur.brain,
    model: cur.model,
    effectiveBrain,
    effectiveModel: effectiveBrain === "model" ? null : (cur.model ?? option?.defaultModel ?? null),
    options: FAKE_BRAIN_OPTIONS,
    canSetBrain: m.canAct && m.status === "proposed",
    canSetModel: m.canAct,
  });
}
