import type { DeliveryCard, Message, SpecCard as SpecCardData, SpecChange, Verdict } from "@vortoone/client";
import {
  useChannels,
  useDecideSpec,
  useDecideSpecChange,
  useDecideVerdict,
  useDeliveryCard,
  useIssue,
  usePublishDelivery,
  useSpecCard,
  useApi,
  useSpecChange,
  useVerdict,
} from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import { formatTime } from "@vortoone/client/lib/format";
import { Alert, Button, Chip, Field, Icon, Select, Skeleton, Textarea } from "@vortoone/ui";
import { Link } from "@tanstack/react-router";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useChannelActions } from "@/components/channel-actions";
import { DeliveryAction } from "@/components/DeliveryAction";
import { ChannelWorkReview } from "@/components/ChannelWorkReview";
import { isLocalCodexOwner } from "@/components/new-agent/PersonalCodexSessions";
import { canAcceptReview, canRequestInThread, deliveryMessageText, matchedReview, openDeliveryLabel, publishableCard, reviewableCard } from "./delivery-review";
import "./delivery-review.css";
import { useOrg } from "@/components/org-context";
import { DiscussionCardView } from "@/components/specs/DiscussionCard";
import { useDirectory } from "@/hooks/useDirectory";
import { useToast } from "@/lib/toast";
import "@/components/missions/missions.css";

type SpecRefKind = "review" | "handoff" | "change" | "delivery" | "verdict" | "discussion" | "memo";

/** `meta.specCard` on the message: which card — spec approval, hand-off, change request, or a code delivery. */
export function specCardRef(meta: Message["meta"]): { kind: SpecRefKind; id: string } | null {
  const ref = meta?.specCard;
  if (!ref || typeof ref !== "object") return null;
  const { kind, id } = ref as { kind?: unknown; id?: unknown };
  const kinds: unknown[] = ["review", "handoff", "change", "delivery", "verdict", "discussion", "memo"];
  if (!kinds.includes(kind) || typeof id !== "string" || !id) return null;
  return { kind: kind as SpecRefKind, id };
}

/**
 * 规格书的批准卡与交接卡（ADR-038 第 3 步）。批准卡在产品频道：所有者选目标频道批准，或写理由退回；
 * 交接卡在目标频道：这一版的验收标准，和回到原话题的链接。
 */
export function SpecCardView({ message }: { message: Message }) {
  const ref = specCardRef(message.meta);
  if (ref?.kind === "change") return <SpecChangeView id={ref.id} channelId={message.channelId} />;
  if (ref?.kind === "delivery") return <DeliveryView key={ref.id} id={ref.id} message={message} />;
  if (ref?.kind === "verdict") return <VerdictView id={ref.id} channelId={message.channelId} />;
  if (ref?.kind === "discussion" || ref?.kind === "memo")
    return <DiscussionCardView id={ref.id} channelId={message.channelId} memo={ref.kind === "memo"} />;
  return <SpecCardPanel message={message} />;
}

function SpecCardPanel({ message }: { message: Message }) {
  const ref = specCardRef(message.meta);
  const { org } = useOrg();
  const card = useSpecCard(org.id, message.channelId, ref?.id ?? null);
  if (!ref) return null;
  if (!card.data) {
    return card.isPending ? (
      <div className="mi-card" aria-hidden="true">
        <Skeleton width="55%" height={18} />
      </div>
    ) : null;
  }
  return <SpecBody card={card.data} channelId={message.channelId} handoff={ref.kind === "handoff"} />;
}

function SpecBody({ card, channelId, handoff }: { card: SpecCardData; channelId: string; handoff: boolean }) {
  const { i18n } = useTranslation();
  const zh = i18n.language.toLowerCase().startsWith("zh");
  const { org } = useOrg();
  const dir = useDirectory(org.id);
  const channels = useChannels(org.id);
  const toast = useToast();
  const decide = useDecideSpec(org.id, channelId, card.id);
  const [target, setTarget] = useState(card.defaultTargetChannelId ?? "");
  const [rejecting, setRejecting] = useState(false);
  const [reason, setReason] = useState("");
  const channelName = (id: string | null) =>
    (id && (channels.data ?? []).find((c) => c.id === id)?.name) || (zh ? "另一个频道" : "another channel");
  const who = card.decidedBy ? (dir.memberById.get(card.decidedBy)?.name ?? (zh ? "所有者" : "the owner")) : "";
  const when = card.decidedAt ? formatTime(i18n.language, card.decidedAt) : "";
  const state = {
    pending: zh ? "等所有者批准" : "Waiting for the owner",
    approved: zh ? "已批准" : "Approved",
    rejected: zh ? "已退回" : "Sent back",
    superseded: zh ? "已有更新的版本" : "Replaced by a newer version",
  }[card.state];
  const targets = (channels.data ?? []).filter((c) => c.id !== channelId && !c.localOnly);
  const selected = targets.find((c) => c.id === target);
  const fail = (error: unknown) => toast.show(errorText(i18n.t, error), "error");
  return (
    <div className="mi-card">
      <div className="mi-tags">
        <Chip icon={card.state === "approved" ? "check" : card.state === "pending" ? "clock" : "document"}>
          {handoff ? (zh ? "交接" : "Hand-off") : state}
        </Chip>
        <Chip icon="document">{zh ? `规格书 第 ${card.version} 版` : `Spec v${card.version}`}</Chip>
      </div>
      <div className="mi-q">
        <h3>{card.title}</h3>
      </div>
      <p className="small" style={{ margin: "6px 0 4px" }}>
        {zh ? "验收标准" : "Acceptance criteria"}
      </p>
      <ol className="small" style={{ margin: "0 0 8px", paddingInlineStart: 20 }}>
        {card.acceptance.map((item, index) => (
          <li key={index}>{item}</li>
        ))}
      </ol>
      {card.state === "approved" && !handoff && card.handoffMessageId && (
        <p className="small muted">
          {zh ? `${who} ${when} 批准，已交接到 ` : `Approved by ${who} ${when}, handed off to `}
          <Link to="/org/$orgId/threads/$threadId" params={{ orgId: org.id, threadId: card.handoffMessageId }}>
            # {channelName(card.targetChannelId)}
          </Link>
        </p>
      )}
      {handoff && (
        <p className="small muted">
          {zh ? `${who} ${when} 批准。` : `Approved by ${who} ${when}. `}
          <Link to="/org/$orgId/threads/$threadId" params={{ orgId: org.id, threadId: card.sourceThreadId }}>
            {zh ? "规格书原话题" : "The spec's topic"}
          </Link>
          {zh ? "。规格有问题，agent 会在这个话题里提规格变更请求。" : ". Spec problems come back here as change requests."}
        </p>
      )}
      {card.updatedToVersion && (
        <p className="small muted">
          {zh ? `已更新到第 ${card.updatedToVersion} 版。` : `Updated to v${card.updatedToVersion}.`}
        </p>
      )}
      {card.state === "rejected" && card.reason && (
        <p className="small muted">{zh ? `${who} 退回：${card.reason}` : `Sent back by ${who}: ${card.reason}`}</p>
      )}
      {card.canDecide && !rejecting && (
        <div className="mi-foot" style={{ flexWrap: "wrap", gap: 8, alignItems: "flex-end" }}>
          <Field label={zh ? "交接到" : "Hand off to"} id={`spec-target-${card.id}`}>
            <Select
              id={`spec-target-${card.id}`}
              value={selected?.id ?? "none"}
              onValueChange={(v) => setTarget(v === "none" ? "" : v)}
              options={[
                { value: "none", label: zh ? "选一个频道" : "Choose a channel" },
                ...targets.map((c) => ({ value: c.id, label: `# ${c.name}` })),
              ]}
            />
          </Field>
          <Button
            variant="primary"
            icon="check"
            disabled={!selected || decide.isPending}
            onClick={() =>
              decide.mutate(
                { approve: true, targetChannelId: target },
                {
                  onSuccess: () => toast.show(zh ? "已批准并交接" : "Approved and handed off"),
                  onError: fail,
                },
              )
            }
          >
            {zh ? "批准并交接" : "Approve and hand off"}
          </Button>
          <Button variant="ghost" disabled={decide.isPending} onClick={() => setRejecting(true)}>
            {zh ? "退回" : "Send back"}
          </Button>
        </div>
      )}
      {card.canDecide && rejecting && (
        <div className="mi-foot" style={{ flexDirection: "column", alignItems: "stretch", gap: 8 }}>
          <Field label={zh ? "退回的理由（会发在话题里，写规格书的 agent 照着改）" : "Why (posted in the topic)"} id={`spec-reason-${card.id}`}>
            <Textarea
              id={`spec-reason-${card.id}`}
              value={reason}
              maxLength={1000}
              rows={3}
              onChange={(e) => setReason(e.target.value)}
            />
          </Field>
          <div style={{ display: "flex", gap: 8 }}>
            <Button
              variant="primary"
              disabled={!reason.trim() || decide.isPending}
              onClick={() =>
                decide.mutate(
                  { approve: false, reason: reason.trim() },
                  { onSuccess: () => setRejecting(false), onError: fail },
                )
              }
            >
              {zh ? "退回" : "Send back"}
            </Button>
            <Button variant="ghost" disabled={decide.isPending} onClick={() => setRejecting(false)}>
              {zh ? "取消" : "Cancel"}
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}

/**
 * 规格变更请求（ADR-038 第 3 步第二部分）：开发在交接话题里提出；所有者转给产品改出下一版，或者写理由不改。
 * 转给产品之后，产品频道里的同一张卡只读。
 */
function SpecChangeView({ id, channelId }: { id: string; channelId: string }) {
  const { org } = useOrg();
  const change = useSpecChange(org.id, channelId, id);
  if (!change.data) {
    return change.isPending ? (
      <div className="mi-card" aria-hidden="true">
        <Skeleton width="55%" height={18} />
      </div>
    ) : null;
  }
  return <SpecChangeBody change={change.data} channelId={channelId} />;
}

function SpecChangeBody({ change, channelId }: { change: SpecChange; channelId: string }) {
  const { i18n } = useTranslation();
  const zh = i18n.language.toLowerCase().startsWith("zh");
  const { org } = useOrg();
  const dir = useDirectory(org.id);
  const toast = useToast();
  const decide = useDecideSpecChange(org.id, channelId, change.id);
  const [declining, setDeclining] = useState(false);
  const [note, setNote] = useState("");
  const who = change.decidedBy ? (dir.memberById.get(change.decidedBy)?.name ?? (zh ? "所有者" : "the owner")) : "";
  const state = {
    pending: zh ? "等所有者决定" : "Waiting for the owner",
    forwarded: zh ? "已交给产品" : "Sent to product",
    declined: zh ? "不改" : "Kept as is",
    resolved: zh ? `已改到第 ${change.resolvedVersion ?? ""} 版` : `Fixed in v${change.resolvedVersion ?? ""}`,
  }[change.state];
  const fail = (error: unknown) => toast.show(errorText(i18n.t, error), "error");
  return (
    <div className="mi-card">
      <div className="mi-tags">
        <Chip icon={change.state === "pending" ? "clock" : "check"}>{state}</Chip>
        <Chip icon="document">{zh ? `规格书 第 ${change.version} 版` : `Spec v${change.version}`}</Chip>
      </div>
      <div className="mi-q">
        <h3>{zh ? `规格变更请求：${change.title}` : `Change request: ${change.title}`}</h3>
      </div>
      <p className="small" style={{ margin: "6px 0 4px" }}>
        {change.reason}
      </p>
      {change.proposal && (
        <p className="small muted" style={{ margin: "0 0 8px" }}>
          {zh ? `建议：${change.proposal}` : `Suggestion: ${change.proposal}`}
        </p>
      )}
      {change.state === "forwarded" && channelId === change.devChannelId && (
        <p className="small muted">
          {zh ? `${who} 已交给` : `${who} sent it to `}
          <Link to="/org/$orgId/threads/$threadId" params={{ orgId: org.id, threadId: change.sourceThreadId }}>
            {zh ? "写规格书的 agent" : "the spec's author"}
          </Link>
          {zh ? "，新版批准后会发在这个话题里。" : "; the next version will be posted in this topic."}
        </p>
      )}
      {change.state === "declined" && change.note && (
        <p className="small muted">{zh ? `${who} 不改：${change.note}` : `${who} kept it: ${change.note}`}</p>
      )}
      {change.canDecide && !declining && (
        <div className="mi-foot" style={{ gap: 8 }}>
          <Button
            variant="primary"
            icon="check"
            disabled={decide.isPending}
            onClick={() =>
              decide.mutate(
                { forward: true },
                { onSuccess: () => toast.show(zh ? "已交给产品" : "Sent to product"), onError: fail },
              )
            }
          >
            {zh ? "交给产品改" : "Send to product"}
          </Button>
          <Button variant="ghost" disabled={decide.isPending} onClick={() => setDeclining(true)}>
            {zh ? "不改" : "Keep as is"}
          </Button>
        </div>
      )}
      {change.canDecide && declining && (
        <div className="mi-foot" style={{ flexDirection: "column", alignItems: "stretch", gap: 8 }}>
          <Field
            label={zh ? "为什么不改（会发在话题里，开发按现在的版本继续）" : "Why (posted in the topic)"}
            id={`spec-change-note-${change.id}`}
          >
            <Textarea
              id={`spec-change-note-${change.id}`}
              value={note}
              maxLength={1000}
              rows={3}
              onChange={(e) => setNote(e.target.value)}
            />
          </Field>
          <div style={{ display: "flex", gap: 8 }}>
            <Button
              variant="primary"
              disabled={!note.trim() || decide.isPending}
              onClick={() =>
                decide.mutate(
                  { forward: false, note: note.trim() },
                  { onSuccess: () => setDeclining(false), onError: fail },
                )
              }
            >
              {zh ? "不改" : "Keep as is"}
            </Button>
            <Button variant="ghost" disabled={decide.isPending} onClick={() => setDeclining(false)}>
              {zh ? "取消" : "Cancel"}
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}

/**
 * 话题里的交付卡（ADR-038 第 3 步第三部分）：开发 agent 交回的分支、改动文件，和框架跑的项目测试结果
 * （不取 agent 自己说的）。只有所有者能推送并开 PR；同一话题里有更新的交付后，旧卡不能再推。
 */
function DeliveryView({ id, message }: { id: string; message: Message }) {
  const { channelId } = message;
  const { org } = useOrg();
  const card = useDeliveryCard(org.id, channelId, id);
  if (!card.data) {
    if (!card.isPending) {
      const shown = deliveryMessageText(message, message.body);
      return shown === message.body ? null : <pre className="delivery-fallback small">{message.body.slice(shown.length).trim()}</pre>;
    }
    return (
      <div className="mi-card" aria-hidden="true">
        <Skeleton width="55%" height={18} />
      </div>
    );
  }
  return <DeliveryBody card={card.data} message={message} />;
}

/** Only read the task on expansion. The card alone never grants a review action. */
function DeliveryReview({ card, message, number }: { card: DeliveryCard; message: Message; number: number }) {
  const { org } = useOrg();
  const { t, i18n } = useTranslation();
  const actions = useChannelActions();
  const issue = useIssue(org.id, number);
  if (issue.isPending) return <span role="status" className="small muted">{t("common.loading")}</span>;
  if (issue.isError) return <>
    <Alert>{errorText(t, issue.error, i18n.language)}</Alert>
    <Button size="sm" disabled={issue.isFetching} onClick={() => void issue.refetch()}>{t("common.retry")}</Button>
  </>;
  const run = matchedReview(card, message.channelId, issue.data);
  if (!run) return <p className="small muted" role="status">{t("channelMessageTask.reviewChanged")}</p>;
  // A channel Codex revision starts with a new @reply in the original thread.
  // Never send from this button, move a draft across topics, or invoke the generic rework API.
  const agent = actions?.channelAgents.find(a => a.id === card.agentId);
  const prepare = actions?.prepareReviewReply;
  const deliveryMessage = run.requirementReview?.deliveryMessageId;
  const inTopic = message.threadId === card.threadId && !actions?.openThread && (!deliveryMessage || deliveryMessage === message.id);
  const requestChanges = canRequestInThread(run) && inTopic && prepare && agent && agent.canTalk !== false && isLocalCodexOwner(org.role) &&
    message.author.type === "agent" && message.author.id === agent.id
    ? (suggestion?: string) => prepare(message, agent.handle, suggestion) : undefined;
  return <ChannelWorkReview key={card.id} issue={issue.data} run={run} inline={{ requestChanges }} />;
}

function DeliveryBody({ card, message }: { card: DeliveryCard; message: Message }) {
  const { t, i18n } = useTranslation();
  const zh = i18n.language.toLowerCase().startsWith("zh");
  const { org } = useOrg();
  const dir = useDirectory(org.id);
  const toast = useToast();
  const api = useApi();
  const publish = usePublishDelivery(org.id, message.channelId, card.id);
  const [showReview, setShowReview] = useState(false);
  const { work } = card;
  const canReview = org.role === "owner" && reviewableCard(card);
  const shown = deliveryMessageText(message, message.body);
  const receipt = message.body.slice(shown.length).trim();
  const expanded = canReview && showReview;
  const author = dir.anyAgent(card.agentId)?.name;
  const who = card.publishedBy ? (dir.memberById.get(card.publishedBy)?.name ?? (zh ? "所有者" : "the owner")) : "";
  const tests = card.verified === true ? "passedChecks" : card.verified === false ? "failedChecks" : "noChecks";
  const state = {
    open: t(openDeliveryLabel(card)),
    publishing: t("channelMessageTask.pushing"),
    published: t(card.mode === "local_merge" ? "channelMessageTask.merged" : "channelMessageTask.pushed"),
    superseded: t("channelMessageTask.replaced"),
  }[card.state];
  const extra = [
    card.preexistingFailures
      ? zh
        ? `另有 ${card.preexistingFailures} 个测试在改动前就失败，不算这次的`
        : `${card.preexistingFailures} tests already failed before this change`
      : "",
    card.flakyTests
      ? zh
        ? `${card.flakyTests} 个测试第一次失败、重跑通过（不稳定）`
        : `${card.flakyTests} flaky tests passed on retry`
      : "",
  ].filter(Boolean);
  return (
    <section className="mi-card delivery-review">
      <div className="delivery-review__byline small muted">
        {work && <span>#{work.issueNumber} · v{work.revision}</span>}
        {author && <span>{author}</span>}
        <strong data-pending={canReview || undefined}>{state}</strong>
      </div>
      <h3>{work?.title || card.project}</h3>
      <div className="delivery-review__summary small">
        <span data-check={tests}>
          <Icon name={card.verified === true ? "check" : card.verified === false ? "close" : "document"} size={14} />
          {t(`channelMessageTask.${tests}`)}
        </span>
        <span className="muted">{t("channelMessageTask.filesChanged", { count: card.files.length })}</span>
      </div>
      {extra.length > 0 && <p className="small muted">{extra.join(" · ")}</p>}
      <details className="delivery-review__details small">
        <summary>{t("channelMessageTask.deliveryDetails")}</summary>
        {receipt ? <pre dir="auto" tabIndex={0}>{receipt}</pre> : <>
          <p>{card.project} · <code dir="ltr">{card.branch}</code> · <code>{card.head.slice(0, 10)}</code></p>
          {card.verifyCommand && <p>{t("channelMessageTask.checkScope")} <code dir="ltr">{card.verifyCommand}</code></p>}
        </>}
        {(!receipt || card.files.length > 20) && card.files.length > 0 && <ul dir="ltr">
          {card.files.map((file) => <li key={file}><code>{file}</code></li>)}
        </ul>}
        {card.verifyOutput && !receipt.includes(card.verifyOutput) && <pre dir="auto" tabIndex={0}>{card.verifyOutput}</pre>}
      </details>
      {card.state === "published" && (
        <p className="small muted">
          {card.prUrl ? (
            <>
              {zh ? `${who} 已推送并开 PR：` : `${who} pushed and opened `}
              <a href={card.prUrl} target="_blank" rel="noreferrer">
                {card.prUrl}
              </a>
            </>
          ) : card.mode === "local_merge" ? (
            zh ? `${who} 已在本地合入 ${card.base ?? ""}` : `${who} merged it into ${card.base ?? ""} locally`
          ) : card.compareUrl ? (
            <a href={card.compareUrl} target="_blank" rel="noreferrer">
              {zh ? "已推送，PR 没能自动开：手动开 PR" : "Pushed; open the PR by hand"}
            </a>
          ) : zh ? (
            `${who} 已推送`
          ) : (
            `Pushed by ${who}`
          )}
        </p>
      )}
      {work && (
        <div className="delivery-review__actions">
          {canReview && <Button size="sm" variant={expanded ? "ghost" : "default"} aria-expanded={!!expanded}
            onClick={() => setShowReview(!expanded)}>
            {t(expanded ? "channelMessageTask.hideRun" : "channelMessageTask.reviewHere")}
          </Button>}
          <Link className="ac-link small" to="/org/$orgId/issues/$number"
            params={{ orgId: org.id, number: String(work.issueNumber) }}>
            {t("channelBoard.openTask")} #{work.issueNumber}
          </Link>
        </div>
      )}
      {work && expanded && <DeliveryReview card={card} message={message} number={work.issueNumber} />}
      {publishableCard(card) && (
        <div className="delivery-review__actions">
          <DeliveryAction
            orgId={org.id}
            project={card.project}
            branch={card.branch}
            head={card.head}
            plan={() => api.artifacts.deliveryCardPlan(org.id, message.channelId, card.id)}
            variant="primary"
            loading={publish.isPending}
            onConfirm={(confirmation) =>
              publish.mutate(confirmation, {
                onSuccess: (result) => toast.show(t(result.mode === "local_merge" ? "channelMessageTask.merged" : "channelMessageTask.pushed")),
                onError: (error) => toast.show(errorText(i18n.t, error), "error"),
              })
            }
          />
        </div>
      )}
    </section>
  );
}

/**
 * 测试结论（ADR-038 第 3 步第三部分）：逐条验收标准的结论，加框架跑的项目测试结果。
 * 所有者只在全部通过时能验收；不通过可以写说明退回开发。判的那次交付被更新的取代后，结论只读。
 */
function VerdictView({ id, channelId }: { id: string; channelId: string }) {
  const { org } = useOrg();
  const verdict = useVerdict(org.id, channelId, id);
  if (!verdict.data) {
    return verdict.isPending ? (
      <div className="mi-card" aria-hidden="true">
        <Skeleton width="55%" height={18} />
      </div>
    ) : null;
  }
  return <VerdictBody verdict={verdict.data} channelId={channelId} />;
}

function VerdictBody({ verdict, channelId }: { verdict: Verdict; channelId: string }) {
  const { i18n } = useTranslation();
  const zh = i18n.language.toLowerCase().startsWith("zh");
  const { org } = useOrg();
  const dir = useDirectory(org.id);
  const toast = useToast();
  const decide = useDecideVerdict(org.id, channelId, verdict.id);
  const [sending, setSending] = useState(false);
  const [note, setNote] = useState("");
  const who = verdict.decidedBy ? (dir.memberById.get(verdict.decidedBy)?.name ?? (zh ? "所有者" : "the owner")) : "";
  const canAccept = canAcceptReview(verdict);
  const blocker = verdict.state === "pending" && !verdict.stale ? verdict.verificationBlocker : undefined;
  const passedCount = verdict.items.filter((item) => item.pass).length;
  const state = verdict.stale
    ? zh ? "已有更新的交付" : "Replaced by a newer delivery"
    : {
        pending: blocker ? i18n.t("channelMessageTask.waitingForChecks") : verdict.passed ? (zh ? "等所有者验收" : "Waiting for acceptance") : zh ? "没有通过" : "Not passed",
        accepted: zh ? "已验收" : "Accepted",
        sent_back: zh ? "已退回开发" : "Sent back",
        superseded: zh ? "已有更新的结论" : "Replaced by a newer verdict",
      }[verdict.state];
  const tests =
    verdict.verified === true
      ? zh ? "框架测试通过" : "Tests passed"
      : verdict.verified === false
        ? zh ? "框架测试没通过" : "Tests failed"
        : zh ? "框架没跑测试" : "No tests run";
  const fail = (error: unknown) => toast.show(errorText(i18n.t, error), "error");
  return (
    <div className="mi-card">
      <div className="mi-tags">
        <Chip icon={verdict.state === "accepted" ? "check" : verdict.state === "pending" ? "clock" : "document"}>
          {state}
        </Chip>
        <Chip icon={verdict.verified === true ? "check" : verdict.verified === false ? "close" : "document"}>{tests}</Chip>
      </div>
      <div className="mi-q">
        <h3>
          {zh
            ? `测试结论：${verdict.specTitle} 第 ${verdict.specVersion} 版（${passedCount}/${verdict.items.length}）`
            : `Verdict: ${verdict.specTitle} v${verdict.specVersion} (${passedCount}/${verdict.items.length})`}
        </h3>
      </div>
      <ul className="small" style={{ margin: "6px 0 8px", paddingInlineStart: 4, listStyle: "none" }}>
        {verdict.items.map((item) => (
          <li key={item.index}>
            {item.pass ? "✓" : "✗"} {item.index}. {item.criterion}
            {item.note && <span className="muted">——{item.note}</span>}
          </li>
        ))}
      </ul>
      {blocker && <Alert>{i18n.t(`channelMessageTask.verificationBlocker.${blocker}`)}</Alert>}
      {verdict.summary && <p className="small muted">{verdict.summary}</p>}
      <p className="small muted" style={{ margin: "0 0 4px" }}>
        <code>{verdict.branch}</code> · {verdict.head.slice(0, 10)}
        {verdict.verifyCommand && (
          <>
            {" · "}
            <code>{verdict.verifyCommand}</code>
          </>
        )}
      </p>
      {verdict.state === "accepted" && (
        <p className="small muted">
          {zh ? `${who} 已验收，` : `Accepted by ${who}; `}
          <Link to="/org/$orgId/threads/$threadId" params={{ orgId: org.id, threadId: verdict.sourceThreadId }}>
            {zh ? "规格书原话题" : "the spec's topic"}
          </Link>
          {zh ? "已收到「已交付」。推送在交付卡上。" : " was told it shipped. Push from the delivery card."}
        </p>
      )}
      {verdict.state === "sent_back" && (
        <p className="small muted">
          {zh ? `${who} 退回开发` : `Sent back by ${who}`}
          {verdict.note ? `：${verdict.note}` : ""}
        </p>
      )}
      {(canAccept || verdict.canSendBack) && !sending && (
        <div className="mi-foot" style={{ gap: 8 }}>
          {canAccept && (
            <Button
              variant="primary"
              icon="check"
              disabled={decide.isPending}
              onClick={() =>
                decide.mutate(
                  { accept: true },
                  { onSuccess: () => toast.show(zh ? "已验收" : "Accepted"), onError: fail },
                )
              }
            >
              {zh ? "验收" : "Accept"}
            </Button>
          )}
          {verdict.canSendBack && (
            <Button
              variant={canAccept ? "ghost" : "primary"}
              disabled={decide.isPending}
              onClick={() => setSending(true)}
            >
              {zh ? "退回开发" : "Send back to dev"}
            </Button>
          )}
        </div>
      )}
      {verdict.canSendBack && sending && (
        <div className="mi-foot" style={{ flexDirection: "column", alignItems: "stretch", gap: 8 }}>
          <Field
            label={zh ? "补充说明（可不填；没过的条目会自动列出）" : "Note (optional; failed items are listed)"}
            id={`verdict-note-${verdict.id}`}
          >
            <Textarea
              id={`verdict-note-${verdict.id}`}
              value={note}
              maxLength={1000}
              rows={3}
              onChange={(e) => setNote(e.target.value)}
            />
          </Field>
          <div style={{ display: "flex", gap: 8 }}>
            <Button
              variant="primary"
              disabled={decide.isPending}
              onClick={() =>
                decide.mutate(
                  { accept: false, note: note.trim() },
                  { onSuccess: () => setSending(false), onError: fail },
                )
              }
            >
              {zh ? "退回开发" : "Send back"}
            </Button>
            <Button variant="ghost" disabled={decide.isPending} onClick={() => setSending(false)}>
              {zh ? "取消" : "Cancel"}
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}
