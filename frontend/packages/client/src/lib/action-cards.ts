import type { TFunction } from "i18next";
import {
  type Agent,
  type AgentDraft,
  type AgentProposalCard,
  type AiStatus,
  type CardDelegate,
  type Member,
  type PersonLimitCard,
  type ProposedRoutine,
  type Role,
  type Skill,
  type SuggestedAi,
  type TeamProposalCard,
} from "../api/types";
import type { Level } from "./access-levels";
import { type AppPage, isAppPage } from "./app-pages";
import type { ConnectedItem } from "./connected";
import { isHttpsUrl, serverCovers } from "./custom-tools";
import { joinNames } from "./format";
import { aiStateOf, PLAN_BRAIN } from "./no-ai";
import type { Permission } from "./permissions";
import { type UsagePauseCard, usagePauseCardOf } from "./usage-pause";

/**
 * An agent's action card (ADR 0061, `meta.actionCard`): its button opens the app's own dialog, filled in.
 * The card keeps no state; whether it's done comes from live data. Platform-neutral (web and phone).
 */

export type ConnectAiStep = "claude" | "chatgpt" | "api_key";

/** "Conectar uma IA": the Connect dialog at a step, for the agents the card names. */
export interface ConnectAiCard {
  kind: "connect_ai";
  /** Who the agent offered it to (the person behind its run). */
  forUserId: string | null;
  /** None: the dialog's first step (a plan or a key). */
  what?: ConnectAiStep;
  /** With `api_key`: the provider to pick. */
  provider?: string;
  /** None: any agent the person may change. */
  agentIds: string[];
  /** The agent's line for the person. */
  why: string;
}

const STEPS: ReadonlySet<string> = new Set<ConnectAiStep>(["claude", "chatgpt", "api_key"]);

/**
 * A stretch's pause card (ADR 0089): agents did what they may do on their own since a person last acted, and wait
 * here. Continuar (`api.chat.answerNow` on the card) lets them go on; the card then says who did, and when.
 */
export interface StretchCard {
  kind: "stretch_paused";
  state: "paused" | "continued";
  /** `runs`: the steps agents may take on their own ran out (`limit`, never shown); `spend`: `limit`% of an agent's monthly budget. */
  reason: "runs" | "spend";
  limit: number;
  /** The person behind the work (else the routine's creator): with the agents' owners and admins, who may go on. */
  forUserId: string | null;
  /** The agents that stopped. */
  agentIds: string[];
  continuedByUserId: string | null;
  continuedAt: string | null;
}

export function stretchCardOf(meta: Record<string, unknown> | null | undefined): StretchCard | null {
  const raw = meta?.actionCard as Partial<StretchCard> | undefined;
  if (raw?.kind !== "stretch_paused" || !Array.isArray(raw.agentIds) || typeof raw.limit !== "number") return null;
  return {
    kind: "stretch_paused",
    state: raw.state === "continued" ? "continued" : "paused",
    reason: raw.reason === "spend" ? "spend" : "runs",
    limit: raw.limit,
    forUserId: typeof raw.forUserId === "string" ? raw.forUserId : null,
    agentIds: raw.agentIds.filter((id): id is string => typeof id === "string"),
    continuedByUserId: typeof raw.continuedByUserId === "string" ? raw.continuedByUserId : null,
    continuedAt: typeof raw.continuedAt === "string" ? raw.continuedAt : null,
  };
}

/**
 * "Ada e Theo pararam para checar com você antes de continuar", in the reader's language. A budget pause says the
 * share it used, and `cost` that share in money for people who may see it ("US$ 10,00"). No step count: it means
 * nothing to the person (an old card's `limit` on a run pause is never shown).
 */
export function stretchCardText(t: TFunction, card: StretchCard, names: string[], cost?: string | null) {
  // Plurals by `count` and the `_cost` context are past what the typed keys can check here.
  const say = t as unknown as (key: string, options: Record<string, unknown>) => string;
  const agents = joinNames(names, t);
  const count = names.length;
  if (card.reason === "runs") return say("chat.body.stretch_paused_runs", { agents, count });
  return say("chat.body.stretch_paused_spend", {
    agents,
    count,
    percent: card.limit,
    ...(cost ? { context: "cost", amount: cost } : {}),
  });
}

/** Continuar is for whoever asked, the agents' owners or an admin: the same people as Continuar under a stopped reply. */
export const mayContinueStretch = (
  card: StretchCard,
  meId: string | null,
  ownerOf: (agentId: string) => string | null | undefined,
  admin: boolean,
) => admin || (meId !== null && (card.forUserId === meId || card.agentIds.some((id) => ownerOf(id) === meId)));

/**
 * "Conectar Linear" / "Adicionar MCP" (`offer_connect_app`): the connect dialog at a catalog entry, or at connecting by
 * address with `url` filled in (neither: the address is typed there).
 */
export interface ConnectAppCard {
  kind: "connect_app";
  forUserId: string | null;
  connector?: string;
  url?: string;
  why: string;
}

/** "Convidar pessoas" (`offer_invites`): the invite dialog with these addresses filled in, as members. */
export interface InviteCard {
  kind: "invite_people";
  forUserId: string | null;
  emails: string[];
  why: string;
}

/**
 * "Instalar skill" (`offer_install_skill`): the install dialog with the skill's GitHub link filled in, where a person
 * who manages skills picks it and installs it.
 */
export interface InstallSkillCard {
  kind: "install_skill";
  forUserId: string | null;
  url: string;
  why: string;
}

/**
 * "Atualizar skills" (`update_skill_from_source`): the skills to update from their links, or whose update waits on
 * its files that run; each opens in Skills, where who manages skills updates it or applies what waits.
 */
export interface UpdateSkillsCard {
  kind: "update_skills";
  forUserId: string | null;
  skillIds: string[];
  why: string;
}

/**
 * The right hand's card of a teammate's settings (ADR 0137): one card, a row per agent and decider
 * (`proposals.list({ ids })` reads them).
 */
export interface SettingsProposalCard {
  kind: "settings_proposal";
  forUserId: string | null;
  proposalIds: string[];
  /** The right hand looked at it for the person it is for (ADR 0139 §2). */
  delegate?: CardDelegate | null;
}

/** "Decidir aprovações" (`offer_approvals`, ADR 0137 §4): approvals waiting for this person, decided on the card. */
export interface ApprovalsCard {
  kind: "approvals";
  forUserId: string | null;
  approvalIds: string[];
  why: string;
  /** The right hand posted it by itself: the summary of what waits on this person. */
  digest?: boolean;
}

/** One person's change on a people card (`propose_member_changes`). */
export type MemberChangeRow = { userId: string; name: string } & (
  | { role: Role }
  | { addRoleIds: string[]; removeRoleIds: string[] }
  | { remove: true }
);

/** "Mudar pessoas": a row per change, applied with the members screen's own calls and confirmation. */
export interface MemberChangesCard {
  kind: "member_changes";
  forUserId: string | null;
  rows: MemberChangeRow[];
  why: string;
}

/** "Abrir …" (`offer_open_page`): one of the app's screens, at an agent or a channel for those two. */
export interface OpenPageCard {
  kind: "open_page";
  forUserId: string | null;
  page: AppPage;
  agentId?: string;
  channelId?: string;
  why: string;
}

export type ActionCard =
  | ApprovalsCard
  | MemberChangesCard
  | OpenPageCard
  | ConnectAiCard
  | ConnectAppCard
  | InviteCard
  | InstallSkillCard
  | UpdateSkillsCard
  | SettingsProposalCard
  | AgentProposalCard
  | TeamProposalCard
  | StretchCard
  | UsagePauseCard
  | PersonLimitCard;

/** The card an agent posts when the person behind its run is at their monthly limit (ADR 0141). */
export const personLimitCardOf = (meta: Record<string, unknown> | null | undefined): PersonLimitCard | null => {
  const c = meta?.actionCard as Partial<PersonLimitCard> | undefined;
  return c?.kind === "person_limit" && typeof c.agentId === "string" && typeof c.state === "string"
    ? (c as PersonLimitCard)
    : null;
};

/** An agent's proposal of a new agent (ADR 0081), or null. Unlike the Connect card, it keeps its state. */
export function agentProposalOf(meta: Record<string, unknown> | null | undefined): AgentProposalCard | null {
  const raw = meta?.actionCard as Partial<AgentProposalCard> | undefined;
  return raw?.kind === "agent_proposal" && raw.params?.draft && typeof raw.expiresAt === "string"
    ? (raw as AgentProposalCard)
    : null;
}

/** The right hand's team card (ADR 0137 §10), or null. */
export function teamProposalOf(meta: Record<string, unknown> | null | undefined): TeamProposalCard | null {
  const raw = meta?.actionCard as Partial<TeamProposalCard> | undefined;
  return raw?.kind === "team_proposal" && Array.isArray(raw.params?.agents) && typeof raw.expiresAt === "string"
    ? (raw as TeamProposalCard)
    : null;
}

/**
 * Where a proposal stands: waiting for a person (also while someone creates it), expired, created, denied, or
 * superseded by a newer card for the same agent.
 */
export function proposalStatus(
  card: AgentProposalCard,
  now = Date.now(),
): "open" | "expired" | "created" | "denied" | "superseded" {
  if (card.state === "created" || card.state === "denied" || card.state === "superseded") return card.state;
  return Date.parse(card.expiresAt) <= now ? "expired" : "open";
}

/**
 * How a proposal of a new agent ended and who did it, for its card: "Criado por você", "Recusado por Ana", "Expirou"
 * (nobody decided one that ran out), or that a newer card took its place. `decider`: the name of who decided, when
 * the viewer can read it; without one it says only how it ended.
 */
export function agentProposalEnd(
  t: TFunction,
  card: AgentProposalCard,
  status: Exclude<ReturnType<typeof proposalStatus>, "open">,
  meId: string | null,
  decider: string | undefined,
): string {
  if (status === "expired") return t("approval.expired");
  if (status === "superseded") return t("rightHand.card.superseded");
  const mine = card.decidedByUserId !== null && card.decidedByUserId === meId;
  if (status === "created")
    return mine
      ? t("actionCard.agentProposal.createdByYou")
      : decider
        ? t("actionCard.agentProposal.createdBy", { name: decider })
        : t("actionCard.agentProposal.created");
  return mine
    ? t("rightHand.card.declinedByYou")
    : decider
      ? t("rightHand.card.declinedBy", { name: decider })
      : t("proposals.refused");
}

/** "Pensa com Claude Max", "Pensa pela API", "Sem IA ainda…": the AI a proposal suggests. */
export const suggestedAiText = (t: TFunction, ai: SuggestedAi) =>
  ai.kind === "account"
    ? t("actionCard.agentProposal.aiAccount", { account: ai.label })
    : t(ai.kind === "model" ? "actionCard.agentProposal.aiModel" : "actionCard.agentProposal.aiNone");

/** A created proposal's routine nobody made yet (its agent wasn't where it reports): it can still be made. */
export const routineLeft = (card: AgentProposalCard) =>
  card.state === "created" && !!card.agentId && !!card.params.draft.routine && !card.routineId;

/**
 * The draft's mailbox levels the reviewer gives (their own mailboxes: only a mailbox's owner gives an agent access to
 * it), as "Criar agente" keeps them.
 */
export const draftMailLevels = (draft: AgentDraft, meId: string): Record<string, Level> =>
  Object.fromEntries((draft.mail ?? []).filter((m) => m.ownerUserId === meId).map((m) => [m.accountId, m.level]));

/** Who gives a line of a proposal: an admin (a channel, an app), or only one person (their mailbox). */
export type LineGiver = { who: "admin" } | { who: "person"; userId: string };

/**
 * A line of what a proposed agent gets, as its card lists it: a channel, an app or a mailbox at a level, its routine.
 * `given`: created in one click, whether it got it (null while open, or when it was created from the review). `needs`:
 * who gives it when the viewer can't (open), or when nobody did yet (created in one click).
 */
export interface ProposalLine {
  key: string;
  kind: "channel" | "app" | "mail" | "routine";
  /** The channel's, connection's or mailbox's id (the routine: its name). */
  id: string;
  level?: "read" | "write";
  given: boolean | null;
  needs: LineGiver | null;
}

/** The lines of a proposal's card for this viewer (who may manage agents: `admin`). */
export function proposalLines(card: AgentProposalCard, viewer: { userId: string; admin: boolean }): ProposalLine[] {
  const { draft } = card.params;
  const status = proposalStatus(card);
  const applied = status === "created" ? card.applied : undefined;
  const admin: LineGiver = { who: "admin" };
  const line = (
    kind: ProposalLine["kind"],
    id: string,
    given: string[] | undefined,
    giver: LineGiver,
    viewerGives: boolean,
    level?: "read" | "write",
  ): ProposalLine => {
    const got = applied && given ? given.includes(id) : null;
    const needs = status === "open" ? (viewerGives ? null : giver) : got === false ? giver : null;
    return { key: `${kind}:${id}`, kind, id, ...(level ? { level } : {}), given: got, needs };
  };
  return [
    ...draft.channelIds.map((id) => line("channel", id, applied?.channelIds, admin, viewer.admin)),
    ...draft.access.map((a) => line("app", a.connectionId, applied?.connectionIds, admin, viewer.admin, a.level)),
    ...(draft.mail ?? []).map((m) =>
      line(
        "mail",
        m.accountId,
        applied?.mailAccountIds,
        { who: "person", userId: m.ownerUserId },
        // Only its owner gives it, admin or not; an admin who isn't sees who must.
        m.ownerUserId === viewer.userId,
        m.level,
      ),
    ),
    ...(draft.routine ? [routineLine(card, draft.routine, status, viewer.admin)] : []),
  ];
}

/** Its routine waits for whoever puts the agent in the channel it reports in (an admin), when nobody did yet. */
function routineLine(
  card: AgentProposalCard,
  routine: ProposedRoutine,
  status: ReturnType<typeof proposalStatus>,
  admin: boolean,
): ProposalLine {
  const applied = status === "created" ? card.applied : undefined;
  const given = status === "created" && (applied || card.routineId) ? Boolean(card.routineId) : null;
  const where = routine.reportsIn;
  const waits = !!where && !(applied ? applied.channelIds.includes(where) : admin);
  const needs = (status === "open" || given === false) && waits ? ({ who: "admin" } as const) : null;
  return { key: "routine", kind: "routine", id: routine.name, given, needs };
}

export function actionCardOf(meta: Record<string, unknown> | null | undefined): ActionCard | null {
  const proposal =
    agentProposalOf(meta) ??
    teamProposalOf(meta) ??
    stretchCardOf(meta) ??
    usagePauseCardOf(meta) ??
    personLimitCardOf(meta);
  if (proposal) return proposal;
  const raw = meta?.actionCard;
  if (!raw || typeof raw !== "object") return null;
  if ((raw as { kind?: unknown }).kind === "settings_proposal") {
    const r = raw as { forUserId?: unknown; proposalIds?: unknown; delegate?: CardDelegate | null };
    const proposalIds = Array.isArray(r.proposalIds)
      ? r.proposalIds.filter((id): id is string => typeof id === "string")
      : [];
    return proposalIds.length > 0
      ? {
          kind: "settings_proposal",
          forUserId: typeof r.forUserId === "string" ? r.forUserId : null,
          proposalIds,
          delegate: r.delegate ?? null,
        }
      : null;
  }
  const card = raw as { kind?: unknown; forUserId?: unknown; params?: unknown };
  if (!card.params || typeof card.params !== "object") return null;
  const p = card.params as Record<string, unknown>;
  const forUserId = typeof card.forUserId === "string" ? card.forUserId : null;
  const why = typeof p.why === "string" ? p.why : "";
  if (card.kind === "connect_app") {
    return {
      kind: "connect_app",
      forUserId,
      ...(typeof p.connector === "string" ? { connector: p.connector } : {}),
      ...(typeof p.url === "string" && isHttpsUrl(p.url) ? { url: p.url } : {}),
      why,
    };
  }
  if (card.kind === "install_skill") {
    return typeof p.url === "string" && isHttpsUrl(p.url)
      ? { kind: "install_skill", forUserId, url: p.url, why }
      : null;
  }
  if (card.kind === "update_skills") {
    const skillIds = Array.isArray(p.skillIds) ? p.skillIds.filter((id): id is string => typeof id === "string") : [];
    return skillIds.length > 0 ? { kind: "update_skills", forUserId, skillIds, why } : null;
  }
  if (card.kind === "approvals") {
    const approvalIds = strings(p.approvalIds);
    return approvalIds.length > 0
      ? { kind: "approvals", forUserId, approvalIds, why, ...(p.digest === true ? { digest: true } : {}) }
      : null;
  }
  if (card.kind === "member_changes") {
    const rows = (Array.isArray(p.rows) ? p.rows : []).flatMap((r): MemberChangeRow[] => {
      const row = (r ?? {}) as Record<string, unknown>;
      if (typeof row.userId !== "string") return [];
      const who = { userId: row.userId, name: typeof row.name === "string" ? row.name : "" };
      if (row.remove === true) return [{ ...who, remove: true }];
      if (row.role === "owner" || row.role === "member") return [{ ...who, role: row.role }];
      const addRoleIds = strings(row.addRoleIds);
      const removeRoleIds = strings(row.removeRoleIds);
      return addRoleIds.length || removeRoleIds.length ? [{ ...who, addRoleIds, removeRoleIds }] : [];
    });
    return rows.length > 0 ? { kind: "member_changes", forUserId, rows, why } : null;
  }
  if (card.kind === "open_page") {
    if (!isAppPage(p.page)) return null;
    return {
      kind: "open_page",
      forUserId,
      page: p.page,
      ...(typeof p.agentId === "string" ? { agentId: p.agentId } : {}),
      ...(typeof p.channelId === "string" ? { channelId: p.channelId } : {}),
      why,
    };
  }
  if (card.kind === "invite_people") {
    const emails = Array.isArray(p.emails) ? p.emails.filter((e): e is string => typeof e === "string") : [];
    return emails.length > 0 ? { kind: "invite_people", forUserId, emails, why } : null;
  }
  if (card.kind !== "connect_ai") return null;
  return {
    kind: "connect_ai",
    forUserId: typeof card.forUserId === "string" ? card.forUserId : null,
    ...(typeof p.what === "string" && STEPS.has(p.what) ? { what: p.what as ConnectAiStep } : {}),
    ...(typeof p.provider === "string" ? { provider: p.provider } : {}),
    agentIds: Array.isArray(p.agentIds) ? p.agentIds.filter((id): id is string => typeof id === "string") : [],
    why: typeof p.why === "string" ? p.why : "",
  };
}

/**
 * Done once every agent the card names can think, and for a plan's card thinks with that plan. A card that
 * names no agent (an organization's key) stays a button: nothing live says which key it was for.
 */
export function connectAiDone(
  card: ConnectAiCard,
  status: AiStatus | undefined,
  agentById: ReadonlyMap<string, Pick<Agent, "brain">>,
) {
  if (!status || card.agentIds.length === 0) return false;
  const brain = card.what === "claude" || card.what === "chatgpt" ? PLAN_BRAIN[card.what] : null;
  return card.agentIds.every(
    (id) => aiStateOf(status, id) === "ready" && (!brain || agentById.get(id)?.brain?.kind === brain),
  );
}

/**
 * Done once the workspace has it working: a connection of its catalog entry, or a server at its address, whose sign-in
 * still works (one to reconnect opens the card again).
 */
export const connectAppDone = (
  card: ConnectAppCard,
  items: readonly (Pick<ConnectedItem, "def" | "server"> & Partial<Pick<ConnectedItem, "needsReconnect">>)[],
) => {
  const working = items.filter((i) => !i.needsReconnect);
  return card.connector
    ? working.some((i) => i.def?.id === card.connector)
    : Boolean(card.url) && working.some((i) => serverCovers(i.server?.serverUrl, card.url));
};

const strings = (v: unknown) => (Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : []);

/**
 * Whether a people card's row is settled now, by the members list: the person's ownership or roles hold, or they are
 * gone (removed, or left: nothing is left to apply to them).
 */
export function memberRowDone(row: MemberChangeRow, members: readonly Pick<Member, "userId" | "role" | "roleIds">[]) {
  const m = members.find((x) => x.userId === row.userId);
  if (!m) return true;
  if ("remove" in row) return false;
  if ("role" in row) return m.role === row.role;
  const has = new Set(m.roleIds ?? []);
  return row.addRoleIds.every((id) => has.has(id)) && row.removeRoleIds.every((id) => !has.has(id));
}

/**
 * What a people card's row does, in the reader's words: "Gets Owner", "Loses Sales", "Gets Sales · Loses Support",
 * "Remove from workspace". A role that is gone is left out.
 */
export function memberRowText(t: TFunction, row: MemberChangeRow, roleName: (id: string) => string | undefined) {
  if ("remove" in row) return t("members.remove.item");
  if ("role" in row)
    return t(row.role === "owner" ? "rightHand.people.gets" : "rightHand.people.loses", { roles: t("roles.owner") });
  const names = (ids: string[]) => ids.flatMap((id) => roleName(id) || []).join(", ");
  return [
    row.addRoleIds.length ? t("rightHand.people.gets", { roles: names(row.addRoleIds) }) : "",
    row.removeRoleIds.length ? t("rightHand.people.loses", { roles: names(row.removeRoleIds) }) : "",
  ]
    .filter(Boolean)
    .join(" · ");
}

/**
 * The key a row's change asks of whoever applies it, as the members screen does: owners make and unmake owners and
 * remove one, who manages members does the rest. The server checks again at the click.
 */
export const memberRowNeeds = (
  row: MemberChangeRow,
  members: readonly Pick<Member, "userId" | "role">[],
): Permission =>
  "role" in row || ("remove" in row && members.find((m) => m.userId === row.userId)?.role === "owner")
    ? "manage_owners"
    : "manage_members";

/** Why a viewer who may apply no open row can't: a row only owners apply, else one for who manages members. */
export const memberRowsBlocked = (open: readonly MemberChangeRow[], may: (row: MemberChangeRow) => boolean) =>
  open.some((r) => "role" in r && !may(r)) ? "rightHand.people.onlyOwners" : "rightHand.people.onlyAdmins";

/** The roles a row leaves the person with: theirs now, with its roles given and taken. */
export const rolesAfter = (row: { addRoleIds: string[]; removeRoleIds: string[] }, now: readonly string[] = []) => [
  ...new Set([...now.filter((id) => !row.removeRoleIds.includes(id)), ...row.addRoleIds]),
];

/** Done once every address is invited (an invitation open or accepted), by the invitations the viewer may list. */
export const inviteDone = (card: InviteCard, invited: readonly string[]) => {
  const have = new Set(invited.map((e) => e.toLowerCase()));
  return card.emails.every((e) => have.has(e.toLowerCase()));
};

/** Done once the library has a skill installed from the card's link. */
export const installSkillDone = (card: InstallSkillCard, skills: readonly Pick<Skill, "sourceUrl">[]) =>
  skills.some((s) => s.sourceUrl === card.url);

/** The install an agent's card opened: its own link and the agent that posted it (kept by the app that opened it). */
export interface CardInstall {
  url: string;
  agentId: string;
}

/** A kept `CardInstall` read back (JSON), or null when it isn't one. */
export function cardInstallOf(raw: string | null | undefined): CardInstall | null {
  try {
    const v = JSON.parse(raw ?? "null") as Partial<CardInstall> | null;
    return typeof v?.url === "string" && typeof v.agentId === "string" ? { url: v.url, agentId: v.agentId } : null;
  } catch {
    return null;
  }
}

/**
 * The agent that what installs may go on for: only the one whose card opened the install, named by the screen it
 * opened (`agent`), and only for that card's own link. A link typed over it or a repository picked instead goes on for
 * nobody, and so does a link to the screen that merely names an agent.
 */
export const cardInstallAgent = (from: CardInstall | null | undefined, url?: string, agent?: string) =>
  from && agent && from.agentId === agent && from.url === url?.trim() ? agent : undefined;

/**
 * Where a skill of an update card stands: `waiting` (its update changes files that run), `done` (its link was read
 * after the card was posted and nothing waits) or `open` (to update from its link). A skill that's gone counts as done.
 */
export function skillUpdateState(skill: Pick<Skill, "checkedAt" | "pendingUpdate"> | undefined, postedAt: string) {
  if (!skill) return "done" as const;
  if (skill.pendingUpdate && !skill.pendingUpdate.dismissed) return "waiting" as const;
  return skill.checkedAt && skill.checkedAt >= postedAt ? ("done" as const) : ("open" as const);
}
