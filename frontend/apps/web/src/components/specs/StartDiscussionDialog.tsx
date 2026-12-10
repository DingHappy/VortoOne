import type { DiscussionPlanAgent } from "@vortoone/client";
import { useDiscussionPlan, useStartDiscussion } from "@vortoone/client";
import { discussionChoices } from "@vortoone/client/lib/discussions";
import { errorText } from "@vortoone/client/lib/errors";
import {
  Alert,
  Button,
  CheckboxPill,
  Dialog,
  DialogBody,
  DialogFooter,
  Field,
  Segmented,
  Select,
  Skeleton,
  Textarea,
} from "@vortoone/ui";
import { type FormEvent, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useOrg } from "@/components/org-context";
import { useToast } from "@/lib/toast";

const MAX_QUESTION = 1000;

/**
 * 在话题里发起结构化研讨（ADR-038 第 6 步）：问题默认取话题首条；框架推荐的作者（2～3 位、尽量不同家）、
 * 红队（「评审」角色）和汇总人先填好，可以改；挑刺 1 轮或 2 轮。不能参加的 agent 写明原因。
 */
export function StartDiscussionDialog({
  channelId,
  threadId,
  defaultQuestion,
  onClose,
}: {
  channelId: string;
  threadId: string;
  defaultQuestion: string;
  onClose: () => void;
}) {
  const { t, i18n } = useTranslation();
  const zh = i18n.language.toLowerCase().startsWith("zh");
  const { org } = useOrg();
  const toast = useToast();
  const plan = useDiscussionPlan(org.id, channelId, true);
  const start = useStartDiscussion(org.id, channelId);
  const [question, setQuestion] = useState(defaultQuestion.slice(0, MAX_QUESTION));
  const [authors, setAuthors] = useState<string[]>([]);
  const [critic, setCritic] = useState("");
  const [summarizer, setSummarizer] = useState("");
  const [rounds, setRounds] = useState<"1" | "2">("1");
  const [filled, setFilled] = useState(false);
  useEffect(() => {
    if (!plan.data || filled) return;
    setAuthors(plan.data.authors);
    setCritic(plan.data.critic ?? "");
    setSummarizer(plan.data.summarizer ?? "");
    setFilled(true);
  }, [plan.data, filled]);
  const agents = plan.data?.agents ?? [];
  const unusable = agents.filter((agent) => agent.reason);
  const label = (agent: DiscussionPlanAgent) => `${agent.name} (@${agent.handle}) · ${agent.vendor}`;
  const { authors: usable, critics, summarizers, ready } = discussionChoices(agents, {
    authors,
    critic,
    summarizer,
    question,
  });
  const toggle = (handle: string, on: boolean) =>
    setAuthors((list) => (on ? [...list, handle].slice(0, 3) : list.filter((h) => h !== handle)));
  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    if (!ready) return;
    start.mutate(
      { threadId, question: question.trim(), authors, critic, summarizer, rounds: rounds === "2" ? 2 : 1 },
      {
        onSuccess: () => {
          toast.show(zh ? "研讨已发起，作者在各自写方案" : "Discussion started; the authors are drafting");
          onClose();
        },
      },
    );
  };
  const busy = start.isPending;
  return (
    <Dialog
      open
      title={zh ? "发起结构化研讨" : "Start a structured discussion"}
      onOpenChange={(open) => {
        if (!open && !busy) onClose();
      }}
      closeLabel={zh ? "关闭" : "Close"}
    >
      <form onSubmit={onSubmit}>
        <DialogBody>
          <p className="small muted" style={{ marginTop: 0 }}>
            {zh
              ? "几位作者各自写一份方案（写的时候互相看不到），都交了一起贴出来；红队逐条挑刺；汇总人写决策备忘，保留分歧，最后由你拍板。"
              : "Authors draft independently (they can't see each other's), the drafts are posted together, the red team critiques point by point, and the summarizer writes a memo that keeps disagreements for you to decide."}
          </p>
          <Field label={zh ? "要研讨的问题" : "Question"} id="dsc-question">
            <Textarea
              id="dsc-question"
              value={question}
              maxLength={MAX_QUESTION}
              rows={3}
              onChange={(e) => setQuestion(e.target.value)}
            />
          </Field>
          {plan.isPending && <Skeleton width="70%" height={18} />}
          {plan.error && <Alert tone="danger">{errorText(t, plan.error, i18n.language)}</Alert>}
          {plan.data && (
            <>
              <Field label={zh ? "作者（2～3 位，尽量不同家）" : "Authors (2–3, ideally different vendors)"} id="dsc-authors">
                <div className="row" style={{ gap: 6, flexWrap: "wrap" }} id="dsc-authors">
                  {usable.map((agent) => (
                    <CheckboxPill
                      key={agent.handle}
                      id={`dsc-author-${agent.handle}`}
                      checked={authors.includes(agent.handle)}
                      disabled={!authors.includes(agent.handle) && (authors.length >= 3 || agent.handle === critic)}
                      onCheckedChange={(on) => toggle(agent.handle, on)}
                    >
                      {label(agent)}
                    </CheckboxPill>
                  ))}
                </div>
              </Field>
              <Field label={zh ? "红队（角色是「评审」、能用团队工具）" : "Red team (a reviewer with team tools)"} id="dsc-critic">
                <Select
                  id="dsc-critic"
                  value={critic || "none"}
                  onValueChange={(v) => setCritic(v === "none" ? "" : v)}
                  options={[
                    { value: "none", label: zh ? "选一位" : "Choose" },
                    ...critics.map((a) => ({ value: a.handle, label: label(a) })),
                  ]}
                />
              </Field>
              <Field label={zh ? "汇总人（写决策备忘，能用团队工具）" : "Summarizer (writes the memo, has team tools)"} id="dsc-summarizer">
                <Select
                  id="dsc-summarizer"
                  value={summarizer || "none"}
                  onValueChange={(v) => setSummarizer(v === "none" ? "" : v)}
                  options={[
                    { value: "none", label: zh ? "选一位" : "Choose" },
                    ...summarizers.map((a) => ({ value: a.handle, label: label(a) })),
                  ]}
                />
              </Field>
              <Field label={zh ? "挑刺轮数" : "Critique rounds"} id="dsc-rounds">
                <Segmented
                  label={zh ? "挑刺轮数" : "Critique rounds"}
                  value={rounds}
                  onValueChange={setRounds}
                  options={[
                    { value: "1", label: zh ? "1 轮" : "1 round" },
                    { value: "2", label: zh ? "2 轮（作者回应后再挑一轮）" : "2 rounds (authors respond, then one more)" },
                  ]}
                />
              </Field>
              {plan.data.notes.length > 0 && (
                <Alert tone="neutral">
                  {plan.data.notes.map((note) => (
                    <div key={note}>{note}</div>
                  ))}
                </Alert>
              )}
              {unusable.length > 0 && (
                <div className="small muted">
                  <p style={{ margin: "4px 0" }}>{zh ? "不能参加：" : "Can't take part:"}</p>
                  <ul style={{ margin: 0, paddingInlineStart: 20 }}>
                    {unusable.map((agent) => (
                      <li key={agent.handle}>
                        @{agent.handle}：{agent.reason}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              <p className="small muted" style={{ marginBottom: 0 }}>
                {zh
                  ? `一次研讨最多叫 ${plan.data.maxCalls} 次 agent，用的是各 agent 的订阅额度。`
                  : `At most ${plan.data.maxCalls} agent calls, on each agent's own subscription.`}
              </p>
            </>
          )}
          {start.error && <Alert tone="danger">{errorText(t, start.error, i18n.language)}</Alert>}
        </DialogBody>
        <DialogFooter>
          <Button type="button" disabled={busy} onClick={onClose}>
            {zh ? "取消" : "Cancel"}
          </Button>
          <Button type="submit" variant="primary" loading={busy} disabled={busy || !ready}>
            {zh ? "发起研讨" : "Start"}
          </Button>
        </DialogFooter>
      </form>
    </Dialog>
  );
}
