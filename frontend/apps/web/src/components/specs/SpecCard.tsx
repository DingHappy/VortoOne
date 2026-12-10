import type { Message, SpecCard as SpecCardData } from "@vortoone/client";
import { useChannels, useDecideSpec, useSpecCard } from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import { formatTime } from "@vortoone/client/lib/format";
import { Button, Chip, Field, Select, Skeleton, Textarea } from "@vortoone/ui";
import { Link } from "@tanstack/react-router";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useOrg } from "@/components/org-context";
import { useDirectory } from "@/hooks/useDirectory";
import { useToast } from "@/lib/toast";
import "@/components/missions/missions.css";

/** `meta.specCard` on the message: which card and whether it is the approval or the hand-off. */
export function specCardRef(meta: Message["meta"]): { kind: "review" | "handoff"; id: string } | null {
  const ref = meta?.specCard;
  if (!ref || typeof ref !== "object") return null;
  const { kind, id } = ref as { kind?: unknown; id?: unknown };
  if ((kind !== "review" && kind !== "handoff") || typeof id !== "string" || !id) return null;
  return { kind, id };
}

/**
 * 规格书的批准卡与交接卡（ADR-038 第 3 步）。批准卡在产品频道：所有者选目标频道批准，或写理由退回；
 * 交接卡在目标频道：这一版的验收标准，和回到原话题的链接。
 */
export function SpecCardView({ message }: { message: Message }) {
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
  const targets = (channels.data ?? []).filter((c) => c.id !== channelId);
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
          {zh ? `${who} ${when} 批准。规格有问题，到` : `Approved by ${who} ${when}. Questions about the spec go to `}
          <Link to="/org/$orgId/threads/$threadId" params={{ orgId: org.id, threadId: card.sourceThreadId }}>
            {zh ? "原话题" : "the original topic"}
          </Link>
          {zh ? "提出来。" : "."}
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
              value={target || "none"}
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
            disabled={!target || decide.isPending}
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
