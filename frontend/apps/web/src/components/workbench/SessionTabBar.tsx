import type {
  WorkbenchCustomTool,
  WorkbenchCustomToolProtocol,
  WorkbenchDesk,
  WorkbenchToolInfo,
} from "@vortoone/client";
import {
  Alert,
  Button,
  Checkbox,
  Chip,
  Dialog,
  DialogBody,
  DialogFooter,
  Field,
  Icon,
  Input,
  Popover,
  Select,
} from "@vortoone/ui";
import { type FormEvent, useCallback, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { toolIcon, toolStatusKey } from "./tool-meta";
import { useWorkbench } from "./WorkbenchProvider";

export type WorkbenchTabId = string | "diff" | "files";

export interface SessionTabBarProps {
  desk: WorkbenchDesk;
  tools: WorkbenchToolInfo[];
  primaryTab: WorkbenchTabId | null;
  secondaryTab: WorkbenchTabId | null;
  splitMode: boolean;
  drawerOpen: boolean;
  showFilesTab?: boolean;
  showDiffTab?: boolean;
  openAnnotationCount: number;
  changedFileCount: number;
  onSelectPrimary: (tab: WorkbenchTabId) => void;
  onSelectSecondary: (tab: WorkbenchTabId) => void;
  onToggleSplit: () => void;
  onToggleDrawer: () => void;
  onOpenCompare?: () => void;
  onOpenFiles?: () => Promise<void>;
  onOpenFanout?: () => void;
  onAddTool: (toolId: string, createWorktree: boolean, coordinator?: boolean) => Promise<void>;
  onCloseSession: (sessionId: string) => Promise<void>;
}

export function SessionTabBar({
  desk,
  tools,
  primaryTab,
  secondaryTab,
  splitMode,
  drawerOpen,
  showFilesTab = false,
  showDiffTab = desk.kind === "code" && desk.execution_host === "local_sidecar",
  openAnnotationCount,
  changedFileCount,
  onSelectPrimary,
  onSelectSecondary,
  onToggleSplit,
  onToggleDrawer,
  onOpenCompare,
  onOpenFiles,
  onOpenFanout,
  onAddTool,
  onCloseSession,
}: SessionTabBarProps) {
  const { t, i18n } = useTranslation();
  const { client, canEditPolicy, refreshTools } = useWorkbench();
  const sessions = desk.sessions ?? [];
  const [pickerOpen, setPickerOpen] = useState(false);
  const [createWorktree, setCreateWorktree] = useState(desk.kind === "code");
  const [adding, setAdding] = useState(false);
  const [coordinator, setCoordinator] = useState(false);
  const canCoordinate = client.localAvailable && desk.kind === "code" && desk.execution_host === "local_sidecar" && !!desk.repo_root;

  // Custom multi-platform CLI/ACP engine dialog state
  const [customOpen, setCustomOpen] = useState(false);
  const [customTools, setCustomTools] = useState<WorkbenchCustomTool[]>([]);
  const [ctId, setCtId] = useState("");
  const [ctName, setCtName] = useState("");
  const [ctVendor, setCtVendor] = useState("Custom");
  const [ctProto, setCtProto] = useState<WorkbenchCustomToolProtocol>("acp");
  const [ctBinary, setCtBinary] = useState("");
  const [ctArgs, setCtArgs] = useState("");
  const [ctPromptFlag, setCtPromptFlag] = useState("-p");
  const [ctSaving, setCtSaving] = useState(false);
  const [ctErr, setCtErr] = useState<string | null>(null);

  const aiTools = useMemo(() => {
    const list = tools.filter((x) => x.tool_kind === "agent_cli");
    return [...list].sort((a, b) => {
      const score = (item: WorkbenchToolInfo) =>
        item.policyAllowed && item.status === "ready" ? 0 : item.policyAllowed ? 1 : 2;
      return score(a) - score(b);
    });
  }, [tools]);
  const utilityTools = tools.filter((x) => x.tool_kind !== "agent_cli");
  const isZh = i18n.language.startsWith("zh");

  const loadCustomTools = useCallback(async () => {
    try {
      const res = await client.listCustomTools();
      setCustomTools(res.tools ?? []);
    } catch {
      setCustomTools([]);
    }
  }, [client]);

  const openCustomDialog = () => {
    setPickerOpen(false);
    setCtErr(null);
    setCustomOpen(true);
    void loadCustomTools();
  };

  const handleSaveCustomTool = async (e: FormEvent) => {
    e.preventDefault();
    setCtSaving(true);
    setCtErr(null);
    try {
      const extraArgs = ctArgs
        .split(/\s+/)
        .map((s) => s.trim())
        .filter(Boolean);
      await client.registerCustomTool({
        toolId: ctId.trim().toLowerCase(),
        name: ctName.trim(),
        vendor: ctVendor.trim() || "Custom",
        protocol: ctProto,
        binaryName: ctBinary.trim(),
        extraArgs,
        promptFlag: ctProto === "acp" ? "" : ctPromptFlag.trim(),
      });
      setCtId("");
      setCtName("");
      setCtBinary("");
      setCtArgs("");
      await Promise.all([loadCustomTools(), refreshTools()]);
    } catch (err) {
      setCtErr(err instanceof Error ? err.message : String(err));
    } finally {
      setCtSaving(false);
    }
  };

  const handleDeleteCustomTool = async (toolId: string) => {
    setCtErr(null);
    try {
      await client.deleteCustomTool(toolId);
      await Promise.all([loadCustomTools(), refreshTools()]);
    } catch (err) {
      setCtErr(err instanceof Error ? err.message : String(err));
    }
  };

  const handleTabClick = (tab: WorkbenchTabId, shiftKey: boolean) => {
    if (splitMode && shiftKey) {
      onSelectSecondary(tab);
      return;
    }
    onSelectPrimary(tab);
  };

  const renderToolRow = (tool: WorkbenchToolInfo) => {
    const badgeLabel = t(toolStatusKey(tool));
    const ready = tool.status === "ready" && tool.policyAllowed;
    const tone = !tool.policyAllowed ? "waiting" : tool.status === "ready" ? "done" : "neutral";
    const summary = isZh ? tool.summary_zh : tool.summary_en;
    const isAcp = tool.capabilities.includes("acp");
    return (
      <button
        key={tool.tool_id}
        type="button"
        className="wb-tool-picker__item"
        disabled={!ready || adding}
        title={!tool.policyAllowed ? tool.policyReason : summary}
        onClick={async () => {
          setAdding(true);
          try {
            const grant = canCoordinate && coordinator && tool.tool_kind === "agent_cli" && tool.tool_id !== "builtin";
            await onAddTool(tool.tool_id, grant || (desk.kind === "code" && createWorktree && tool.tool_kind === "agent_cli" && tool.tool_id !== "builtin"), grant);
            setPickerOpen(false);
          } finally {
            setAdding(false);
          }
        }}
      >
        <span className="wb-tool-picker__meta">
          <Icon name={toolIcon(tool.tool_id)} size={16} />
          <span>{tool.name}</span>
          {isAcp && <Chip tone="info">ACP</Chip>}
        </span>
        <Chip tone={tone}>{badgeLabel}</Chip>
      </button>
    );
  };

  return (
    <header className="wb-tabbar">
      <div className="wb-tabbar__tabs" role="tablist">
        {sessions.map((session) => {
          const isPrimary = primaryTab === session.id;
          const isSecondary = splitMode && secondaryTab === session.id;
          return (
            <div
              key={session.id}
              className="wb-tab"
              role="tab"
              tabIndex={0}
              aria-selected={isPrimary || isSecondary}
              data-active={isPrimary || undefined}
              data-secondary={isSecondary || undefined}
              onClick={(e) => handleTabClick(session.id, e.shiftKey)}
              onKeyDown={(e) => {
                if (e.currentTarget === e.target && (e.key === "Enter" || e.key === " ")) {
                  e.preventDefault();
                  handleTabClick(session.id, e.shiftKey);
                }
              }}
            >
              <span className="wb-dot" data-status={session.execution_state} />
              <Icon name={toolIcon(session.tool_id)} size={14} />
              <span className="wb-tab__title" title={session.title}>
                {session.tool_id === "builtin" && session.worktree_path && session.title === t("workbench.tabs.fileSession")
                  ? t("workbench.tabs.switchToChat") : session.title}
              </span>
              <button
                type="button"
                className="wb-tab__close"
                aria-label={t("workbench.tabs.closeSession")}
                onClick={(e) => {
                  e.stopPropagation();
                  void onCloseSession(session.id);
                }}
              >
                <Icon name="close" size={14} />
              </button>
            </div>
          );
        })}

        {showDiffTab && (
          <button
            type="button"
            className="wb-tab"
            role="tab"
            aria-selected={primaryTab === "diff" || (splitMode && secondaryTab === "diff")}
            data-active={primaryTab === "diff" || undefined}
            data-secondary={(splitMode && secondaryTab === "diff") || undefined}
            onClick={(e) => {
              if (splitMode && primaryTab !== "diff") {
                onSelectSecondary("diff");
              } else {
                handleTabClick("diff", e.shiftKey);
              }
            }}
          >
            <Icon name="gitPull" size={14} />
            <span>{t("workbench.tabs.diffTab")}</span>
            {changedFileCount > 0 && <Chip tone="neutral">{changedFileCount}</Chip>}
            {openAnnotationCount > 0 && <Chip tone="info">{openAnnotationCount}</Chip>}
          </button>
        )}

        {showFilesTab && (
          <button
            type="button"
            className="wb-tab"
            role="tab"
            aria-selected={primaryTab === "files" || (splitMode && secondaryTab === "files")}
            data-active={primaryTab === "files" || undefined}
            data-secondary={(splitMode && secondaryTab === "files") || undefined}
            onClick={(e) => {
              if (splitMode && primaryTab !== "files") {
                onSelectSecondary("files");
              } else {
                handleTabClick("files", e.shiftKey);
              }
            }}
          >
            <Icon name="file" size={14} />
            <span title={t("workbench.tabs.findFile") + " (⌘/Ctrl + P)"}>{t("workbench.files.tabLabel")}</span>
          </button>
        )}

        <Popover
          open={pickerOpen}
          onOpenChange={(open) => {
            setCoordinator(false);
            setPickerOpen(open);
          }}
          label={t("workbench.tabs.addTool")}
          side="bottom"
          align="start"
          trigger={
            <Button variant="ghost" size="sm" icon="plus" aria-label={t("workbench.tabs.addTool")}
              title={t("workbench.tabs.addTool")}>
              <span className="wb-add-label">{t("workbench.tabs.addTool")}</span>
            </Button>
          }
        >
          <div className="wb-tool-picker" style={{ maxHeight: 440, overflowY: "auto" }}>
            <div className="wb-tool-picker__group">
              <div className="wb-tool-picker__heading">{t("workbench.tabs.aiToolsGroup")}</div>
              {aiTools.map(renderToolRow)}
            </div>
            <div className="wb-tool-picker__group">
              <div className="wb-tool-picker__heading">{t("workbench.tabs.utilityToolsGroup")}</div>
              {onOpenFiles && (
                <Button block variant="ghost" size="sm" icon="file" disabled={adding}
                  onClick={() => { setPickerOpen(false); void onOpenFiles(); }}>
                  {t("workbench.tabs.browseRepo")}
                </Button>
              )}
              {utilityTools.map(renderToolRow)}
            </div>
            {desk.kind === "code" && (
              <label className="wb-tool-picker__option" htmlFor="wb-new-worktree-opt">
                <Checkbox id="wb-new-worktree-opt" checked={coordinator || createWorktree} disabled={coordinator} onCheckedChange={setCreateWorktree} />
                <span>{t("workbench.tabs.createWorktree")}</span>
              </label>
            )}
            {canCoordinate && aiTools.some((tool) => tool.policyAllowed && tool.status === "ready" && tool.tool_id !== "builtin") && (
              <label className="wb-tool-picker__option" htmlFor="wb-new-coordinator">
                <Checkbox id="wb-new-coordinator" checked={coordinator} onCheckedChange={setCoordinator} />
                <span>{t("workbench.fanout.coordinatorGrant")}</span>
              </label>
            )}
            {canEditPolicy && desk.execution_host === "local_sidecar" && (
              <div style={{ borderTop: "1px solid var(--line)", paddingTop: "var(--space-2)" }}>
                <Button variant="ghost" size="sm" icon="plus" block onClick={openCustomDialog}>
                  {t("workbench.customTools.manageButton")}
                </Button>
              </div>
            )}
          </div>
        </Popover>
      </div>

      <div className="wb-tabbar__actions">
        {onOpenFanout && aiTools.some((x) => x.policyAllowed) && (
          <Button variant="ghost" size="sm" icon="layers" onClick={onOpenFanout}>
            {t("workbench.fanout.buttonLabel")}
          </Button>
        )}
        {onOpenCompare && aiTools.filter((x) => x.policyAllowed).length >= 2 && (
          <Button variant="ghost" size="sm" icon="swap" onClick={onOpenCompare}>
            {t("workbench.tabs.compareAction")}
          </Button>
        )}
        {(sessions.length >= 2 || (showDiffTab && sessions.length > 0)) && <Button
          aria-pressed={splitMode}
          variant={splitMode ? "default" : "ghost"}
          size="sm"
          icon="grid"
          title={`${splitMode ? t("workbench.tabs.splitOff") : t("workbench.tabs.splitOn")} (⌘\\)`}
          onClick={onToggleSplit}
        >
          {splitMode ? t("workbench.tabs.splitOff") : t("workbench.tabs.splitOn")}
        </Button>}
        <Button
          aria-expanded={drawerOpen}
          variant={drawerOpen ? "default" : "ghost"}
          size="sm"
          icon="sidebar"
          title={`${t("workbench.tabs.drawerToggle")} (⌘.)`}
          onClick={onToggleDrawer}
        >
          {t("workbench.tabs.drawerToggle")}
        </Button>
      </div>

      <Dialog
        open={customOpen}
        onOpenChange={setCustomOpen}
        title={t("workbench.customTools.dialogTitle")}
        description={t("workbench.customTools.dialogDesc")}
        closeLabel={t("workbench.newDesk.cancel")}
        width={520}
      >
        <form onSubmit={handleSaveCustomTool}>
          <DialogBody>
            {ctErr && <Alert tone="danger">{ctErr}</Alert>}
            <Field label={t("workbench.customTools.idLabel")}>
              <Input
                value={ctId}
                onChange={(e) => setCtId(e.target.value)}
                placeholder={t("workbench.customTools.idPlaceholder")}
                required
              />
            </Field>
            <Field label={t("workbench.customTools.nameLabel")}>
              <Input
                value={ctName}
                onChange={(e) => setCtName(e.target.value)}
                placeholder={t("workbench.customTools.namePlaceholder")}
                required
              />
            </Field>
            <Field label={t("workbench.customTools.vendorLabel")}>
              <Input value={ctVendor} onChange={(e) => setCtVendor(e.target.value)} />
            </Field>
            <Field label={t("workbench.customTools.protocolLabel")}>
              <Select<WorkbenchCustomToolProtocol>
                value={ctProto}
                onValueChange={setCtProto}
                size="sm"
                aria-label={t("workbench.customTools.protocolLabel")}
                options={[
                  { value: "acp", label: t("workbench.customTools.protocolAcp") },
                  { value: "stream_json", label: t("workbench.customTools.protocolStreamJson") },
                  { value: "cli_text", label: t("workbench.customTools.protocolCliText") },
                ]}
              />
            </Field>
            <Field label={t("workbench.customTools.binaryLabel")}>
              <Input
                value={ctBinary}
                onChange={(e) => setCtBinary(e.target.value)}
                placeholder={t("workbench.customTools.binaryPlaceholder")}
                required
              />
            </Field>
            <Field label={t("workbench.customTools.argsLabel")}>
              <Input
                value={ctArgs}
                onChange={(e) => setCtArgs(e.target.value)}
                placeholder={t("workbench.customTools.argsPlaceholder")}
              />
            </Field>
            {ctProto !== "acp" && (
              <Field label={t("workbench.customTools.promptFlagLabel")}>
                <Input value={ctPromptFlag} onChange={(e) => setCtPromptFlag(e.target.value)} placeholder="-p" />
              </Field>
            )}

            {customTools.length > 0 && (
              <div style={{ borderTop: "1px solid var(--line)", paddingTop: "var(--space-2)", display: "flex", flexDirection: "column", gap: 6 }}>
                <strong style={{ fontSize: "var(--text-xs)" }}>{t("workbench.customTools.existingHeading")}</strong>
                {customTools.map((ct) => (
                  <div
                    key={ct.toolId}
                    style={{
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                      gap: 8,
                      fontSize: "var(--text-xs)",
                    }}
                  >
                    <span>
                      <strong>{ct.name}</strong> · <code>{ct.binaryName}</code> ({ct.protocol})
                    </span>
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      icon="trash"
                      onClick={() => void handleDeleteCustomTool(ct.toolId)}
                    >
                      {t("workbench.customTools.removeAction")}
                    </Button>
                  </div>
                ))}
              </div>
            )}
          </DialogBody>
          <DialogFooter>
            <Button type="button" variant="ghost" size="sm" onClick={() => setCustomOpen(false)}>
              {t("workbench.newDesk.cancel")}
            </Button>
            <Button
              type="submit"
              variant="primary"
              size="sm"
              disabled={ctSaving || !ctId.trim() || !ctName.trim() || !ctBinary.trim()}
            >
              {ctSaving ? t("workbench.customTools.savingAction") : t("workbench.customTools.saveAction")}
            </Button>
          </DialogFooter>
        </form>
      </Dialog>
    </header>
  );
}
