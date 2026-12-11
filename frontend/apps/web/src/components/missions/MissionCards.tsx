import type {
  Message,
  Mission,
  MissionDecision,
  MissionLinkMeta,
} from "@vortoone/client";
import {
  keys,
  useMission,
  useMissionAct,
  useMissionDecisions,
  useMissionDeliveries,
  useMissionPlan,
} from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import { formatTime } from "@vortoone/client/lib/format";
import {
  missionCardRef,
  planCounts,
  summaryParts,
} from "@vortoone/client/lib/missions";
import {
  Button,
  Checkbox,
  Chip,
  Icon,
  Locked,
  RadioCard,
  RadioGroup,
  Skeleton,
  Switch,
  Textarea,
} from "@vortoone/ui";
import { useQuery } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useApi } from "@/api/context";
import { FoldedBody } from "@/chat/FoldedBody";
import { ActorAvatar, AgentAvatar } from "@/components/AgentAvatar";
import { ArtifactCard } from "@/components/artifacts/ArtifactCard";
import { useOrg } from "@/components/org-context";
import { SharedWorkBasis } from "@/components/SharedWorkBasis";
import { useDirectory } from "@/hooks/useDirectory";
import { inlineWords } from "@/lib/markdown";
import { useToast } from "@/lib/toast";
import {
  MissionHead,
  MissionStatusChip,
} from "./MissionBits";

/**
 * A topic goal's cards inside the topic (ADR-038 step 7): the decision card, the delivery card, the link card on a
 * topic's root, and the `/summary` and `/plan` cards only the person who typed them sees.
 */

/** "Começou" over a card for a moment after a click (reduced motion: none). */
function useStamp() {
  const [stamp, setStamp] = useState<string | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  // A card that leaves takes its stamp's timer along.
  useEffect(() => () => clearTimeout(timer.current), []);
  const show = (text: string) => {
    setStamp(text);
    clearTimeout(timer.current);
    timer.current = setTimeout(() => setStamp(null), 900);
  };
  const node = stamp ? (
    <div className="mi-stamp" role="status">
      <span className="mi-ok">
        <Icon name="check" size={16} />
      </span>
      {stamp}
    </div>
  ) : null;
  return { show, node };
}

// ── Plan card ─────────────────────────────────────────────────────────────────

// ── Decision card ─────────────────────────────────────────────────────────────

export function MissionDecisionCard({ message }: { message: Message }) {
  const ref = missionCardRef(message.meta, "missionDecision");
  const { org } = useOrg();
  const decisions = useMissionDecisions(org.id, ref?.missionId);
  const mission = useMission(org.id, ref?.missionId);
  const d = decisions.data?.find((x) => x.id === ref?.id);
  if (!ref) return null;
  if (!d || !mission.data || mission.isError) {
    return decisions.isPending || mission.isPending ? (
      <div className="mi-card" aria-hidden="true">
        <Skeleton width="55%" height={18} />
      </div>
    ) : null;
  }
  return <DecisionBody decision={d} mission={mission.data} onReadBasis={() => void mission.refetch()} />;
}

function DecisionBody({ decision: d, mission: m, onReadBasis }: {
  decision: MissionDecision;
  mission: Mission;
  onReadBasis: () => void;
}) {
  const { t, i18n } = useTranslation();
  const { org } = useOrg();
  const api = useApi();
  const dir = useDirectory(org.id);
  const toast = useToast();
  const stamp = useStamp();
  const [pick, setPick] = useState<string | null>(d.status === "provisional" ? d.chosen : null);
  const choose = useMissionAct(org.id, m.id, (option: string) => api.missions.choose(org.id, m.id, d.id, option));
  const name = (id: string | null) => (id ? (dir.memberById.get(id)?.name ?? t("missions.someone")) : "");
  if (d.status === "taken") {
    return (
      <div className="mi-card">
        <div className="mi-decided">
          <span className="mi-ok">
            <Icon name="check" size={16} />
          </span>
          <span className="mi-decided__t">
            <b>{t("missions.decision.taken", { question: d.question, option: d.chosen ?? "" })}</b>
            <small>
              {t("missions.decision.takenBy", {
                name: name(d.chosenBy),
                time: d.chosenAt ? formatTime(i18n.language, d.chosenAt) : "",
              })}
            </small>
          </span>
        </div>
      </div>
    );
  }
  // 拍板人（所有者、设目标的人、「决定」成员）选；别人只看
  const canDecide = m.canAct && m.canDrive !== false;
  const submit = () => {
    if (!pick || !canDecide) return;
    choose.mutate(pick, {
      onSuccess: () => {
        stamp.show(t("missions.decision.decided"));
        toast.show(t("missions.decision.decidedToast"));
      },
      onError: (error) => toast.show(errorText(t, error), "error"),
    });
  };
  return (
    <div className="mi-card">
      <div className="mi-tags">
        {d.blocking ? (
          <Chip icon="lock">{t("missions.decision.blocking")}</Chip>
        ) : (
          <Chip icon="clock">{t("missions.decision.provisional", { option: d.chosen ?? "" })}</Chip>
        )}
      </div>
      <div className="mi-q">
        <h3>{inlineWords(d.question, "dq")}</h3>
      </div>
      <SharedWorkBasis basis={m.basis} onRead={onReadBasis} />
      <Locked when={choose.isPending}>
        <RadioGroup className="mi-opts" value={pick ?? ""} onValueChange={(v) => setPick(v)} aria-label={d.question}>
          {d.options.map((o, i) => (
            <RadioCard
              key={o}
              value={o}
              id={`decision-${d.id}-${i}`}
              checked={pick === o}
              disabled={!canDecide}
              title={o}
              aside={d.recommendation === o ? <Chip icon="bolt">{t("missions.decision.recommended")}</Chip> : undefined}
            />
          ))}
        </RadioGroup>
      </Locked>
      {(d.why || d.impact) && (
        <div className="mi-why">
          {d.why && (
            <>
              <span className="mi-why__k">
                <AgentAvatar agentId={m.agentId} name={dir.agentById.get(m.agentId)?.name ?? ""} size="xs" />
                {t("missions.decision.why")}
              </span>
              <span>{inlineWords(d.why, "dw")}</span>
            </>
          )}
          {d.impact && (
            <>
              <span className="mi-why__k">{t("missions.decision.impact")}</span>
              <span>{d.impact}</span>
            </>
          )}
        </div>
      )}
      <div className="mi-foot">
        <Locked when={choose.isPending}>
          {canDecide && (
            <Button
              variant="primary"
              size="sm"
              icon="check"
              disabled={!pick}
              loading={choose.isPending}
              onClick={submit}
            >
              {pick ? t("missions.decision.decide", { option: pick }) : t("missions.decision.pick")}
            </Button>
          )}
        </Locked>
        {!canDecide && <span className="mi-hint">{t("missions.decision.readOnly")}</span>}
      </div>
      {stamp.node}
    </div>
  );
}

// ── Delivery card (the end of a mission) ──────────────────────────────────────

/**
 * The mission's end, like an approval (ADR 0029): what was delivered (the
 * summary, the files as thumbnails that open in the Drive), "O que conferir"
 * as items each person checks for themselves, and for the owner or deciders
 * "Concluir missão" (with "Salvar decisões e lições na wiki") or "Pedir
 * ajustes" (a note that resumes the work). Every plan item done and nothing
 * running without a call to complete_mission: the smaller "Tudo pronto" card.
 */
export function MissionDeliveryCard({ message }: { message: Message }) {
  const ref = missionCardRef(message.meta, "missionDelivery");
  const { t, i18n } = useTranslation();
  const { org, me } = useOrg();
  const api = useApi();
  const dir = useDirectory(org.id);
  const toast = useToast();
  const deliveries = useMissionDeliveries(org.id, ref?.missionId);
  const mission = useMission(org.id, ref?.missionId);
  const stamp = useStamp();
  const [asking, setAsking] = useState(false);
  const [note, setNote] = useState("");
  const [wiki, setWiki] = useState(true);
  const missionId = ref?.missionId ?? "";
  const deliveryId = ref?.id ?? "";
  const accept = useMissionAct(org.id, missionId, (input: { saveToWiki: boolean; note?: string }) =>
    api.missions.acceptDelivery(org.id, missionId, deliveryId, input),
  );
  const changes = useMissionAct(org.id, missionId, (text: string) =>
    api.missions.requestDeliveryChanges(org.id, missionId, deliveryId, text),
  );
  const check = useMissionAct(org.id, missionId, ({ itemId, checked }: { itemId: string; checked: boolean }) =>
    api.missions.checkDelivery(org.id, missionId, deliveryId, itemId, checked),
  );
  const d = deliveries.data?.find((x) => x.id === ref?.id);
  const m = mission.data;
  if (!ref) return null;
  if (!d || !m || mission.isError) {
    return deliveries.isPending ? (
      <div className="mi-card" aria-hidden="true">
        <Skeleton width="55%" height={18} />
      </div>
    ) : null;
  }
  // A newer delivery replaced this one: it says so in one quiet line.
  if (d.status === "superseded") {
    return (
      <p className="mi-evt ac-iconline">
        <Icon name="refresh" size={14} />
        <span>{t("missions.delivery.superseded")}</span>
      </p>
    );
  }
  const who = d.decidedBy ? (dir.memberById.get(d.decidedBy)?.name ?? t("missions.someone")) : "";
  const time = d.decidedAt ? formatTime(i18n.language, d.decidedAt) : "";
  if (d.status !== "pending") {
    return (
      <section className="mi-card" aria-label={t("missions.delivery.label")}>
        <div className="mi-decided">
          <span className="mi-ok">
            <Icon name={d.status === "accepted" ? "check" : "edit"} size={16} />
          </span>
          <span className="mi-decided__t">
            <b>{d.status === "accepted" ? t("missions.delivery.accepted") : t("missions.delivery.changesAsked")}</b>
            <small>
              {t("missions.review.by", { name: who, time })}
              {d.note ? ` · ${d.note}` : ""}
            </small>
          </span>
        </div>
        {d.status === "accepted" && !d.saveToWiki && m.canSaveWiki === true && (
          <Button size="sm" variant="ghost" loading={accept.isPending}
            onClick={() => accept.mutate({ saveToWiki: true, note: d.note ?? undefined }, {
              onError: (error) => toast.show(errorText(t, error), "error"),
            })}>
            {t("missions.delivery.saveToWiki")}
          </Button>
        )}
      </section>
    );
  }
  const decide = m.canAct && m.status !== "done" && m.status !== "canceled";
  const canAsk = decide && m.canDrive !== false;
  const canSaveWiki = m.canSaveWiki !== false;
  const finish = () =>
    accept.mutate({ saveToWiki: wiki && canSaveWiki }, {
      onSuccess: () => stamp.show(t("missions.delivery.acceptedStamp")),
      onError: (error) => toast.show(errorText(t, error), "error"),
    });
  const ask = () =>
    changes.mutate(note.trim(), {
      onSuccess: () => {
        stamp.show(t("missions.delivery.sentStamp"));
        setAsking(false);
        setNote("");
      },
      onError: (error) => toast.show(errorText(t, error), "error"),
    });
  const checked = d.checklist.filter((c) => c.checkedBy.includes(me.user.id)).length;
  return (
    <section
      className={d.auto ? "mi-card mi-delivery mi-delivery--auto" : "mi-card mi-delivery"}
      aria-label={t("missions.delivery.label")}
    >
      <div className="mi-tags">
        <Chip icon="flag" tone={decide ? "waiting" : "neutral"}>
          {decide ? t("missions.status.awaitingClose") : t("missions.status.readyToClose")}
        </Chip>
      </div>
      <div className="mi-q">
        <h3>{d.auto ? t("missions.delivery.allDone") : t("missions.delivery.title", { title: m.title })}</h3>
        {d.auto ? <p>{t("missions.delivery.allDoneText")}</p> : d.summary && <FoldedBody body={d.summary} />}
      </div>
      <SharedWorkBasis basis={m.basis} onRead={() => void mission.refetch()} />
      {d.artifactIds.length > 0 && (
        <div className="artifact-cards">
          {d.artifactIds.map((id) => (
            <ArtifactCard key={id} artifact={{ id }} />
          ))}
        </div>
      )}
      {d.checklist.length > 0 && (
        <section className="mi-delivery__check" aria-label={t("missions.delivery.check")}>
          <h4>
            {t("missions.delivery.check")}
            <span>{t("missions.delivery.checked", { done: checked, total: d.checklist.length })}</span>
          </h4>
          <ul>
            {d.checklist.map((c) => {
              const mine = c.checkedBy.includes(me.user.id);
              const others = c.checkedBy.filter((u) => u !== me.user.id);
              return (
                <li key={c.id} data-done={mine || undefined}>
                  <Checkbox
                    id={`dl-${d.id}-${c.id}`}
                    checked={mine}
                    disabled={!m.canAct}
                    onCheckedChange={(v) => check.mutate({ itemId: c.id, checked: v })}
                  />
                  <label htmlFor={`dl-${d.id}-${c.id}`}>{c.text}</label>
                  {others.length > 0 && (
                    <span className="mi-delivery__by" title={others.map((u) => dir.memberById.get(u)?.name).join(", ")}>
                      {others.slice(0, 3).map((u) => (
                        <ActorAvatar
                          key={u}
                          actor={{ type: "person", id: u }}
                          name={dir.memberById.get(u)?.name ?? ""}
                          size="xs"
                        />
                      ))}
                    </span>
                  )}
                </li>
              );
            })}
          </ul>
        </section>
      )}
      <Locked when={changes.isPending || accept.isPending}>
        {asking && canAsk && (
          <div className="mi-note">
            <Textarea
              value={note}
              rows={3}
              autoFocus
              aria-label={t("missions.delivery.noteLabel")}
              placeholder={t("missions.delivery.notePlaceholder")}
              onChange={(e) => setNote(e.target.value)}
            />
          </div>
        )}
        {decide ? (
          <div className="mi-foot">
            {asking && canAsk ? (
              <>
                <Button
                  variant="primary"
                  size="sm"
                  icon="send"
                  disabled={!note.trim()}
                  loading={changes.isPending}
                  onClick={ask}
                >
                  {t("missions.delivery.sendChanges")}
                </Button>
                <Button size="sm" variant="ghost" onClick={() => setAsking(false)}>
                  {t("common.cancel")}
                </Button>
              </>
            ) : (
              <>
                <Button variant="primary" size="sm" icon="check" loading={accept.isPending} onClick={finish}>
                  {t("missions.delivery.accept")}
                </Button>
                {canAsk && <Button size="sm" icon="edit" onClick={() => setAsking(true)}>
                  {t("missions.delivery.askChanges")}
                </Button>}
                {canSaveWiki && <span className="mi-delivery__wiki">
                  <Switch id={`dl-wiki-${d.id}`} checked={wiki} onCheckedChange={setWiki} />
                  <label htmlFor={`dl-wiki-${d.id}`}>{t("missions.delivery.saveToWiki")}</label>
                </span>}
              </>
            )}
          </div>
        ) : (
          <div className="mi-foot">
            <span className="mi-hint">{t("missions.delivery.readOnly")}</span>
          </div>
        )}
      </Locked>
      {stamp.node}
    </section>
  );
}

// ── Lines in the thread ───────────────────────────────────────────────────────

// ── The mission's link card, where it was asked ───────────────────────────────

/**
 * Under the agent's reply in the conversation where the person asked, when
 * the mission lives in another thread (a flat DM): its title, its state
 * (live via `mission.updated`), who works on which computer, and Abrir
 * thread / Ver plano.
 */
export function MissionLinkCard({ link }: { link: MissionLinkMeta }) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const dir = useDirectory(org.id);
  const navigate = useNavigate();
  const mission = useMission(org.id, link.missionId);
  const m = mission.data;
  const threadLink = {
    to: "/org/$orgId/threads/$threadId" as const,
    params: { orgId: org.id, threadId: link.threadId },
  };
  if (!m) {
    return mission.isPending ? (
      <div className="mi-card mi-linkcard" aria-hidden="true">
        <Skeleton width="55%" height={18} />
      </div>
    ) : null;
  }
  const agentName = dir.agentById.get(m.agentId)?.name ?? "";
  // Before Start: still planning, or the plan is there and waits for the person who asked.
  const proposed = m.status === "proposed" ? (m.plan.total > 0 ? "ready" : "planning") : null;
  return (
    <section className="mi-card mi-linkcard" aria-label={t("missions.link.label", { title: m.title })}>
      <MissionHead
        agentId={m.agentId}
        agentName={agentName}
        running={m.runningTasks > 0}
        title={<Link {...threadLink}>{m.title}</Link>}
        meta={[agentName]}
        right={
          proposed ? (
            <Chip
              icon={proposed === "ready" ? "waiting" : "document"}
              tone={proposed === "ready" && m.role === "owner" ? "waiting" : "neutral"}
            >
              {proposed === "planning"
                ? t("missions.link.status.planning")
                : m.role === "owner"
                  ? t("missions.link.status.ready")
                  : t("missions.link.status.readyOther")}
            </Chip>
          ) : (
            <MissionStatusChip mission={m} />
          )
        }
      />
      <div className="mi-linkcard__foot">
        <Button size="sm" variant="primary" icon="thread" onClick={() => void navigate(threadLink)}>
          {t("missions.list.openThread")}
        </Button>
      </div>
    </section>
  );
}

// ── `/summary` and `/plan`: only you see them ─────────────────────────────────

export function MissionEphemeral({
  kind,
  missionId,
  onClose,
}: {
  kind: "summary" | "plan";
  missionId: string;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const api = useApi();
  const summary = useQuery({
    queryKey: keys.missionPart(org.id, missionId, "summary"),
    queryFn: () => api.missions.summary(org.id, missionId),
    enabled: kind === "summary",
    staleTime: 0,
  });
  const plan = useMissionPlan(org.id, missionId, kind === "plan");
  const items = plan.data?.current?.items ?? [];
  const counts = planCounts(items);
  return (
    <section className="mi-card mi-ephemeral" aria-label={t(`missions.ephemeral.${kind}`)}>
      <div className="mi-ephemeral__head">
        <Icon name={kind === "summary" ? "layers" : "document"} size={16} />
        <b>{t(`missions.ephemeral.${kind}`)}</b>
        <Button size="sm" variant="ghost" iconOnly icon="close" aria-label={t("common.close")} onClick={onClose} />
      </div>
      {kind === "summary" ? (
        summary.data ? (
          <ul>
            {summaryParts(summary.data).map((p) => (
              <li key={p.key}>{t(`missions.summary.${p.key}`, { count: p.count, total: p.total ?? 0 })}</li>
            ))}
          </ul>
        ) : (
          <Skeleton width="60%" />
        )
      ) : plan.data ? (
        <>
          <ul>
            {items.map((i) => (
              <li key={i.id}>
                <span className={i.status === "done" ? "mi-box mi-box--on" : "mi-box"} aria-hidden="true">
                  {i.status === "done" && <Icon name="check" size={14} />}
                </span>
                <span>
                  {i.title}{" "}
                  {i.status !== "todo" && i.status !== "done" && <small>{t(`missions.item.${i.status}`)}</small>}
                </span>
              </li>
            ))}
          </ul>
          <p className="mi-ephemeral__foot">
            {t("missions.ephemeral.planLine", {
              done: counts.done,
              total: counts.total,
              version: plan.data.current?.version ?? 0,
            })}
          </p>
        </>
      ) : (
        <Skeleton width="60%" />
      )}
      <p className="mi-ephemeral__foot">{t("missions.ephemeral.onlyYou")}</p>
    </section>
  );
}
