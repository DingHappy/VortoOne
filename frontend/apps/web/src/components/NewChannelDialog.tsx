import { keys, type OrgRole, useAgents, useChannels, useRoles } from "@vortoone/client";
import {
  accessInput,
  accessValid,
  canJoinLocalChannel,
  isMainChannelAgent,
  type ChannelAccess,
  type ChannelAccessMode,
} from "@vortoone/client/lib/channel-access";
import { channelTitle, validChannelTitle } from "@vortoone/client/lib/channel-name";
import { useHeldWhile } from "@vortoone/client/lib/hold";
import { can } from "@vortoone/client/lib/permissions";
import { errorText } from "@vortoone/client/lib/errors";
import { rolePicksInSight } from "@vortoone/client/lib/personal-view";
import { isEveryone, sortRoles } from "@vortoone/client/lib/roles";
import { isPersonal, modeKey } from "@vortoone/client/lib/workspace-mode";
import {
  Button,
  Dialog,
  DialogBody,
  DialogFooter,
  Field,
  Input,
  Locked,
  RoleMark,
  Select,
  SettingRow,
  Switch,
  Token,
  TokenList,
} from "@vortoone/ui";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useApi } from "@/api/context";
import { usePersonalView } from "@/hooks/usePersonalView";
import { composes } from "@/lib/keys";
import { CategorySelect } from "./ChannelCategoryDialogs";
import { memberOf, PeoplePicker, type PickKey } from "./MemberPicker";
import { useOrg } from "./org-context";
import { RoleChecklist } from "./roles/RoleChecklist";

const ACCESS_MODES: ChannelAccessMode[] = ["public", "roles", "private"];

/** A team's three words for who sees a channel, the same as a cargo's "Quem vê #canal" says them. */
const TEAM_ACCESS = {
  public: "rolesPage.everyoneName",
  roles: "rolesPage.who.some",
  private: "rolesPage.sees.private",
} as const;

/**
 * "Quem pode entrar": Todos, Só alguns cargos or Só quem for adicionado (ADR 0125), the words a cargo's Canais uses.
 * The second shows the roles picked, each removable, and "Escolher cargos", which ticks them in a dialog of their own
 * (it opens by itself while none is picked). Creating a channel and its details share it. A personal workspace says
 * the open and closed ones plainly ("Everyone here can join", "Only who I add") and offers the cargos only when a
 * role is worth it or it is the channel's (ADR 0158); what each one does is the same.
 */
export function ChannelAccessChoice({
  value,
  onChange,
  idPrefix,
  showError,
}: {
  value: ChannelAccess;
  onChange: (next: ChannelAccess) => void;
  idPrefix: string;
  /** Say that a role is missing (after a try to save). */
  showError?: boolean;
}) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const roles = useRoles(org.id);
  const candidates = sortRoles((roles.data?.roles ?? []).filter((r) => !isEveryone(r)));
  const [choosing, setChoosing] = useState(false);
  const pickedRoles = candidates.filter((r) => value.roleIds.includes(r.id));
  const modes = ACCESS_MODES.filter(
    (mode) => mode !== "roles" || value.mode === "roles" || rolePicksInSight(org, roles.data?.roles ?? []),
  );
  const personal = isPersonal(org);
  const label = (mode: ChannelAccessMode) =>
    !personal
      ? TEAM_ACCESS[mode]
      : mode === "roles"
        ? ("newChannel.roles" as const)
        : modeKey(org, `newChannel.${mode}` as const);
  const desc = (mode: ChannelAccessMode) =>
    mode === "roles"
      ? ("newChannel.rolesDesc" as const)
      : !personal && mode === "private"
        ? ("rolesPage.sees.privateDesc" as const)
        : modeKey(org, `newChannel.${mode}Desc` as const);
  return (
    <div className="channel-access">
      {/* A dropdown, as "Categoria" above it: three cards side by side broke their words in a narrow dialog. */}
      <Field
        label={t("newChannel.visibility")}
        id={`${idPrefix}-vis`}
        hint={{
          name: t("common.about", { label: t("newChannel.visibility") }),
          text: t(desc(value.mode)),
        }}
        labelAside={
          value.mode === "roles" && (
            <button type="button" className="ac-link ac-link--muted small" onClick={() => setChoosing(true)}>
              {pickedRoles.length > 0 ? t("newChannel.rolesChange") : t("newChannel.rolesChoose")}
            </button>
          )
        }
      >
        <Select
          value={value.mode}
          onValueChange={(mode) => {
            onChange({ ...value, mode });
            if (mode === "roles" && value.roleIds.length === 0) setChoosing(true);
          }}
          options={modes.map((mode) => ({
            value: mode,
            label: t(label(mode)),
            description: t(desc(mode)),
          }))}
        />
      </Field>
      {value.mode === "roles" && pickedRoles.length > 0 && (
        <TokenList label={t("newChannel.rolesPick")}>
          {pickedRoles.map((r) => (
            <li key={r.id}>
              <Token
                leading={<RoleMark color={r.color} icon={r.icon} size={18} />}
                removeLabel={t("common.removeName", { name: r.name })}
                onRemove={() => onChange({ ...value, roleIds: value.roleIds.filter((id) => id !== r.id) })}
              >
                {r.name}
              </Token>
            </li>
          ))}
        </TokenList>
      )}
      {value.mode === "roles" && (
        <span className={`small ${showError && !accessValid(value) ? "ac-field__error" : "muted"}`}>
          {showError && !accessValid(value) ? t("newChannel.rolesNeeded") : t("newChannel.rolesLeave")}
        </span>
      )}
      {choosing && (
        <ChannelRolesDialog
          roles={candidates}
          loaded={roles.isSuccess}
          initial={value.roleIds}
          idPrefix={idPrefix}
          onPick={(roleIds) => onChange({ ...value, mode: "roles", roleIds })}
          onClose={() => setChoosing(false)}
        />
      )}
    </div>
  );
}

/** The roles a channel opens to, ticked in a dialog of their own: "Pronto" puts them on the field. */
function ChannelRolesDialog({
  roles,
  loaded,
  initial,
  idPrefix,
  onPick,
  onClose,
}: {
  roles: readonly OrgRole[];
  loaded: boolean;
  initial: readonly string[];
  idPrefix: string;
  onPick: (roleIds: string[]) => void;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const [draft, setDraft] = useState<ReadonlySet<string>>(() => new Set(initial));
  return (
    <Dialog
      open
      onOpenChange={(open) => !open && onClose()}
      title={t("newChannel.rolesPick")}
      description={t("newChannel.rolesDesc")}
      closeLabel={t("common.close")}
      width={440}
    >
      <DialogBody>
        {/* biome-ignore lint/a11y/useSemanticElements: a scroll region, not a fieldset */}
        <div className="people-picker__results" role="region" aria-label={t("newChannel.rolesPick")}>
          {roles.length === 0 && loaded ? (
            <p className="small muted">{t("newChannel.rolesNone")}</p>
          ) : (
            <RoleChecklist
              roles={roles}
              picked={draft}
              idPrefix={`${idPrefix}-pick`}
              onToggle={(id, on) =>
                setDraft((d) => {
                  const next = new Set(d);
                  if (on) next.add(id);
                  else next.delete(id);
                  return next;
                })
              }
            />
          )}
        </div>
        <span className="small muted">{t("newChannel.rolesLeave")}</span>
      </DialogBody>
      <DialogFooter>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
        <Button
          variant="primary"
          onClick={() => {
            onPick([...draft]);
            onClose();
          }}
        >
          {t("newChannel.rolesDone")}
        </Button>
      </DialogFooter>
    </Dialog>
  );
}

/**
 * "Criar canal", in one column: name, topic, sidebar category, who can join, then the initial members (people and
 * agents: search and a list that scrolls in its own box). The footer, with the count and Criar, stays in view. A
 * personal workspace calls it a group conversation, and alone leaves out who can join while it is the default, open to
 * everyone here (ADR 0159): the same channel either way.
 */
export function NewChannelDialog({
  open,
  onOpenChange,
  category = null,
  roleIds,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Opened from a category's +: it starts chosen. */
  category?: string | null;
  /** Opened from a cargo's Canais: it starts limited to these cargos. */
  roleIds?: string[];
}) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const api = useApi();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const channels = useChannels(org.id);
  const { solo } = usePersonalView();
  const [draftName, setDraftName] = useState("");
  const nameComposing = useRef(false);
  const teamChannels = org.teamChannels === true;
  const canAddInitialAgents = teamChannels && org.role === "owner" && org.initialChannelAgents === true;
  const agents = useAgents(org.id, open && canAddInitialAgents).data;
  const mainCanJoin = agents?.some(isMainChannelAgent) === true;
  const peopleOnly = teamChannels && !canAddInitialAgents;
  const name = channelTitle(draftName, teamChannels);
  const [topic, setTopic] = useState("");
  const [access, setAccess] = useState<ChannelAccess>(
    roleIds?.length ? { mode: "roles", roleIds } : { mode: "public", roleIds: [] },
  );
  const [categoryId, setCategoryId] = useState<string | null>(category);
  const [selected, setSelected] = useState<Set<PickKey>>(new Set());
  const [localOnly, setLocalOnly] = useState(false);
  const localOption = teamChannels && org.role === "owner" && org.localModelChannels === true && access.mode === "private";
  const incompatible = [...selected].some((key) => key.startsWith("agent:") &&
    !agents?.some((agent) => key === `agent:${agent.id}` && canJoinLocalChannel(agent)));
  const [touched, setTouched] = useState(false);
  const create = useMutation({
    mutationFn: async () => {
      const initialMembers = [...selected].map(memberOf);
      const channel = await api.chat.createChannel(org.id, {
        name,
        topic: topic.trim() || undefined,
        ...accessInput(access),
        ...(localOnly ? { localOnly: true as const } : {}),
        ...(teamChannels
          ? {
              userIds: initialMembers.flatMap(({ userId }) => userId ? [userId] : []),
              ...(canAddInitialAgents
                ? { agentIds: initialMembers.flatMap(({ agentId }) => agentId ? [agentId] : []) }
                : {}),
            }
          : categoryId ? { categoryId } : {}),
      });
      if (!teamChannels) {
        for (const member of initialMembers) await api.chat.addMember(org.id, channel.id, member);
      }
      return channel;
    },
    onSuccess: async (channel) => {
      await qc.invalidateQueries({ queryKey: keys.channels(org.id) });
      void qc.invalidateQueries({ queryKey: keys.channelCategories(org.id) });
      onOpenChange(false);
      await navigate({ to: "/org/$orgId/c/$channelId", params: { orgId: org.id, channelId: channel.id } });
    },
  });
  // biome-ignore lint/correctness/useExhaustiveDependencies: the cargos it opens with are read once per opening
  useEffect(() => {
    if (!open) return;
    setDraftName("");
    nameComposing.current = false;
    setTopic("");
    setLocalOnly(false);
    setAccess(roleIds?.length ? { mode: "roles", roleIds } : { mode: "public", roleIds: [] });
    setCategoryId(category);
    setSelected(new Set());
    setTouched(false);
    create.reset();
  }, [open, category, create.reset]);
  const taken = useHeldWhile(
    new Set((channels.data ?? []).map((c) => c.name.toLowerCase())),
    create.isPending || create.isSuccess,
  );
  const invalid = !validChannelTitle(name, teamChannels);
  const duplicate = taken.has(name.toLowerCase());

  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title={t(modeKey(org, "newChannel.title"))}
      closeLabel={t("common.close")}
    >
      <form
        style={{ display: "contents" }}
        onSubmit={(e) => {
          e.preventDefault();
          if (nameComposing.current) return;
          setTouched(true);
          if (!invalid && !duplicate && accessValid(access) && (!localOnly || (localOption && !incompatible))) create.mutate();
        }}
      >
        <Locked when={create.isPending}>
          <DialogBody>
            <Field
              label={t("newChannel.name")}
              id="ch-name"
              example={teamChannels ? t("newChannel.titleHelp") : t("newChannel.nameHelp", { name: name || "canal" })}
              error={
                touched || (name && duplicate)
                  ? invalid
                    ? t(teamChannels ? "newChannel.titleInvalid" : "newChannel.nameInvalid")
                    : duplicate
                      ? t(modeKey(org, "newChannel.nameTaken"), { name })
                      : undefined
                  : undefined
              }
            >
              <Input
                value={draftName}
                onChange={(e) => setDraftName(e.target.value)}
                onCompositionStart={() => { nameComposing.current = true; }}
                onCompositionEnd={() => { nameComposing.current = false; }}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !nameComposing.current && composes(e.nativeEvent)) e.preventDefault();
                }}
                placeholder={t(teamChannels ? "newChannel.titlePlaceholder" : modeKey(org, "newChannel.namePlaceholder"))}
                autoFocus
              />
            </Field>
            <Field label={t("newChannel.topic")} id="ch-topic">
              <Input
                value={topic}
                onChange={(e) => setTopic(e.target.value)}
                placeholder={t("newChannel.topicPlaceholder")}
                maxLength={org.teamChannels ? 300 : undefined}
              />
            </Field>
            {!org.teamChannels && <Field
              label={t("channelCategories.category")}
              id="ch-category"
              hint={{
                name: t("common.about", { label: t("channelCategories.category") }),
                text: t("channelCategories.categoryHelp"),
              }}
            >
              <CategorySelect value={categoryId} onChange={setCategoryId} canCreate={can(org, "manage_channels")} />
            </Field>}
            {!localOnly && (org.teamChannels || !(solo && access.mode === "public")) && (
              <ChannelAccessChoice value={access} onChange={setAccess} idPrefix="ch" showError={touched} />
            )}
            {(localOption || localOnly) && (
              <SettingRow
                title={t("newChannel.localModelOnly")}
                htmlFor="ch-local-model"
                status={<span id="ch-local-help">{t(incompatible ? "newChannel.localModelConflict" : "newChannel.localModelHelp")}</span>}
              >
                <Switch
                  id="ch-local-model"
                  aria-describedby="ch-local-help"
                  checked={localOnly}
                  disabled={!localOnly && incompatible}
                  onCheckedChange={setLocalOnly}
                />
              </SettingRow>
            )}
            <PeoplePicker
              label={t(modeKey(org, "newChannel.members"))}
              searchLabel={t(peopleOnly ? "newChannel.membersSearchPeople" : "newChannel.membersSearch")}
              hint={localOnly ? t("newChannel.localModelMembers") : canAddInitialAgents
                ? t(mainCanJoin ? "newChannel.membersMainAssistantHint" : "newChannel.membersAgentsHint")
                : undefined}
              emptyText={(q) => q.trim() ? t("newChannel.membersEmpty", { q: q.trim() }) : t("newChannel.membersNone")}
              selected={selected}
              onChange={setSelected}
              channel
              peopleOnly={peopleOnly}
              localOnly={localOnly}
            />
            {create.isError && <p role="alert" className="ac-field__error">{errorText(t, create.error)}</p>}
          </DialogBody>
        </Locked>
        <DialogFooter bar note={t("newChannel.selected", { count: selected.size })}>
          <Button onClick={() => onOpenChange(false)}>{t("common.cancel")}</Button>
          <Button type="submit" variant="primary" disabled={create.isPending || (localOnly && (!localOption || incompatible))} loading={create.isPending}>
            {name ? t("newChannel.create", { name }) : t(modeKey(org, "newChannel.title"))}
          </Button>
        </DialogFooter>
      </form>
    </Dialog>
  );
}
