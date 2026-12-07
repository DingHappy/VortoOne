import { isAccount, repoName } from "@vortoone/client/lib/repos";
import {
  Chip,
  HintLine,
  Icon,
  type IconName,
} from "@vortoone/ui";
import { useTranslation } from "react-i18next";
import { LoadingLine } from "@/components/Loading";
import { ChangedTag, useAgentEdit, WasLine } from "./context";

/*
 * Which GitHub repositories the agent may use:
 * under the GitHub row of Ferramentas e acesso, the chips. The list comes from the agent's role and is read only here.
 */

const entryIcon = (entry: string, first: boolean): IconName => (first ? "pin" : isAccount(entry) ? "members" : "repo");

/** One repository of the list, as a chip. */
function RepoEntry({ entry, first }: { entry: string; first: boolean }) {
  const { t } = useTranslation();
  return <Chip icon={entryIcon(entry, first)}>{repoName(t, entry)}</Chip>;
}

/** Under the GitHub row, one line: "Em quais repositórios" (the rest behind its ⓘ), the chips, "Mudar". */
export function ReposBlock() {
  const { t } = useTranslation();
  const { g, draft, changeOf, errors } = useAgentEdit();
  const r = draft.repos;
  if (!r) return <LoadingLine width={180} />;
  const start = r.list[0];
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
            <RepoEntry key={e} entry={e} first={i === 0} />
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

/** "· 2 repositórios" / "· todos os repositórios" after GitHub's level in Visão geral. */
export function useRepoSuffix() {
  const { t } = useTranslation();
  const { saved } = useAgentEdit();
  const r = saved.repos;
  if (!r) return "";
  return ` · ${r.mode === "all" ? t("repos.allLower") : t("repos.count", { count: r.list.length })}`;
}
