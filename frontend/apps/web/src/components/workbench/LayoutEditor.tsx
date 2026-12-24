import { Alert, Button, Dialog, DialogBody, Icon, type IconName } from "@vortoone/ui";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { PANELS, PRESETS, SCOPES, VIEWS, type PanelId, type WorkspaceLayout } from "./layout";
import { RequestLayout } from "./RequestLayout";

export const PANEL_ICONS: Record<PanelId, IconName> = {
  brief: "document",
  criteria: "checks",
  discussion: "message",
  activity: "clock",
  people: "members",
  channels: "channel",
};

interface Props {
  orgId: string;
  current: WorkspaceLayout;
  startDesign: boolean;
  save: (layout: WorkspaceLayout | null) => boolean;
  close: () => void;
}

export function LayoutEditor({ orgId, current, startDesign, close, save }: Props) {
  const { t } = useTranslation();
  const [draft, update] = useState(current);
  const [failed, setFailed] = useState(false);
  const { panels } = draft;
  function move(index: number, change: number) {
    const next = [...panels];
    next.splice(index + change, 0, ...next.splice(index, 1));
    update({ ...draft, panels: next });
  }
  function submit(value: WorkspaceLayout | null) {
    if (save(value)) close();
    else setFailed(true);
  }
  const [design, setDesign] = useState(startDesign);
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) close();
      }}
      width={524}
      title={t("workbench.board.customize")}
      closeLabel={t("common.close")}
      actions={
        design ? undefined : (
          <>
            <Button variant="ghost" onClick={() => submit(null)}>
              {t("workbench.board.restore")}
            </Button>
            <Button variant="primary" disabled={!draft.title.trim()} onClick={() => submit(draft)}>
              {t("workbench.board.save")}
            </Button>
          </>
        )
      }
    >
      <DialogBody>
        <div className="task-editor">
          <div className="task-tabs">
            <button type="button" aria-pressed={!design} onClick={() => setDesign(false)}>
              <Icon name="layers" />
              {t("workbench.board.arrange")}
            </button>
            <button type="button" aria-pressed={design} onClick={() => setDesign(true)}>
              <Icon name="agent" />
              {t("workbench.board.design")}
            </button>
          </div>
          <div hidden={!design}>
            <RequestLayout orgId={orgId} />
          </div>
          {!design && (
            <>
              <label>
                {t("workbench.board.name")}
                <input
                  maxLength={32}
                  value={draft.title}
                  onChange={(e) => update({ ...draft, title: e.target.value })}
                />
              </label>
              <label>
                {t("workbench.board.form")}
                <select
                  value={draft.view ?? "split"}
                  onChange={(e) => update({ ...draft, view: e.target.value as WorkspaceLayout["view"] })}
                >
                  {VIEWS.map((view) => (
                    <option key={view} value={view}>
                      {t(`workbench.board.${view}`)}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                {t("workbench.board.scope")}
                <select
                  value={draft.scope}
                  onChange={(e) => update({ ...draft, scope: e.target.value as WorkspaceLayout["scope"] })}
                >
                  {SCOPES.map((scope) => (
                    <option key={scope} value={scope}>
                      {t(`workbench.board.${scope}`)}
                    </option>
                  ))}
                </select>
              </label>
              <div className="task-templates">
                {SCOPES.map((scope) => (
                  <Button
                    key={scope}
                    size="sm"
                    onClick={() =>
                      update({
                        version: 1,
                        title: t(`workbench.board.preset.${scope}`),
                        scope,
                        view: scope === "team" ? "kanban" : "split",
                        panels: PRESETS[scope],
                      })
                    }
                  >
                    {t(`workbench.board.preset.${scope}`)}
                  </Button>
                ))}
              </div>
              <div>
                {[...panels, ...PANELS.filter((id) => !panels.includes(id))].map((id, i) => {
                  const active = i < panels.length;
                  const title = t(`workbench.board.${id}`);
                  return (
                    <div key={id} className="task-choice" data-active={active}>
                      <Icon name={PANEL_ICONS[id]} size={16} />
                      <span>{title}</span>
                      {active && (
                        <>
                          <Button
                            variant="ghost"
                            size="sm"
                            iconOnly
                            icon="arrowUp"
                            disabled={i === 0}
                            aria-label={t("workbench.board.up", { title })}
                            onClick={() => move(i, -1)}
                          />
                          <Button
                            variant="ghost"
                            size="sm"
                            iconOnly
                            icon="arrowDown"
                            disabled={i === panels.length - 1}
                            aria-label={t("workbench.board.down", { title })}
                            onClick={() => move(i, 1)}
                          />
                        </>
                      )}
                      <Button
                        variant="ghost"
                        size="sm"
                        iconOnly
                        icon={active ? "dash" : "plus"}
                        disabled={active && panels.length === 1}
                        aria-label={t(active ? "workbench.board.remove" : "workbench.board.add", { title })}
                        onClick={() =>
                          update({ ...draft, panels: active ? panels.filter((p) => p !== id) : [...panels, id] })
                        }
                      />
                    </div>
                  );
                })}
              </div>
              <small>{t("workbench.board.local")}</small>
              {failed && <Alert tone="danger">{t("workbench.board.saveError")}</Alert>}
            </>
          )}
        </div>
      </DialogBody>
    </Dialog>
  );
}
