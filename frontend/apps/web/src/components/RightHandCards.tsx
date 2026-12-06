import type {
  AppNotification,
  CardDelegate,
  Message,
  Proposal,
} from "@vortoone/client";
import {
  CardVia,
  useAgentProposal,
  useAskProposal,
  useAuthConfig,
  useCardProposals,
  useChangeRole,
  useChannels,
  useDecideProposal,
  useDecideProposals,
  useMembers,
  useModelLabel,
  useRoles,
  useSendDm,
  useSetMemberRoles,
} from "@vortoone/client";
import {
  type MemberChangeRow,
  type MemberChangesCard,
  memberRowDone,
  memberRowNeeds,
  memberRowsBlocked,
  memberRowText,
  type OpenPageCard,
  rolesAfter,
  type SettingsProposalCard,
} from "@vortoone/client/lib/action-cards";
import { APP_PAGES, appPagePath } from "@vortoone/client/lib/app-pages";
import { errorText } from "@vortoone/client/lib/errors";
import { formatTime } from "@vortoone/client/lib/format";
import { agentGrammar } from "@vortoone/client/lib/grammar";
import { can } from "@vortoone/client/lib/permissions";
import { settingsSectionNameKey } from "@vortoone/client/lib/personal-view";
import {
  cardDecidedBy,
  cardOutcome,
  chosenRows,
  decidersOf,
  isOpen,
  onlyKey,
  proposalWhy,
  removalOf,
  rowStatus,
  sentToText,
  settingLineText,
} from "@vortoone/client/lib/proposals";
import { Button, EventPillAction, Icon, Switch } from "@vortoone/ui";
import { useNavigate } from "@tanstack/react-router";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { AgentProposalCardView } from "@/components/ActionCard";
import { AgentAvatar, PersonAvatar } from "@/components/AgentAvatar";
import { DeleteAgentsDialog } from "@/components/DeleteAgentDialog";
import { useOrg } from "@/components/org-context";
import { RemoveMemberDialog } from "@/components/RemoveMember";
import { type RequestAnswer, RequestCard, RequestOpen } from "@/components/RequestCard";
import { DelegateNote, DelegateUndo, useDelegateLine } from "@/components/RightHandDelegate";
import { useDirectory } from "@/hooks/useDirectory";
import { inlineWords } from "@/lib/markdown";
import { useToast } from "@/lib/toast";
import { SETTINGS_SECTIONS } from "@/pages/settings-sections";
import "./proposals.css";

/**
 * The right hand's card of a teammate's settings (ADR 0137): a request per row (one agent, one decider), each applied
 * as whoever clicks.
 */
export function SettingsProposalCardView({ card }: { card: SettingsProposalCard }) {
  const { org } = useOrg();
  const rows = useCardProposals(org.id, card.proposalIds);
  const removal = removalOf(rows);
  if (removal) return <RemovalCard rows={rows} removal={removal} />;
  return (
    <>
      {rows.map((p, i) => (
        <SettingsRow key={p.id} p={p} delegate={card.delegate} first={i === 0} />
      ))}
    </>
  );
}

/**
 * "Arquivar 5 agentes?" (`propose_remove_agents`): the agents listed, each with its switch, and "Arquivar todos" or
 * "Arquivar 3" for whoever may archive (or delete) them, applied as them row by row; the person who asked and can't,
 * Pedir a um admin. Decided, how it ended.
 */
function RemovalCard({ rows, removal }: { rows: Proposal[]; removal: "archive" | "delete" }) {
  const { t, i18n } = useTranslation();
  const { org, me } = useOrg();
  const dir = useDirectory(org.id);
  const members = useMembers(org.id).data ?? [];
  const roles = useRoles(org.id).data?.roles ?? [];
  const decide = useDecideProposals(org.id);
  const ask = useAskProposal(org.id);
  const toast = useToast();
  const [off, setOff] = useState<ReadonlySet<string>>(new Set());
  const [confirming, setConfirming] = useState(false);
  const [first] = rows;
  if (!first) return null;
  const del = removal === "delete";
  const failed = (e: unknown) => toast.show(errorText(t, e), "error");
  const nameOf = (p: Proposal) => dir.anyAgent(p.agentId)?.name ?? t("channel.unknownAgent");
  const label = t(del ? "rightHand.remove.deleteTitle" : "rightHand.remove.archiveTitle", { count: rows.length });
  const open = rows.filter(isOpen);
  const { chosen, all } = chosenRows(rows, off);
  const decides = open.some((p) => p.canDecide);
  const mine = first.requestedBy?.userId === me.user.id;
  const toggle = (id: string, on: boolean) =>
    setOff((prev) => {
      const next = new Set(prev);
      if (on) next.delete(id);
      else next.add(id);
      return next;
    });
  const run = (decision: "accept" | "refuse") =>
    decide.mutate(
      { ids: chosen.map((p) => p.id), decision },
      {
        onSuccess: ({ failed: f }) => f[0] && failed(f[0].error),
        onSettled: () => setConfirming(false),
      },
    );

  // Decided: the same card, its rows saying how each ended, and who decided, when and Desfazer where the buttons were.
  let answer: RequestAnswer | undefined;
  if (open.length === 0) {
    const outcome = cardOutcome(t, rows);
    answer = {
      done: outcome.accepted,
      text: cardDecidedBy(t, rows, me.user.id),
      time: first.decidedAt ? formatTime(i18n.language, first.decidedAt) : undefined,
    };
  }

  const unsent = open.filter((p) => !p.canDecide && !p.askedAt);
  const sent = open.find((p) => p.askedAt);
  const state = decides ? undefined : mine && unsent.length > 0 ? t(onlyKey(first)) : t("proposals.waitingAdmin");
  const decision = decides ? (
    <>
      <Button
        size="sm"
        variant={del ? "danger" : "primary"}
        disabled={decide.isPending || chosen.length === 0}
        loading={decide.isPending && decide.variables?.decision === "accept"}
        onClick={() => (del ? setConfirming(true) : run("accept"))}
      >
        {all
          ? t(del ? "rightHand.remove.deleteAll" : "rightHand.remove.archiveAll")
          : t(del ? "rightHand.remove.deleteSome" : "rightHand.remove.archiveSome", { count: chosen.length })}
      </Button>
      <Button
        size="sm"
        variant="ghost"
        disabled={decide.isPending || chosen.length === 0}
        loading={decide.isPending && decide.variables?.decision === "refuse"}
        onClick={() => run("refuse")}
      >
        {t(mine ? "rightHand.card.dismiss" : "rightHand.card.decline")}
      </Button>
    </>
  ) : mine && unsent.length > 0 ? (
    <Button
      size="sm"
      variant="primary"
      icon="arrowUp"
      loading={ask.isPending}
      onClick={async () => {
        try {
          for (const p of unsent) await ask.mutateAsync(p.id);
        } catch (e) {
          failed(e);
        }
      }}
    >
      {t("rightHand.card.askAdmin")}
    </Button>
  ) : (
    sent?.askedAt && (
      <span className="rq__sent ac-iconline">
        <Icon name="arrowUp" size={14} />
        <span>{sentToText(t, i18n.language, decidersOf(sent, members, roles, null), sent.askedAt)}</span>
      </span>
    )
  );
  return (
    <>
      <DeleteAgentsDialog
        key={String(confirming)}
        names={confirming ? chosen.map(nameOf) : null}
        pending={decide.isPending}
        onConfirm={() => run("accept")}
        onClose={() => setConfirming(false)}
      />
      <RequestCard
        id={first.id}
        kind="proposal"
        agent={dir.anyAgent(first.proposedByAgentId ?? first.agentId)}
        label={label}
        mine={decides}
        waitingFor={state}
        answer={answer}
        lead={del && !answer ? `${proposalWhy(t, first)} ${t("rightHand.remove.deleteHelp")}` : proposalWhy(t, first)}
        body={
          <ul className="proposal-rows">
            {rows.map((p) => {
              const agent = dir.anyAgent(p.agentId);
              const name = nameOf(p);
              const status = rowStatus(t, p);
              return (
                <li key={p.id} className="proposal-row ac-mediarow ac-mediarow--row">
                  <span className="ac-mediarow__face">
                    <AgentAvatar agentId={p.agentId} size="sm" name={name} />
                  </span>
                  <span className="ac-mediarow__head">
                    <b className="proposal-row__name">{name}</b>
                    {agent && (
                      <span className="ac-mediarow__meta">
                        {[`@${agent.handle}`, agent.role].filter(Boolean).join(" · ")}
                      </span>
                    )}
                  </span>
                  <span className="ac-mediarow__end">
                    {status && <span className="proposal-row__status">{status}</span>}
                    {isOpen(p) && p.canDecide && (
                      <Switch
                        checked={!off.has(p.id)}
                        disabled={decide.isPending}
                        onCheckedChange={(on) => toggle(p.id, on)}
                        aria-label={t("proposals.include", { name })}
                      />
                    )}
                  </span>
                </li>
              );
            })}
          </ul>
        }
        actions={(!answer && decision) || undefined}
        what={label}
        locked={decide.isPending || ask.isPending}
      />
    </>
  );
}

/**
 * One row: "Propõe uma mudança", the agent in the well, "Modelo: Haiku → Sonnet" a line each, and the decision.
 * Who may decide it gets Aplicar and Descartar (Recusar in the inbox); the person who asked and can't, Pedir a um
 * admin, then whom it went to. Decided, one line with who did it.
 */
function SettingsRow({
  p,
  delegate,
  first = true,
}: {
  p: Proposal;
  /** The right hand looked at the card for the person it is for (ADR 0139): one decision, Desfazer on the first row. */
  delegate?: CardDelegate | null;
  first?: boolean;
}) {
  const { t, i18n } = useTranslation();
  const { org, me } = useOrg();
  const dir = useDirectory(org.id);
  const modelLabel = useModelLabel();
  const members = useMembers(org.id).data ?? [];
  const channels = useChannels(org.id).data ?? [];
  const roles = useRoles(org.id).data?.roles ?? [];
  const decide = useDecideProposal(org.id);
  const ask = useAskProposal(org.id);
  const redo = useSendDm(org.id);
  const toast = useToast();
  const agent = dir.anyAgent(p.agentId);
  const proposer = dir.anyAgent(p.proposedByAgentId ?? p.agentId);
  const name = agent?.name ?? t("channel.unknownAgent");
  const g = agentGrammar(name);
  const lines = (p.settings ?? []).map((l) =>
    settingLineText(t, i18n.language, l, {
      model: (id) => modelLabel(id) ?? id,
      person: (id) => dir.memberById.get(id)?.name,
      channel: (id) => channels.find((c) => c.id === id)?.name,
      role: dir.roleName,
    }),
  );
  const failed = (e: unknown) => toast.show(errorText(t, e), "error");
  const mine = p.requestedBy?.userId === me.user.id;
  const label = t("proposals.titleSettings", g);
  const delegated = useDelegateLine(delegate);
  const byRightHand = delegated && (delegate?.state === "approved" || delegate?.state === "undone");

  // Decided: the same card, the lines it changed still there, and who did it, when and Desfazer where the buttons were.
  let answer: RequestAnswer | undefined;
  if (p.status !== "pending") {
    answer = {
      done: p.status === "accepted" && delegate?.state !== "undone",
      text: byRightHand ? delegated : cardDecidedBy(t, [p], me.user.id),
      note: byRightHand && delegate?.reason ? inlineWords(delegate.reason) : undefined,
      time: p.decidedAt ? formatTime(i18n.language, p.decidedAt) : undefined,
      action: (byRightHand && first && <DelegateUndo d={delegate} />) || undefined,
    };
  }

  const asked = p.askedAt
    ? sentToText(t, i18n.language, decidersOf(p, members, roles, agent?.ownerUserId), p.askedAt)
    : null;
  const state = p.stale
    ? t("rightHand.card.stale")
    : p.canDecide
      ? undefined
      : p.askedAt
        ? t("proposals.waitingAdmin")
        : mine
          ? t(onlyKey(p), g)
          : t("proposals.waitingAdmin");
  const decision = p.stale ? (
    mine &&
    proposer && (
      <Button
        size="sm"
        variant="primary"
        icon="refresh"
        loading={redo.isPending}
        onClick={() =>
          redo.mutate({ agentId: proposer.id, body: t("rightHand.card.redoMessage", g) }, { onError: failed })
        }
      >
        {t("rightHand.card.redo")}
      </Button>
    )
  ) : p.canDecide ? (
    <>
      <Button
        size="sm"
        variant="primary"
        disabled={decide.isPending}
        loading={decide.isPending && decide.variables?.decision === "accept"}
        onClick={() => decide.mutate({ id: p.id, decision: "accept" }, { onError: failed })}
      >
        {t("rightHand.card.apply")}
      </Button>
      <Button
        size="sm"
        variant="ghost"
        disabled={decide.isPending}
        loading={decide.isPending && decide.variables?.decision === "refuse"}
        onClick={() => decide.mutate({ id: p.id, decision: "refuse" }, { onError: failed })}
      >
        {t(mine ? "rightHand.card.dismiss" : "rightHand.card.decline")}
      </Button>
    </>
  ) : asked ? (
    <span className="rq__sent ac-iconline">
      <Icon name="arrowUp" size={14} />
      <span>{asked}</span>
    </span>
  ) : (
    mine && (
      <Button
        size="sm"
        variant="primary"
        icon="arrowUp"
        loading={ask.isPending}
        onClick={() => ask.mutate(p.id, { onError: failed })}
      >
        {t("rightHand.card.askAdmin")}
      </Button>
    )
  );
  return (
    <RequestCard
      id={p.id}
      kind="proposal"
      agent={proposer}
      label={label}
      mine={p.canDecide && !p.stale}
      waitingFor={state}
      answer={answer}
      lead={p.stale && !answer ? t("rightHand.card.staleHelp", g) : proposalWhy(t, p)}
      object={{
        logo: <AgentAvatar agentId={p.agentId} name={name} size="md" />,
        title: t("rightHand.card.settings", { name }),
        detail: [agent?.handle ? `@${agent.handle}` : null, agent?.role].filter(Boolean).join(" · "),
      }}
      body={
        ((delegated && !answer) || lines.length > 0) && (
          <>
            {first && !answer && <DelegateNote d={delegate} />}
            {lines.length > 0 && (
              <dl className="rq__settings">
                {lines.map((l) => (
                  <div key={`${l.field}:${l.to}`} className="rq__setting">
                    <dt>{l.field}</dt>
                    <dd>
                      <s>{l.from}</s>
                      <Icon name="arrowRight" size={14} label={t("rightHand.card.to")} />
                      <b>{l.to}</b>
                    </dd>
                  </div>
                ))}
              </dl>
            )}
          </>
        )
      }
      actions={(!answer && decision) || undefined}
      what={label}
      locked={decide.isPending || ask.isPending || redo.isPending}
    />
  );
}

/**
 * "Pedir a um admin" in the inbox of whoever may decide it (`change_request`): the same card, theirs to decide (a new
 * agent's, created as them from here).
 */
export function ChangeRequestCard({ n }: { n: AppNotification }) {
  return <ChangeRequestProposal n={n} />;
}

function ChangeRequestProposal({ n }: { n: AppNotification }) {
  const { org } = useOrg();
  const proposalId = n.source.proposalId;
  const rows = useCardProposals(org.id, proposalId ? [proposalId] : []);
  const agentCard = useAgentProposal(org.id, proposalId ? null : (n.source.messageId ?? null)).data;
  const [p] = rows;
  const removal = removalOf(rows);
  if (p && removal) return <RemovalCard rows={rows} removal={removal} />;
  if (p) return <SettingsRow p={p} />;
  if (!agentCard) return null;
  return (
    <AgentProposalCardView
      messageId={agentCard.messageId}
      proposerId={agentCard.proposedByAgentId}
      sentAt={n.createdAt}
      card={agentCard}
    />
  );
}

/**
 * The right hand's people card (`propose_member_changes`): a row per person and change ("Ganha Dono", "Perde Vendas",
 * "Remover do workspace"), each applied with the members screen's own call as whoever clicks, removal through its
 * confirmation. Who can't reads who may. Done from the members list.
 */
export function MemberChangesCardView({ message, card }: { message: Message; card: MemberChangesCard }) {
  return (
    <CardVia messageId={message.id}>
      <MemberChanges message={message} card={card} />
    </CardVia>
  );
}

function MemberChanges({ message, card }: { message: Message; card: MemberChangesCard }) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const dir = useDirectory(org.id);
  const members = useMembers(org.id);
  const known = useRoles(org.id);
  const roles = known.data?.roles ?? [];
  const change = useChangeRole(org.id);
  const setRoles = useSetMemberRoles(org.id);
  const toast = useToast();
  const [removing, setRemoving] = useState<{ userId: string; name: string } | null>(null);
  const people = members.data ?? [];
  const title = t("rightHand.people.title");
  const what = (r: MemberChangeRow) => memberRowText(t, r, (id) => roles.find((x) => x.id === id)?.name);
  const may = (r: MemberChangeRow) => can(org, memberRowNeeds(r, people));
  const done = (r: MemberChangeRow) => members.isSuccess && memberRowDone(r, people);
  const failed = (e: unknown) => toast.show(errorText(t, e), "error");
  const apply = (r: MemberChangeRow) => {
    if ("remove" in r) return setRemoving({ userId: r.userId, name: r.name });
    if ("role" in r) return change.mutate({ userId: r.userId, role: r.role }, { onError: failed });
    // Roles are set whole: from their roles as listed now, never from a list not loaded yet (that would drop the rest).
    const now = people.find((p) => p.userId === r.userId)?.roleIds;
    if (now) setRoles.mutate({ userId: r.userId, roleIds: rolesAfter(r, now) }, { onError: failed });
  };
  // Every row done: the same card, each row saying so, and no footer.
  const over = members.isSuccess && card.rows.every(done);
  const open = card.rows.filter((r) => !done(r));
  const mine = open.some(may);
  const blocked = memberRowsBlocked(open, may);
  return (
    <>
      <RemoveMemberDialog person={removing} onClose={() => setRemoving(null)} />
      <RequestCard
        id={message.id}
        kind="proposal"
        agent={dir.anyAgent(message.author.id ?? "")}
        label={title}
        mine={mine}
        ended={over}
        waitingFor={mine ? undefined : t(blocked)}
        lead={card.why}
        body={
          <ul className="proposal-rows">
            {card.rows.map((r) => (
              <li key={`${r.userId}:${what(r)}`} className="proposal-row ac-mediarow ac-mediarow--row">
                <span className="ac-mediarow__face">
                  <PersonAvatar id={r.userId} name={r.name} size="sm" />
                </span>
                {/* Their email too: a display name alone can be anyone's (the card may follow what someone else wrote). */}
                <span className="ac-mediarow__head">
                  <b className="proposal-row__name">{r.name}</b>
                  <span className="ac-mediarow__meta">{people.find((p) => p.userId === r.userId)?.email}</span>
                </span>
                <span className="ac-mediarow__body">{what(r)}</span>
                <span className="ac-mediarow__end ac-mediarow__end--wrap">
                  {done(r) ? (
                    <span className="proposal-row__status">{t("rightHand.people.done")}</span>
                  ) : (
                    members.isSuccess &&
                    // A row offers its button only once it can name the roles it gives or takes.
                    known.isSuccess &&
                    may(r) && (
                      <Button
                        size="sm"
                        variant={"remove" in r ? "danger" : "primary"}
                        loading={
                          (change.isPending && change.variables?.userId === r.userId) ||
                          (setRoles.isPending && setRoles.variables?.userId === r.userId)
                        }
                        onClick={() => apply(r)}
                      >
                        {"remove" in r ? t("members.remove.item") : t("rightHand.card.apply")}
                      </Button>
                    )
                  )}
                </span>
              </li>
            ))}
          </ul>
        }
        what={title}
        locked={change.isPending || setRoles.isPending}
      />
    </>
  );
}

/**
 * The right hand's "Open" offer (`offer_open_page`) as a pill: the screen's name, its line under it, and "Open", which
 * goes there; the screen asks what it always asks (a deletion's code and typed name, Stripe, our key dialogs) and
 * checks who may. Who can't reads it under the pill.
 */
export function OpenPageCardView({ card }: { card: OpenPageCard }) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const dir = useDirectory(org.id);
  const channels = useChannels(org.id);
  const server = useAuthConfig().data;
  const navigate = useNavigate();
  const page = APP_PAGES[card.page];
  const section = SETTINGS_SECTIONS.find(
    (s) => page.web === `/settings/${s.id}` || page.web.startsWith(`/settings/${s.id}?`),
  );
  // A settings section by the name the settings list shows (a personal workspace's About you, ADR 0159).
  const named =
    section && page.label === `settings.section.${section.id}`
      ? t(settingsSectionNameKey(org, section.id))
      : t(page.label as never);
  const title =
    card.page === "agent"
      ? (dir.anyAgent(card.agentId ?? "")?.name ?? t("channel.unknownAgent"))
      : card.page === "channel"
        ? `#${channels.data?.find((c) => c.id === card.channelId)?.name ?? ""}`
        : named;
  const path = appPagePath(page.web, card);
  const allowed = section
    ? section.allowed(org, server) && (!page.may || can(org, page.may))
    : !page.may || can(org, page.may);
  const go = allowed && path ? () => void navigate({ href: `/org/${org.id}${path}` }) : null;
  // An offer to go somewhere, not a decision: it never pulses, its "Open" is the soft primary.
  return (
    <RequestOpen
      mine={false}
      icon="external"
      label={title}
      action={
        go ? (
          <EventPillAction primary onClick={go}>
            {t("rightHand.open.open")}
          </EventPillAction>
        ) : undefined
      }
      below={
        card.why || !go ? (
          <>
            {card.why && <p>{inlineWords(card.why)}</p>}
            {!go && <p>{t("rightHand.open.notAllowed")}</p>}
          </>
        ) : undefined
      }
    >
      {title}
    </RequestOpen>
  );
}
