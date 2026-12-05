import { useAgentMergeRepos, useGitHubRepos, useSetAgentMergeRepos } from "@vortoone/client";
import { isAccount, mergeChoices, repoExists, repoListOf, repoName } from "@vortoone/client/lib/repos";
import {
  Button,
  Checkbox,
  Chip,
  Dialog,
  DialogFooter,
  DialogSearchList,
  HintLine,
  Icon,
  type IconName,
  Locked,
} from "@vortoone/ui";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { LoadingLine } from "@/components/Loading";
import { useOrg } from "@/components/org-context";
import { ChangedTag, useAgentEdit, WasLine } from "./context";

/*
 * Which GitHub repositories the agent may use:
 * under the GitHub row of Ferramentas e acesso, the chips. The list comes from the agent's role and is read only here;
 * where it may merge without asking is chosen in its own dialog.
 */

const entryIcon = (entry: string, first: boolean): IconName => (first ? "pin" : isAccount(entry) ? "members" : "repo");

/** One repository of the list, as a chip. */
function RepoEntry({ entry, first, gone }: { entry: string; first: boolean; gone: boolean }) {
  const { t } = useTranslation();
  const name = repoName(t, entry);
  return (
    <Chip icon={gone ? "alert" : entryIcon(entry, first)} tone={gone ? "waiting" : "neutral"}>
      {gone ? t("repos.gone", { repo: name }) : name}
    </Chip>
  );
}

/** Under the GitHub row, one line: "Em quais repositórios" (the rest behind its ⓘ), the chips, "Mudar". */
export function ReposBlock() {
  const { t } = useTranslation();
  const { org } = useOrg();
  const { g, draft, changeOf, errors } = useAgentEdit();
  const listing = useGitHubRepos(org.id);
  const r = draft.repos;
  if (!r) return <LoadingLine width={180} />;
  const exists = (e: string) => repoExists(listing.data, e);
  const start = r.list.find(exists);
  return (
    <div className="agp-repos">
      <span className="agp-repos__line">
        <span className="agp-repos__label">
          <HintLine
            name={t("common.about", { label: t("repos.label") })}
            hint={
              <>
                <b>{t("repos.realTitle")}</b> {t("repos.realText", g)}
                {r.mode === "all" && ` ${t("repos.allHelp", g)}`}
              </>
            }
          >
            {t("repos.label")}
          </HintLine>
        </span>
        {r.mode === "all" ? (
          <Chip icon="globe">{t("repos.all")}</Chip>
        ) : r.list.length === 0 ? (
          <span className="muted">{t("repos.noneChosen")}</span>
        ) : (
          r.list.map((e, i) => (
            <RepoEntry key={e} entry={e} first={i === 0} gone={!exists(e)} />
          ))
        )}
        {changeOf("repos") && <ChangedTag changeKey="repos" />}
      </span>
      {r.mode === "some" && r.list.length > 1 && start && (
        <span className="small muted agp-repos__start">
          <Icon name="pin" size={14} />
          {t("repos.startsAt", { repo: repoName(t, start) })}
        </span>
      )}
      {errors.repos && (
        <span className="newag__err" role="alert">
          <Icon name="info" size={14} />
          {errors.repos}
        </span>
      )}
      <WasLine changeKey="repos" />
    </div>
  );
}

/**
 * "Pode fazer merge sem perguntar", under the repositories: where the agent merges with no approval card, for its
 * owner or an admin to choose. Saved at once, outside the page's save bar, like "Aprovado sempre": it is a permission
 * on its own, with its own line in the audit.
 */
export function MergeReposBlock() {
  const { t } = useTranslation();
  const { org } = useOrg();
  const { agent, can } = useAgentEdit();
  const merge = useAgentMergeRepos(org.id, agent.id);
  const [picking, setPicking] = useState(false);
  const list = merge.data ?? [];
  // Merging without asking is saved on its own (its own route), by who manages the agent's access.
  const editable = can("levels");
  if (!merge.data || (list.length === 0 && !editable)) return null;
  return (
    <div className="agp-repos">
      <span className="agp-repos__line">
        <span className="agp-repos__label">
          <HintLine name={t("common.about", { label: t("repos.merge.label") })} hint={t("repos.merge.help")}>
            {t("repos.merge.label")}
          </HintLine>
        </span>
        {list.length === 0 ? (
          <span className="muted">{t("repos.none")}</span>
        ) : (
          list.map((repo) => (
            <Chip key={repo} icon="repo">
              {repo}
            </Chip>
          ))
        )}
        {editable && (
          <Button variant="link" onClick={() => setPicking(true)}>
            {list.length === 0 ? t("repos.choose") : t("repos.change")}
          </Button>
        )}
      </span>
      {picking && <MergeRepoDialog chosen={list} onClose={() => setPicking(false)} />}
    </div>
  );
}

function MergeRepoDialog({ chosen, onClose }: { chosen: string[]; onClose: () => void }) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const { agent, g, saved } = useAgentEdit();
  const listing = useGitHubRepos(org.id);
  const save = useSetAgentMergeRepos(org.id, agent.id);
  const [pick, setPick] = useState(chosen);
  const [q, setQ] = useState("");
  const query = q.trim().toLowerCase();
  const shown = mergeChoices(listing.data, saved.repos ? repoListOf(saved.repos) : []).filter(
    (name) => !query || name.toLowerCase().includes(query),
  );
  const id = (s: string) => `merge-repo-${s.replace(/[^a-zA-Z0-9]/g, "-")}`;
  return (
    <Dialog
      open
      onOpenChange={(o) => !o && onClose()}
      title={t("repos.merge.dialogTitle", g)}
      description={t("repos.merge.dialogDesc")}
      closeLabel={t("common.close")}
      className="agp-repodialog"
    >
      {listing.isLoading ? (
        <div className="ac-dialog__body">
          <LoadingLine width={220} />
        </div>
      ) : listing.isError ? (
        <p className="ac-dialog__empty">{t("repos.unavailable")}</p>
      ) : (
        <Locked when={save.isPending}>
          <DialogSearchList
            query={q}
            onQueryChange={setQ}
            searchLabel={t("repos.search")}
            searchPlaceholder={t("repos.search")}
            listLabel={t("repos.merge.label")}
            isEmpty={shown.length === 0}
            emptyText={query ? t("repos.noMatch", { q }) : t("repos.none")}
          >
            {shown.map((name) => (
              <label key={name} htmlFor={id(name)} className="scope-row">
                <Checkbox
                  id={id(name)}
                  checked={pick.includes(name)}
                  onCheckedChange={(on) => setPick((p) => (on ? [...p, name] : p.filter((r) => r !== name)))}
                />
                <Icon name="repo" size={16} />
                <span className="scope-row__text">
                  <b>{name}</b>
                </span>
              </label>
            ))}
          </DialogSearchList>
        </Locked>
      )}
      <DialogFooter bar>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
        <Button variant="primary" loading={save.isPending} onClick={() => save.mutate(pick, { onSuccess: onClose })}>
          {t("common.save")}
        </Button>
      </DialogFooter>
    </Dialog>
  );
}

/** "· 2 repositórios" / "· todos os repositórios" after GitHub's level in Visão geral. */
export function useRepoSuffix() {
  const { t } = useTranslation();
  const { saved } = useAgentEdit();
  const r = saved.repos;
  if (!r) return "";
  return ` · ${r.mode === "all" ? t("repos.allLower") : t("repos.count", { count: r.list.length })}`;
}
