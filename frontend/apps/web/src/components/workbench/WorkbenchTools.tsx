import { Button, Dialog, DialogBody, Icon } from "@vortoone/ui";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { toolIcon, toolStatusKey } from "./tool-meta";
import { useWorkbench } from "./WorkbenchProvider";

export function WorkbenchTools() {
  const { t } = useTranslation();
  const { toolsByHost, client, refreshTools } = useWorkbench();
  const tools = toolsByHost[client.defaultHost];
  const ready = tools.filter((tool) => toolStatusKey(tool) === "workbench.tabs.toolReady");
  const [open, setOpen] = useState(false);
  const [checking, setChecking] = useState(false);
  const check = async () => {
    setChecking(true);
    try { await refreshTools(); } finally { setChecking(false); }
  };

  return (
    <>
      <button className="wb-tools-link" type="button" onClick={() => setOpen(true)}>
        <Icon name="plug" size={16} />
        <span>{t("workbench.launchpad.toolsStripTitle")}</span>
        {tools.length > 0 && <small>{t("workbench.launchpad.readyCount", { count: ready.length })}</small>}
        <Icon name="chevronRight" size={14} />
      </button>
      <Dialog open={open} onOpenChange={setOpen} title={t("workbench.launchpad.toolsStripTitle")}
        closeLabel={t("workbench.newDesk.cancel")} width={500}
        actions={<Button size="sm" variant="ghost" icon="refresh" loading={checking}
          onClick={() => void check()}>{t("workbench.launchpad.rescan")}</Button>}>
        <DialogBody>
          {tools.length === 0 && <p role="status">{t("workbench.launchpad.noTools")}</p>}
          {tools.some((tool) => tool.status === "shell_disabled") && (
            <p className="wb-tools__note">{t("workbench.launchpad.shellHint")}</p>
          )}
          {tools.some((tool) => toolStatusKey(tool) === "workbench.tabs.toolSetup") && (
            <p className="wb-tools__note">{t("workbench.launchpad.modelHint")}</p>
          )}
          <div className="wb-tools">
            {[...ready, ...tools.filter((tool) => !ready.includes(tool))].map((tool) => (
              <div key={tool.tool_id} title={!tool.policyAllowed ? tool.policyReason : undefined}>
                <Icon name={toolIcon(tool.tool_id)} size={16} />
                <span>{tool.name}</span>
                <span data-ready={ready.includes(tool)}>{t(toolStatusKey(tool))}</span>
              </div>
            ))}
          </div>
        </DialogBody>
      </Dialog>
    </>
  );
}
