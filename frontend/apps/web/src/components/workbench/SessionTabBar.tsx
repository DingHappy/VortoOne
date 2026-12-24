import type { WorkbenchDesk, WorkbenchToolInfo } from "@vortoone/client";
import { Button, Checkbox, Chip, Icon, Popover } from "@vortoone/ui";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { toolIcon } from "./tool-meta";

export type WorkbenchTabId = string | "diff";

export interface SessionTabBarProps {
  desk: WorkbenchDesk;
  tools: WorkbenchToolInfo[];
  primaryTab: WorkbenchTabId | null;
  secondaryTab: WorkbenchTabId | null;
  splitMode: boolean;
  drawerOpen: boolean;
  openAnnotationCount: number;
  changedFileCount: number;
  onSelectPrimary: (tab: WorkbenchTabId) => void;
  onSelectSecondary: (tab: WorkbenchTabId) => void;
  onToggleSplit: () => void;
  onToggleDrawer: () => void;
  onOpenCompare?: () => void;
  onAddTool: (toolId: string, createWorktree: boolean) => Promise<void>;
  onCloseSession: (sessionId: string) => Promise<void>;
}

export function SessionTabBar({
  desk,
  tools,
  primaryTab,
  secondaryTab,
  splitMode,
  drawerOpen,
  openAnnotationCount,
  changedFileCount,
  onSelectPrimary,
  onSelectSecondary,
  onToggleSplit,
  onToggleDrawer,
  onOpenCompare,
  onAddTool,
  onCloseSession,
}: SessionTabBarProps) {
  const { t, i18n } = useTranslation();
  const sessions = desk.sessions ?? [];
  const [pickerOpen, setPickerOpen] = useState(false);
  const [createWorktree, setCreateWorktree] = useState(desk.kind === "code" && sessions.length > 0);
  const [adding, setAdding] = useState(false);

  const aiTools = tools.filter((x) => x.tool_kind === "agent_cli");
  const utilityTools = tools.filter((x) => x.tool_kind !== "agent_cli");
  const isZh = i18n.language.startsWith("zh");

  const handleTabClick = (tab: WorkbenchTabId, shiftKey: boolean) => {
    if (splitMode && shiftKey) {
      onSelectSecondary(tab);
      return;
    }
    onSelectPrimary(tab);
  };

  const renderToolRow = (tool: WorkbenchToolInfo) => {
    const badgeLabel = !tool.policyAllowed
      ? t("workbench.tabs.toolBlocked")
      : tool.status === "ready"
        ? t("workbench.tabs.toolReady")
        : t("workbench.tabs.toolMissing");
    const tone = !tool.policyAllowed ? "waiting" : tool.status === "ready" ? "done" : "neutral";
    const summary = isZh ? tool.summary_zh : tool.summary_en;
    return (
      <button
        key={tool.tool_id}
        type="button"
        className="wb-tool-picker__item"
        disabled={!tool.policyAllowed || adding}
        title={!tool.policyAllowed ? tool.policyReason : summary}
        onClick={async () => {
          setAdding(true);
          try {
            await onAddTool(tool.tool_id, desk.kind === "code" && createWorktree && tool.tool_kind === "agent_cli");
            setPickerOpen(false);
          } finally {
            setAdding(false);
          }
        }}
      >
        <span className="wb-tool-picker__meta">
          <Icon name={toolIcon(tool.tool_id)} size={16} />
          <span>{tool.name}</span>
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
                if (e.key === "Enter" || e.key === " ") {
                  e.preventDefault();
                  handleTabClick(session.id, e.shiftKey);
                }
              }}
            >
              <span className="wb-dot" data-status={session.execution_state} />
              <Icon name={toolIcon(session.tool_id)} size={14} />
              <span>{session.title}</span>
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

        <Popover
          open={pickerOpen}
          onOpenChange={setPickerOpen}
          label={t("workbench.tabs.addTool")}
          side="bottom"
          align="start"
          trigger={
            <Button variant="ghost" size="sm" icon="plus">
              {t("workbench.tabs.addTool")}
            </Button>
          }
        >
          <div className="wb-tool-picker">
            <div className="wb-tool-picker__group">
              <div className="wb-tool-picker__heading">{t("workbench.tabs.aiToolsGroup")}</div>
              {aiTools.map(renderToolRow)}
            </div>
            <div className="wb-tool-picker__group">
              <div className="wb-tool-picker__heading">{t("workbench.tabs.utilityToolsGroup")}</div>
              {utilityTools.map(renderToolRow)}
            </div>
            {desk.kind === "code" && (
              <label className="wb-tool-picker__option" htmlFor="wb-new-worktree-opt">
                <Checkbox id="wb-new-worktree-opt" checked={createWorktree} onCheckedChange={setCreateWorktree} />
                <span>{t("workbench.tabs.createWorktree")}</span>
              </label>
            )}
          </div>
        </Popover>
      </div>

      <div className="wb-tabbar__actions">
        {onOpenCompare && aiTools.filter((x) => x.policyAllowed).length >= 2 && (
          <Button variant="ghost" size="sm" icon="swap" onClick={onOpenCompare}>
            {t("workbench.tabs.compareAction")}
          </Button>
        )}
        <Button
          variant={splitMode ? "default" : "ghost"}
          size="sm"
          icon="grid"
          title={`${splitMode ? t("workbench.tabs.splitOff") : t("workbench.tabs.splitOn")} (⌘\\)`}
          onClick={onToggleSplit}
        >
          {splitMode ? t("workbench.tabs.splitOff") : t("workbench.tabs.splitOn")}
        </Button>
        <Button
          variant={drawerOpen ? "default" : "ghost"}
          size="sm"
          icon="sidebar"
          title={`${t("workbench.tabs.drawerToggle")} (⌘.)`}
          onClick={onToggleDrawer}
        >
          {t("workbench.tabs.drawerToggle")}
        </Button>
      </div>
    </header>
  );
}
