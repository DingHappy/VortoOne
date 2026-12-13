import type {
  Channel,
  TeamAgent,
  TeamBuiltinRole,
  TeamCardKind,
  TeamChannelCard,
  TeamRoleCard,
  TeamRoleId,
} from "@vortoone/client";
import { useResetTeamCard, useSaveTeamCard, useTeamCards } from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import {
  Alert,
  Button,
  Card,
  Checkbox,
  Chip,
  Dialog,
  DialogBody,
  DialogFooter,
  Field,
  Input,
  Select,
  Textarea,
} from "@vortoone/ui";
import { type FormEvent, useState } from "react";
import { useTranslation } from "react-i18next";
import { AgentAvatar, PersonAvatar } from "@/components/AgentAvatar";
import { ErrorState, LoadingCards } from "@/components/Loading";
import { useOrg } from "@/components/org-context";
import { useDirectory } from "@/hooks/useDirectory";

/** 一行要编辑的东西：哪一类、哪个 id、显示的名字。 */
interface Subject {
  kind: TeamCardKind;
  id: string;
  name: string;
}

const isRoleCard = (card: TeamRoleCard | TeamChannelCard | undefined): card is TeamRoleCard =>
  !!card && "role" in card;

function roleTitle(card: TeamRoleCard | undefined, roles: TeamBuiltinRole[], zh: boolean): string {
  if (!card) return "";
  if (card.title) return card.title;
  const builtin = roles.find((r) => r.id === card.role);
  return builtin ? builtin.title : card.role === "custom" ? (zh ? "自定义" : "Custom") : "";
}

/**
 * Equipe › 分工（ADR-038 第 1 步）：每个人、每个 agent 一张角色卡，每个频道一张频道卡。全家看同一张表；
 * agent 在频道里办事时会读到它。只有所有者能改。这不是权限：能做什么仍以授权和确认为准。
 */
export function TeamDuties({ agents, channels }: { agents: TeamAgent[]; channels: Channel[] }) {
  const { t, i18n } = useTranslation();
  const zh = i18n.language.toLowerCase().startsWith("zh");
  const { org } = useOrg();
  const dir = useDirectory(org.id);
  const query = useTeamCards(org.id);
  const [editing, setEditing] = useState<Subject | null>(null);
  if (query.isPending) return <LoadingCards count={2} />;
  if (query.isError || !query.data)
    return <ErrorState error={query.error} onRetry={() => void query.refetch()} />;
  const { roles, cards, editable } = query.data;
  // Who manages all agents changes the team agents' and channels' cards; a person's card is the owner's (ADR-038).
  const edits = (kind: Subject["kind"]) =>
    editable && (query.data.editableKinds ?? ["person", "agent", "channel"]).includes(kind);
  const sep = zh ? "、" : ", ";
  const titleOf = (id: TeamRoleId) => roles.find((r) => r.id === id)?.title ?? id;
  const handoffText = (card: TeamRoleCard) => card.handoff.map(titleOf).join(sep);
  // 交接是双向的（ADR-038）：谁的卡上写了「交给」这个角色，这个角色就会从谁那里接活，也能退回去
  const fromText = (card: TeamRoleCard) => {
    if (!card.role || card.role === "custom") return "";
    const from = new Set<string>();
    for (const other of Object.values(cards)) {
      if (isRoleCard(other) && other !== card && other.handoff.includes(card.role as TeamRoleId)) {
        const title = roleTitle(other, roles, zh);
        if (title) from.add(title);
      }
    }
    return [...from].join(sep);
  };
  // 牵头人显示的名字：人从名册里找，agent 从团队里找
  const nameOf = (subject: string) => {
    const [kind, id] = [subject.slice(0, subject.indexOf(":")), subject.slice(subject.indexOf(":") + 1)];
    if (kind === "agent") return agents.find((a) => a.id === id)?.name ?? "";
    return dir.members.find((m) => m.userId === id)?.name ?? "";
  };
  const people = dir.members.map((m) => ({ subject: `person:${m.userId}`, name: m.name }));
  const agentChoices = agents.map((a) => ({ subject: `agent:${a.id}`, name: a.name }));

  const roleRow = (subject: Subject, face: React.ReactNode) => {
    const card = cards[`${subject.kind}:${subject.id}`];
    const role = isRoleCard(card) ? card : undefined;
    const title = roleTitle(role, roles, zh);
    return (
      <div key={`${subject.kind}:${subject.id}`} className="ac-mediarow ac-mediarow--row team-duties__row">
        <span className="ac-mediarow__face">{face}</span>
        <span className="ac-mediarow__head">
          <b>{subject.name}</b>
          <span className="row" style={{ gap: 6, flexWrap: "wrap" }}>
            {title ? <Chip tone="info">{title}</Chip> : <Chip tone="neutral">{zh ? "未定分工" : "No role yet"}</Chip>}
            {role?.defaulted && title && <Chip tone="neutral">{zh ? "默认" : "Default"}</Chip>}
          </span>
          {role?.duties && <span className="small">{role.duties}</span>}
          {role && role.handoff.length > 0 && (
            <span className="small muted">
              {zh ? "做完交给：" : "Hands off to: "}
              {handoffText(role)}
              {zh ? "（有问题会退回来）" : " (who can send it back)"}
            </span>
          )}
          {role && fromText(role) && (
            <span className="small muted">
              {zh ? "从这些角色接活，可以退回：" : "Receives from (and can send back to): "}
              {fromText(role)}
            </span>
          )}
          {role?.decisions && (
            <span className="small muted">
              {zh ? "请谁拍板：" : "Decisions: "}
              {role.decisions}
            </span>
          )}
          {role?.crossVendor && (
            <span className="small muted">
              {zh ? "换一家：不接同一家模型交付的活" : "Cross-vendor: skips work delivered by the same vendor"}
            </span>
          )}
        </span>
        {edits(subject.kind) && (
          <span className="ac-mediarow__end">
            <Button size="sm" variant="ghost" icon="edit" onClick={() => setEditing(subject)}>
              {zh ? "编辑" : "Edit"}
            </Button>
          </span>
        )}
      </div>
    );
  };

  return (
    <div className="team-duties" style={{ display: "grid", gap: 16 }}>
      <p className="small muted">
        {zh
          ? "每个人、每个 agent 负责什么、做完交给谁、什么事请谁拍板。agent 在频道里办事时会读到这张表和所在频道的说明。这里只是分工，不是权限：推送、合并、对外发送仍要有权限的人点头。"
          : "What each person and agent owns, who they hand off to, and who decides. Agents read this table and the channel card when they work in a channel. It describes roles, not permissions."}
      </p>
      <Card>
        <h2 className="small" style={{ margin: "0 0 8px" }}>
          {zh ? "人" : "People"}
        </h2>
        {dir.members.map((m) =>
          roleRow(
            { kind: "person", id: m.userId, name: m.name },
            <PersonAvatar id={m.userId} name={m.name} size="sm" />,
          ),
        )}
      </Card>
      <Card>
        <h2 className="small" style={{ margin: "0 0 8px" }}>
          Agent
        </h2>
        {agents.map((a) =>
          roleRow({ kind: "agent", id: a.id, name: a.name }, <AgentAvatar agentId={a.id} name={a.name} size="sm" />),
        )}
      </Card>
      <Card>
        <h2 className="small" style={{ margin: "0 0 8px" }}>
          {zh ? "频道" : "Channels"}
        </h2>
        {channels.map((c) => {
          const card = cards[`channel:${c.id}`];
          const channel = card && !isRoleCard(card) ? card : undefined;
          return (
            <div key={c.id} className="ac-mediarow ac-mediarow--row team-duties__row">
              <span className="ac-mediarow__head">
                <b># {c.name}</b>
                {channel?.focus || channel?.lead ? (
                  channel.focus && (
                    <span className="small">
                      {zh ? "侧重：" : "Focus: "}
                      {channel.focus}
                    </span>
                  )
                ) : (
                  <span className="small muted">{zh ? "还没写频道说明" : "No channel card yet"}</span>
                )}
                {channel?.allowed && (
                  <span className="small muted">
                    {zh ? "允许做什么：" : "Allowed: "}
                    {channel.allowed}
                  </span>
                )}
                {channel?.lead && (
                  <span className="small muted">
                    {zh ? "牵头：" : "Lead: "}
                    {nameOf(channel.lead) || (zh ? "已不在家里" : "No longer here")}
                  </span>
                )}
                {channel?.handoffTo && (
                  <span className="small muted">
                    {zh ? "批准的规格书交接到：# " : "Approved specs go to: # "}
                    {channels.find((x) => x.id === channel.handoffTo)?.name ?? (zh ? "已删除的频道" : "a deleted channel")}
                  </span>
                )}
              </span>
              {edits("channel") && (
                <span className="ac-mediarow__end">
                  <Button
                    size="sm"
                    variant="ghost"
                    icon="edit"
                    onClick={() => setEditing({ kind: "channel", id: c.id, name: `# ${c.name}` })}
                  >
                    {zh ? "编辑" : "Edit"}
                  </Button>
                </span>
              )}
            </div>
          );
        })}
      </Card>
      {editing && (
        <CardDialog
          subject={editing}
          roles={roles}
          current={cards[`${editing.kind}:${editing.id}`]}
          leadChoices={[...people, ...agentChoices]}
          channelChoices={channels
            .filter((c) => c.id !== editing.id && !c.localOnly)
            .map((c) => ({ id: c.id, name: `# ${c.name}` }))}
          zh={zh}
          onClose={() => setEditing(null)}
          closeLabel={t("common.close")}
          language={i18n.language}
        />
      )}
    </div>
  );
}

function CardDialog({
  subject,
  roles,
  current,
  leadChoices,
  channelChoices,
  zh,
  onClose,
  closeLabel,
  language,
}: {
  subject: Subject;
  roles: TeamBuiltinRole[];
  current: TeamRoleCard | TeamChannelCard | undefined;
  leadChoices: { subject: string; name: string }[];
  channelChoices: { id: string; name: string }[];
  zh: boolean;
  onClose: () => void;
  closeLabel: string;
  language: string;
}) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const save = useSaveTeamCard(org.id);
  const reset = useResetTeamCard(org.id);
  const channel = subject.kind === "channel";
  const role = isRoleCard(current) ? current : undefined;
  const chan = current && !isRoleCard(current) ? current : undefined;
  const [roleId, setRoleId] = useState<TeamRoleId>((role?.role || "custom") as TeamRoleId);
  const [title, setTitle] = useState(role?.title ?? "");
  const [duties, setDuties] = useState(role?.duties ?? "");
  const [handoff, setHandoff] = useState<TeamRoleId[]>(role?.handoff ?? []);
  const [decisions, setDecisions] = useState(role?.decisions ?? "");
  const [crossVendor, setCrossVendor] = useState(role?.crossVendor ?? false);
  const [focus, setFocus] = useState(chan?.focus ?? "");
  const [allowed, setAllowed] = useState(chan?.allowed ?? "");
  const [lead, setLead] = useState(chan?.lead ?? "");
  const [handoffTo, setHandoffTo] = useState(chan?.handoffTo ?? "");
  const choices = roles.filter((r) => r.id !== "owner" || subject.kind === "person");
  const handoffChoices = roles.filter((r) => r.id !== roleId);
  const pickRole = (next: TeamRoleId) => {
    setRoleId(next);
    const builtin = roles.find((r) => r.id === next);
    if (builtin) {
      setDuties(builtin.duties);
      setHandoff([...builtin.handoff]);
      setDecisions(builtin.decisions);
    }
  };
  const toggle = (id: TeamRoleId) =>
    setHandoff((list) => (list.includes(id) ? list.filter((x) => x !== id) : [...list, id].slice(0, 4)));
  const busy = save.isPending || reset.isPending;
  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    const card = channel
      ? { focus, allowed, lead, handoffTo }
      : { role: roleId, title: roleId === "custom" ? title : "", duties, handoff, decisions, crossVendor };
    save.mutate({ kind: subject.kind, id: subject.id, card }, { onSuccess: onClose });
  };
  const error = save.error ?? reset.error;
  return (
    <Dialog
      open
      title={zh ? `编辑分工 · ${subject.name}` : `Edit role · ${subject.name}`}
      onOpenChange={(open) => {
        if (!open && !busy) onClose();
      }}
      closeLabel={closeLabel}
    >
      <form onSubmit={onSubmit}>
        <DialogBody>
          {channel ? (
            <>
              <Field label={zh ? "侧重：这个频道做什么" : "Focus"} id="team-card-focus">
                <Textarea
                  id="team-card-focus"
                  value={focus}
                  maxLength={400}
                  rows={3}
                  placeholder={zh ? "例如：产品研判，想清楚做什么、为什么做" : "e.g. product discussions"}
                  onChange={(e) => setFocus(e.target.value)}
                />
              </Field>
              <Field label={zh ? "允许做什么" : "Allowed"} id="team-card-allowed">
                <Input
                  id="team-card-allowed"
                  value={allowed}
                  maxLength={200}
                  placeholder={zh ? "例如：只读，可以查公开资料" : "e.g. read-only, may search the web"}
                  onChange={(e) => setAllowed(e.target.value)}
                />
              </Field>
              <Field
                label={zh ? "牵头人：分活、汇总、在频道范围内拍板" : "Lead: assigns, sums up, decides within the channel"}
                id="team-card-lead"
              >
                <Select
                  id="team-card-lead"
                  value={lead || "none"}
                  onValueChange={(v) => setLead(v === "none" ? "" : v)}
                  options={[
                    { value: "none", label: zh ? "不指定" : "None" },
                    ...leadChoices.map((c) => ({ value: c.subject, label: c.name })),
                  ]}
                />
              </Field>
              <Field
                label={zh ? "交接到：这里批准的规格书交给哪个频道去做" : "Hand off to: where approved specs go"}
                id="team-card-handoff-to"
              >
                <Select
                  id="team-card-handoff-to"
                  value={handoffTo || "none"}
                  onValueChange={(v) => setHandoffTo(v === "none" ? "" : v)}
                  options={[
                    { value: "none", label: zh ? "不指定（批准时再选）" : "None (choose when approving)" },
                    ...channelChoices.map((c) => ({ value: c.id, label: c.name })),
                  ]}
                />
              </Field>
            </>
          ) : (
            <>
              <Field label={zh ? "角色" : "Role"} id="team-card-role">
                <Select
                  id="team-card-role"
                  value={roleId}
                  onValueChange={(v) => pickRole(v as TeamRoleId)}
                  options={[
                    ...choices.map((r) => ({ value: r.id, label: r.title })),
                    { value: "custom", label: zh ? "自定义" : "Custom" },
                  ]}
                />
              </Field>
              {roleId === "custom" && (
                <Field label={zh ? "角色名称" : "Role name"} id="team-card-title">
                  <Input id="team-card-title" value={title} maxLength={40} onChange={(e) => setTitle(e.target.value)} />
                </Field>
              )}
              <Field label={zh ? "负责什么" : "Owns"} id="team-card-duties">
                <Textarea
                  id="team-card-duties"
                  value={duties}
                  maxLength={400}
                  rows={3}
                  onChange={(e) => setDuties(e.target.value)}
                />
              </Field>
              <Field label={zh ? "做完交给谁" : "Hands off to"} id="team-card-handoff">
                <div className="row" style={{ gap: 6, flexWrap: "wrap" }} id="team-card-handoff">
                  {handoffChoices.map((r) => (
                    <Button
                      key={r.id}
                      type="button"
                      size="sm"
                      variant={handoff.includes(r.id) ? "primary" : "ghost"}
                      aria-pressed={handoff.includes(r.id)}
                      onClick={() => toggle(r.id)}
                    >
                      {r.title}
                    </Button>
                  ))}
                </div>
              </Field>
              <Field label={zh ? "什么事请谁拍板" : "Who decides"} id="team-card-decisions">
                <Input
                  id="team-card-decisions"
                  value={decisions}
                  maxLength={200}
                  onChange={(e) => setDecisions(e.target.value)}
                />
              </Field>
              {subject.kind === "agent" && (
                <label htmlFor="team-card-cross-vendor" className="scope-row">
                  <Checkbox
                    id="team-card-cross-vendor"
                    checked={crossVendor}
                    onCheckedChange={setCrossVendor}
                  />
                  <span className="scope-row__text small">
                    {zh
                      ? "换一家：交给这个角色时，不挑和交付方同一家模型的席位（适合审查、测试）"
                      : "Cross-vendor: when work goes to this role, skip seats from the same vendor as whoever delivered it (good for review and testing)"}
                  </span>
                </label>
              )}
            </>
          )}
          {error && <Alert tone="danger">{errorText(t, error, language)}</Alert>}
        </DialogBody>
        <DialogFooter>
          {current && !current.defaulted && (
            <Button
              type="button"
              variant="ghost"
              disabled={busy}
              loading={reset.isPending}
              onClick={() => reset.mutate({ kind: subject.kind, id: subject.id }, { onSuccess: onClose })}
            >
              {zh ? "恢复默认" : "Reset"}
            </Button>
          )}
          <Button type="button" disabled={busy} onClick={onClose}>
            {zh ? "取消" : "Cancel"}
          </Button>
          <Button type="submit" variant="primary" loading={save.isPending} disabled={busy}>
            {zh ? "保存" : "Save"}
          </Button>
        </DialogFooter>
      </form>
    </Dialog>
  );
}
