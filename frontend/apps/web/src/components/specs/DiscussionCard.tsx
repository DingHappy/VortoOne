import type { Discussion, DiscussionState } from "@vortoone/client";
import { useDiscussion, useDiscussionAction } from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import { formatTime } from "@vortoone/client/lib/format";
import { Button, Chip, Field, Skeleton, Textarea } from "@vortoone/ui";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useOrg } from "@/components/org-context";
import { useDirectory } from "@/hooks/useDirectory";
import { useToast } from "@/lib/toast";
import "@/components/missions/missions.css";

const OPEN: DiscussionState[] = ["drafting", "critiquing", "responding", "summarizing"];

function stateLabel(state: DiscussionState, zh: boolean, round: number, rounds: number): string {
  const lap = rounds > 1 ? (zh ? `（第 ${round}/${rounds} 轮）` : ` (round ${round}/${rounds})`) : "";
  return {
    drafting: zh ? "作者各自写方案" : "Authors drafting",
    critiquing: (zh ? "红队挑刺" : "Red team reviewing") + lap,
    responding: (zh ? "作者回应" : "Authors responding") + lap,
    summarizing: zh ? "汇总决策备忘" : "Writing the memo",
    deciding: zh ? "等拍板" : "Waiting for a decision",
    decided: zh ? "已拍板" : "Decided",
    stopped: zh ? "已停止" : "Stopped",
    failed: zh ? "停下了" : "Stopped early",
  }[state];
}

/**
 * 结构化研讨（ADR-038 第 6 步）。研讨卡（`kind = "discussion"`）显示进度和谁交了方案，发起人和所有者能停；
 * 拍板卡（`kind = "memo"`）列出备忘里的选项，拍板人选一个（可附一句话）或写理由退回。
 */
export function DiscussionCardView({ id, channelId, memo }: { id: string; channelId: string; memo: boolean }) {
  const { org } = useOrg();
  const discussion = useDiscussion(org.id, channelId, id);
  if (!discussion.data) {
    return discussion.isPending ? (
      <div className="mi-card" aria-hidden="true">
        <Skeleton width="55%" height={18} />
      </div>
    ) : null;
  }
  return memo ? (
    <DecisionBody discussion={discussion.data} channelId={channelId} />
  ) : (
    <ProgressBody discussion={discussion.data} channelId={channelId} />
  );
}

function ProgressBody({ discussion, channelId }: { discussion: Discussion; channelId: string }) {
  const { i18n } = useTranslation();
  const zh = i18n.language.toLowerCase().startsWith("zh");
  const { org } = useOrg();
  const toast = useToast();
  const act = useDiscussionAction(org.id, channelId, discussion.id);
  const [confirming, setConfirming] = useState(false);
  const open = OPEN.includes(discussion.state);
  const authorState = (state: Discussion["authors"][number]["state"]) =>
    ({
      waiting: zh ? "在写" : "writing",
      running: zh ? "在写" : "writing",
      done: zh ? "交了" : "done",
      failed: zh ? "没交" : "missing",
    })[state];
  return (
    <div className="mi-card">
      <div className="mi-tags">
        <Chip icon={open ? "clock" : discussion.state === "decided" ? "check" : "document"}>
          {stateLabel(discussion.state, zh, discussion.round, discussion.rounds)}
        </Chip>
        <Chip icon="thread">{zh ? "结构化研讨" : "Structured discussion"}</Chip>
      </div>
      <div className="mi-q">
        <h3>{discussion.question}</h3>
      </div>
      <ul className="small" style={{ margin: "6px 0 8px", paddingInlineStart: 20 }}>
        {discussion.authors.map((author, index) => (
          <li key={author.handle}>
            {zh ? `方案 ${index + 1}` : `Draft ${index + 1}`} · @{author.handle} · {authorState(author.state)}
            {author.state === "failed" && author.error ? (zh ? `（${author.error}）` : ` (${author.error})`) : ""}
          </li>
        ))}
      </ul>
      <p className="small muted" style={{ margin: "0 0 4px" }}>
        {zh
          ? `红队 @${discussion.critic}，挑刺 ${discussion.rounds} 轮；汇总 @${discussion.summarizer}。已叫 agent ${discussion.calls}/${discussion.maxCalls} 次。`
          : `Red team @${discussion.critic}, ${discussion.rounds} round(s); memo by @${discussion.summarizer}. Agent calls ${discussion.calls}/${discussion.maxCalls}.`}
      </p>
      {discussion.state === "drafting" && (
        <p className="small muted" style={{ margin: "0 0 4px" }}>
          {zh
            ? "方案都交了才一起贴出来，写的时候互相看不到。"
            : "Drafts are posted together once all are in, so authors can't see each other's."}
        </p>
      )}
      {(discussion.state === "failed" || discussion.state === "stopped") && discussion.reason && (
        <p className="small muted" style={{ margin: "0 0 4px" }}>
          {discussion.reason}
        </p>
      )}
      {discussion.state === "deciding" && (
        <p className="small muted" style={{ margin: "0 0 4px" }}>
          {zh ? "决策备忘写好了，在下面的拍板卡上拍板。" : "The memo is ready; decide on the card below."}
        </p>
      )}
      {discussion.canStop && (
        <div className="mi-foot" style={{ gap: 8 }}>
          {confirming ? (
            <>
              <span className="small">
                {zh ? "停止后还在做的那一步做完也不会再贴出来。" : "Whatever is still running won't be posted."}
              </span>
              <Button
                variant="danger"
                size="sm"
                disabled={act.isPending}
                onClick={() =>
                  act.mutate(
                    { kind: "stop" },
                    {
                      onSuccess: () => setConfirming(false),
                      onError: (error) => toast.show(errorText(i18n.t, error), "error"),
                    },
                  )
                }
              >
                {zh ? "停止研讨" : "Stop"}
              </Button>
              <Button variant="ghost" size="sm" disabled={act.isPending} onClick={() => setConfirming(false)}>
                {zh ? "取消" : "Cancel"}
              </Button>
            </>
          ) : (
            <Button variant="ghost" size="sm" onClick={() => setConfirming(true)}>
              {zh ? "停止研讨" : "Stop discussion"}
            </Button>
          )}
        </div>
      )}
    </div>
  );
}

function DecisionBody({ discussion, channelId }: { discussion: Discussion; channelId: string }) {
  const { i18n } = useTranslation();
  const zh = i18n.language.toLowerCase().startsWith("zh");
  const { org } = useOrg();
  const dir = useDirectory(org.id);
  const toast = useToast();
  const act = useDiscussionAction(org.id, channelId, discussion.id);
  const memo = discussion.memo;
  const [choice, setChoice] = useState<number | null>(memo?.recommend ?? null);
  const [note, setNote] = useState("");
  const [sendingBack, setSendingBack] = useState(false);
  const [reason, setReason] = useState("");
  const fail = (error: unknown) => toast.show(errorText(i18n.t, error), "error");
  if (!memo) {
    return (
      <div className="mi-card">
        <div className="mi-tags">
          <Chip icon="clock">{stateLabel(discussion.state, zh, discussion.round, discussion.rounds)}</Chip>
        </div>
        <p className="small muted">{zh ? "备忘在重写。" : "The memo is being rewritten."}</p>
      </div>
    );
  }
  const who = discussion.decidedBy ? (dir.memberById.get(discussion.decidedBy)?.name ?? "") : "";
  const when = discussion.decidedAt ? formatTime(i18n.language, discussion.decidedAt) : "";
  const decided = discussion.state === "decided";
  const rewriting = discussion.state === "summarizing";
  const draftName = (number: number) => {
    const handle = discussion.authors[number - 1]?.handle;
    return zh ? `方案 ${number}${handle ? `（@${handle}）` : ""}` : `draft ${number}${handle ? ` (@${handle})` : ""}`;
  };
  return (
    <div className="mi-card">
      <div className="mi-tags">
        <Chip icon={decided ? "check" : "clock"}>
          {zh ? "决策备忘 · " : "Decision memo · "}
          {stateLabel(discussion.state, zh, discussion.round, discussion.rounds)}
        </Chip>
      </div>
      <div className="mi-q">
        <h3>{discussion.question}</h3>
      </div>
      <div role={discussion.canDecide ? "radiogroup" : undefined} aria-label={zh ? "选项" : "Options"}>
        {memo.options.map((option, index) => {
          const number = index + 1;
          const picked = decided ? discussion.choice === number : choice === number;
          return (
            <div
              key={number}
              className="mi-finding"
              style={{
                border: "1px solid var(--line)",
                borderRadius: "var(--radius-md)",
                padding: "8px 10px",
                margin: "6px 0",
                background: picked ? "var(--sunken)" : undefined,
              }}
            >
              <div className="mi-finding__tx">
                <p style={{ margin: 0 }}>
                  <b>
                    {zh ? `选项 ${number}：` : `Option ${number}: `}
                    {option.title}
                  </b>
                  {memo.recommend === number && (
                    <span className="small muted">{zh ? " · 汇总人建议" : " · suggested"}</span>
                  )}
                  {decided && discussion.choice === number && (
                    <span className="small">{zh ? " · 已选" : " · chosen"}</span>
                  )}
                </p>
                <p className="small" style={{ margin: "4px 0" }}>
                  {option.summary}
                </p>
                {option.pros && <p className="small muted" style={{ margin: "2px 0" }}>{(zh ? "好处：" : "Pros: ") + option.pros}</p>}
                {option.cons && (
                  <p className="small muted" style={{ margin: "2px 0" }}>{(zh ? "代价和风险：" : "Cons: ") + option.cons}</p>
                )}
                <p className="small muted" style={{ margin: "2px 0" }}>
                  {(zh ? "出自：" : "From: ") + option.sources.map(draftName).join(zh ? "、" : ", ")}
                </p>
                {discussion.canDecide && !sendingBack && (
                  <Button
                    size="sm"
                    variant={picked ? "primary" : "ghost"}
                    role="radio"
                    aria-checked={picked}
                    onClick={() => setChoice(number)}
                  >
                    {picked ? (zh ? "已选这个" : "Selected") : zh ? "选这个" : "Choose"}
                  </Button>
                )}
              </div>
            </div>
          );
        })}
      </div>
      {memo.disagreements && (
        <p className="small" style={{ margin: "6px 0 2px" }}>
          {(zh ? "没谈拢：" : "Unresolved: ") + memo.disagreements}
        </p>
      )}
      {memo.questions && memo.questions.length > 0 && (
        <>
          <p className="small" style={{ margin: "6px 0 2px" }}>
            {zh ? "需要拍板的问题" : "Questions to decide"}
          </p>
          <ul className="small" style={{ margin: "0 0 6px", paddingInlineStart: 20 }}>
            {memo.questions.map((question, index) => (
              <li key={index}>{question}</li>
            ))}
          </ul>
        </>
      )}
      {memo.recommend && memo.recommend_reason && (
        <p className="small muted" style={{ margin: "2px 0 6px" }}>
          {zh
            ? `汇总人建议选项 ${memo.recommend}（只是建议）：${memo.recommend_reason}`
            : `Suggested option ${memo.recommend} (only a suggestion): ${memo.recommend_reason}`}
        </p>
      )}
      <p className="small muted" style={{ margin: "2px 0 6px" }}>
        {zh ? "全文存在 Wiki「决策备忘」文件夹。" : "The full memo is in the Wiki folder 决策备忘."}
      </p>
      {decided && (
        <p className="small muted">
          {zh
            ? `${who} ${when} 拍板${discussion.note ? `：${discussion.note}` : "。"}已请产品 agent 照这个选项写规格书。`
            : `Decided by ${who} ${when}${discussion.note ? `: ${discussion.note}` : "."} The product agent was asked to write the spec.`}
        </p>
      )}
      {rewriting && (
        <p className="small muted">
          {zh ? `已退回，汇总人在重写：${discussion.note ?? ""}` : `Sent back, being rewritten: ${discussion.note ?? ""}`}
        </p>
      )}
      {(discussion.state === "stopped" || discussion.state === "failed") && discussion.reason && (
        <p className="small muted">{discussion.reason}</p>
      )}
      {discussion.canDecide && !sendingBack && (
        <div className="mi-foot" style={{ flexDirection: "column", alignItems: "stretch", gap: 8 }}>
          <Field label={zh ? "附一句话（可选，会发在话题里）" : "Note (optional, posted in the topic)"} id={`dsc-note-${discussion.id}`}>
            <Textarea
              id={`dsc-note-${discussion.id}`}
              value={note}
              maxLength={1000}
              rows={2}
              onChange={(e) => setNote(e.target.value)}
            />
          </Field>
          <div style={{ display: "flex", gap: 8 }}>
            <Button
              variant="primary"
              icon="check"
              disabled={choice === null || act.isPending}
              onClick={() =>
                choice !== null &&
                act.mutate(
                  { kind: "decide", option: choice, note: note.trim() },
                  {
                    onSuccess: () => toast.show(zh ? "已拍板，产品 agent 会写规格书" : "Decided; the product agent will write the spec"),
                    onError: fail,
                  },
                )
              }
            >
              {zh ? "拍板" : "Decide"}
            </Button>
            <Button variant="ghost" disabled={act.isPending} onClick={() => setSendingBack(true)}>
              {zh ? "退回重写" : "Send back"}
            </Button>
          </div>
        </div>
      )}
      {discussion.canDecide && sendingBack && (
        <div className="mi-foot" style={{ flexDirection: "column", alignItems: "stretch", gap: 8 }}>
          <Field label={zh ? "退回的理由（汇总人照着重写）" : "Why (the summarizer rewrites from it)"} id={`dsc-back-${discussion.id}`}>
            <Textarea
              id={`dsc-back-${discussion.id}`}
              value={reason}
              maxLength={1000}
              rows={3}
              onChange={(e) => setReason(e.target.value)}
            />
          </Field>
          <div style={{ display: "flex", gap: 8 }}>
            <Button
              variant="primary"
              disabled={!reason.trim() || act.isPending}
              onClick={() =>
                act.mutate(
                  { kind: "sendBack", note: reason.trim() },
                  { onSuccess: () => setSendingBack(false), onError: fail },
                )
              }
            >
              {zh ? "退回" : "Send back"}
            </Button>
            <Button variant="ghost" disabled={act.isPending} onClick={() => setSendingBack(false)}>
              {zh ? "取消" : "Cancel"}
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}
