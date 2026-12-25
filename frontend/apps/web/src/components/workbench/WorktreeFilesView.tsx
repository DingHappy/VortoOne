import type { WorkbenchFileEntry, WorkbenchSession } from "@vortoone/client";
import { WorktreeEditor } from "./WorktreeEditor";
import { isDirty, type useWorktreeFiles } from "./use-worktree-files";
import { Alert, Button, Chip, Icon, Input, Kbd, shortcut } from "@vortoone/ui";
import { type FormEvent, type KeyboardEvent, useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { sessionBusy, useWorkbench } from "./WorkbenchProvider";

export interface WorktreeFilesViewProps {
  session: WorkbenchSession | null;
  files: ReturnType<typeof useWorktreeFiles>;
  initialFilePath?: string | null;
  onOpenPath?: (sessionId: string, path: string) => void;
  findRequest?: number;
  onFindHandled?: () => void;
  onSwitchToSession?: (sessionId: string) => void;
}

export function WorktreeFilesView({
  session,
  files,
  initialFilePath,
  onOpenPath,
  findRequest,
  onFindHandled,
  onSwitchToSession,
}: WorktreeFilesViewProps) {
  const { t } = useTranslation();
  const { client, diffRevision, launchPrompt } = useWorkbench();

  const [dir, setDir] = useState("");
  const [query, setQuery] = useState("");
  const [entries, setEntries] = useState<WorkbenchFileEntry[]>([]);
  const [loadingTree, setLoadingTree] = useState(true);
  const search = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (!findRequest) return;
    search.current?.focus();
    search.current?.select();
    onFindHandled?.();
  }, [findRequest, onFindHandled]);

  const sessionId = session?.id ?? null;
  const drafts = files.drafts.filter((file) => file.sessionId === sessionId);
  const [selectedPath, setSelectedPath] = useState<string | null>(initialFilePath ?? drafts[0]?.path ?? null);
  const file = sessionId && selectedPath ? files.get(sessionId, selectedPath) : undefined;
  const draftContent = file?.content ?? "";
  const canEdit = Boolean(session?.worktree_path && file?.sha && !file.loading && !file.saving);
  const dirty = !!file && isDirty(file);
  const { read, retain, release } = files;
  const treeRequest = useRef(0);
  const [error, setError] = useState<string | null>(null);

  const [askOpen, setAskOpen] = useState(false);
  const [askText, setAskText] = useState("");
  const [asking, setAsking] = useState(false);

  const rev = sessionId ? (diffRevision[sessionId] ?? 0) : 0;
  const loadTree = useCallback(async () => {
    if (!sessionId) return;
    const id = ++treeRequest.current;
    setLoadingTree(true);
    setError(null);
    try {
      const res = await client.listSessionFiles(sessionId, { dir, query: query.trim() });
      if (id === treeRequest.current) setEntries(res.entries);
    } catch (err) {
      if (id === treeRequest.current) setError(err instanceof Error ? err.message : String(err));
    } finally {
      if (id === treeRequest.current) setLoadingTree(false);
    }
  }, [client, sessionId, dir, query]);

  useEffect(() => {
    void loadTree();
  }, [loadTree, rev]);

  useEffect(() => {
    if (initialFilePath) setSelectedPath(initialFilePath);
  }, [initialFilePath]);

  useEffect(() => {
    setAskOpen(false);
    setAskText("");
    if (!sessionId || !selectedPath) return;
    retain(sessionId, selectedPath);
    void read(sessionId, selectedPath);
    return () => release(sessionId, selectedPath);
  }, [sessionId, selectedPath, read, retain, release]);

  const handleSave = () => {
    if (file && canEdit && dirty) void files.save(file);
  };
  const reload = () => {
    if (sessionId && selectedPath) void read(sessionId, selectedPath, true);
  };

  const handleEditorKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "s") {
      e.preventDefault();
      void handleSave();
      return;
    }
    if (e.key === "Tab" && canEdit && file) {
      e.preventDefault();
      const target = e.currentTarget;
      const start = target.selectionStart;
      const end = target.selectionEnd;
      const next = `${draftContent.slice(0, start)}  ${draftContent.slice(end)}`;
      files.edit(file, next);
      requestAnimationFrame(() => {
        target.selectionStart = start + 2;
        target.selectionEnd = start + 2;
      });
    }
  };

  const handleAskAgent = async (e: FormEvent) => {
    e.preventDefault();
    if (!session || !sessionId || !selectedPath || !askText.trim() || dirty || asking || sessionBusy(session)) return;
    setAsking(true);
    setError(null);
    try {
      await launchPrompt(session, `[File: ${selectedPath}]\n${askText.trim()}`);
      setAskText("");
      setAskOpen(false);
      onSwitchToSession?.(sessionId);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setAsking(false);
    }
  };

  const openPath = (path: string) => {
    setSelectedPath(path);
    if (sessionId) onOpenPath?.(sessionId, path);
  };

  const goParentDir = () => {
    const parts = dir.split("/").filter(Boolean);
    parts.pop();
    setDir(parts.join("/"));
  };

  if (!session) {
    return (
      <div className="wb-empty">
        <Icon name="file" size={20} />
        <p className="wb-empty__hint">{t("workbench.diff.noSession")}</p>
      </div>
    );
  }

  return (
    <div className="wb-files">
      <div className="wb-files__tree" role="region" aria-label={t("workbench.tabs.explorer")}>
        <div className="wb-files__branch">
          <Icon name="repo" size={14} />
          <span title={session.worktree_branch ?? undefined}>{session.worktree_branch || session.title}</span>
        </div>
        <div className="wb-files__search">
          <Input
            ref={search}
            title={t("workbench.tabs.findFile") + " (" + shortcut("P") + ")"}
            onKeyDown={(event) => {
              if (event.nativeEvent.isComposing) return;
              if (event.key === "Escape") setQuery("");
              if (event.key !== "Enter" || loadingTree || !query.trim()) return;
              const first = entries.find((entry) => entry.kind !== "dir");
              if (first) openPath(first.path);
            }}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder={t("workbench.files.searchPlaceholder")}
            aria-label={t("workbench.files.searchPlaceholder")}
          />
          <Button
            variant="ghost"
            size="sm"
            iconOnly
            icon="refresh"
            aria-label={t("workbench.diff.refresh")}
            disabled={loadingTree}
            onClick={() => void loadTree()}
          />
        </div>

        <div className="wb-files__list">
          {drafts.filter((d) => !entries.some((entry) => entry.path === d.path)).map((draft) => (
            <button key={draft.path} type="button" className="wb-diff__file-btn" onClick={() => openPath(draft.path)}>
              <span className="wb-diff__file-name">{draft.path}</span>
              <Chip tone="waiting">{t("workbench.files.unsavedChip")}</Chip>
            </button>
          ))}
          {!query.trim() && dir && (
            <button type="button" className="wb-diff__file-btn" onClick={goParentDir}>
              <span className="wb-diff__file-name">
                <Icon name="chevronLeft" size={14} inline /> {t("workbench.files.parentDir")} ({dir})
              </span>
            </button>
          )}
          {entries.length === 0 ? (
            !error && <p className="wb-rail__empty" role="status">
              {loadingTree ? t("workbench.tabs.fileLoading") : t("workbench.files.emptyDir")}
            </p>
          ) : (
            entries.map((entry) => (
              <button
                key={entry.path}
                type="button"
                className="wb-diff__file-btn"
                data-active={selectedPath === entry.path ? "true" : undefined}
                title={entry.path}
                onClick={() => {
                  if (entry.kind === "dir") {
                    setDir(entry.path);
                    setQuery("");
                  } else {
                    openPath(entry.path);
                  }
                }}
              >
                <span className="wb-diff__file-name">
                  <Icon name={entry.kind === "dir" ? "archiveBox" : "file"} size={14} inline />{" "}
                  {query.trim() ? entry.path : entry.name}
                </span>
                {drafts.some((d) => d.path === entry.path)
                  ? <Chip tone="waiting">{t("workbench.files.unsavedChip")}</Chip>
                  : entry.dirty && <span className="wb-dot" data-status="waiting_user" />}
              </button>
            ))
          )}
        </div>
      </div>

      <div className="wb-files__editor">
        {error && <Alert tone="danger">{error}</Alert>}
        {!selectedPath ? (
          <div className="wb-empty">
            <span className="wb-start__icon"><Icon name="file" size={20} /></span>
            <h2 className="wb-empty__title">{session.worktree_branch || session.title}</h2>
            <p className="wb-empty__hint">{t("workbench.files.selectPrompt")}</p>
            <Button variant="ghost" icon="search" size="sm" onClick={() => search.current?.focus()}>
              {t("workbench.tabs.findFile")} <Kbd>{shortcut("P")}</Kbd>
            </Button>
          </div>
        ) : (
          <>
            <div className="wb-files__head">
              <div style={{ display: "flex", alignItems: "center", gap: 6, minWidth: 0 }}>
                <Icon name="file" size={14} />
                <code title={selectedPath}>
                  {selectedPath}
                </code>
                {dirty && <Chip tone="waiting">{t("workbench.files.unsavedChip")}</Chip>}
              </div>
              <div className="wb-pane__controls">
                {session.tool_kind === "agent_cli" && session.tool_id !== "builtin" && (
                  <Button
                    variant="ghost"
                    size="sm"
                    icon="send"
                    disabled={dirty || !file?.sha || file.loading || sessionBusy(session)}
                    title={dirty ? t("workbench.files.saveBeforeAsk") : undefined}
                    onClick={() => setAskOpen((v) => !v)}
                  >
                    {t("workbench.files.askAgentAction")}
                  </Button>
                )}
                <Button
                  variant="ghost"
                  size="sm"
                  icon="refresh"
                  disabled={file?.loading || file?.saving}
                  onClick={reload}
                >
                  {t("workbench.files.reloadAction")}
                </Button>
                <Button
                  variant="primary"
                  size="sm"
                  icon="check"
                  disabled={!canEdit || !dirty || !!file?.conflict}
                  onClick={() => void handleSave()}
                >
                  {file?.saving ? t("workbench.files.savingAction") : t("workbench.files.saveAction")}
                </Button>
              </div>
            </div>

            {!session.worktree_path && (
              <div style={{ padding: "var(--space-2) var(--space-3)" }}>
                <Alert tone="neutral">{t("workbench.files.readOnlyNotice")}</Alert>
              </div>
            )}

            {file?.conflict && (
              <div style={{ padding: "var(--space-2) var(--space-3)" }}>
                <Alert tone="danger">
                  <span style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                    <span>{t("workbench.files.conflictHint")}</span>
                    <Button size="sm" variant="default" onClick={reload}>
                      {t("workbench.files.reloadAction")}
                    </Button>
                  </span>
                </Alert>
              </div>
            )}

            {file?.error && (
              <div style={{ padding: "var(--space-2) var(--space-3)" }}>
                <Alert tone="danger">{file.error}</Alert>
              </div>
            )}

            {askOpen && (
              <form
                onSubmit={handleAskAgent}
                style={{
                  display: "flex",
                  gap: 6,
                  padding: "var(--space-2) var(--space-3)",
                  borderBottom: "1px solid var(--line)",
                  background: "var(--sunken)",
                }}
              >
                <Input
                  value={askText}
                  onChange={(e) => setAskText(e.target.value)}
                  placeholder={t("workbench.files.askAgentPlaceholder", { path: selectedPath })}
                  style={{ flex: 1 }}
                />
                <Button type="submit" size="sm" variant="primary" disabled={dirty || asking || !askText.trim() || sessionBusy(session)}>
                  {t("workbench.files.askAgentSend")}
                </Button>
              </form>
            )}

            {file?.sha && <WorktreeEditor
              key={selectedPath}
              path={selectedPath}
              branch={session.worktree_branch}
              value={draftContent}
              readOnly={!canEdit}
              savedLines={file.savedLines}
              onEdit={(text) => { if (canEdit) files.edit(file, text); }}
              onKeyDown={handleEditorKeyDown}
            />}
          </>
        )}
      </div>
    </div>
  );
}
