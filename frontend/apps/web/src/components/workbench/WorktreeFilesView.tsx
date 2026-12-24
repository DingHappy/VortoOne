import type { WorkbenchFileEntry, WorkbenchSession } from "@vortoone/client";
import { WorkbenchApiError } from "@vortoone/client";
import { Alert, Button, Chip, Icon, Input } from "@vortoone/ui";
import { type FormEvent, type KeyboardEvent, useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useWorkbench } from "./WorkbenchProvider";

export interface WorktreeFilesViewProps {
  session: WorkbenchSession | null;
  initialFilePath?: string | null;
  onSwitchToSession?: (sessionId: string) => void;
}

export function WorktreeFilesView({
  session,
  initialFilePath,
  onSwitchToSession,
}: WorktreeFilesViewProps) {
  const { t } = useTranslation();
  const { client, diffRevision, bumpDiffRevision } = useWorkbench();

  const [dir, setDir] = useState("");
  const [query, setQuery] = useState("");
  const [entries, setEntries] = useState<WorkbenchFileEntry[]>([]);
  const [loadingTree, setLoadingTree] = useState(false);

  const [selectedPath, setSelectedPath] = useState<string | null>(initialFilePath ?? null);
  const [originalContent, setOriginalContent] = useState("");
  const [draftContent, setDraftContent] = useState("");
  const [fileSha, setFileSha] = useState<string>("");
  const [loadingFile, setLoadingFile] = useState(false);
  const [saving, setSaving] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const [askOpen, setAskOpen] = useState(false);
  const [askText, setAskText] = useState("");
  const [asking, setAsking] = useState(false);

  const sessionId = session?.id ?? null;
  const canEdit = Boolean(session?.worktree_path);
  const dirty = selectedPath !== null && draftContent !== originalContent;
  const rev = sessionId ? (diffRevision[sessionId] ?? 0) : 0;

  const loadTree = useCallback(async () => {
    if (!sessionId) {
      setEntries([]);
      return;
    }
    setLoadingTree(true);
    try {
      const res = await client.listSessionFiles(sessionId, { dir, query: query.trim() });
      setEntries(res.entries);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoadingTree(false);
    }
  }, [client, sessionId, dir, query]);

  const loadFile = useCallback(
    async (path: string) => {
      if (!sessionId) return;
      setLoadingFile(true);
      setError(null);
      setNotice(null);
      setConflict(false);
      try {
        const res = await client.readSessionFile(sessionId, path);
        setSelectedPath(res.path);
        setOriginalContent(res.content);
        setDraftContent(res.content);
        setFileSha(res.sha256);
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err));
      } finally {
        setLoadingFile(false);
      }
    },
    [client, sessionId],
  );

  useEffect(() => {
    void loadTree();
  }, [loadTree, rev]);

  useEffect(() => {
    if (initialFilePath && sessionId) {
      void loadFile(initialFilePath);
    }
  }, [initialFilePath, sessionId, loadFile]);

  const handleSave = useCallback(async () => {
    if (!sessionId || !selectedPath || !canEdit || !dirty) return;
    setSaving(true);
    setError(null);
    setNotice(null);
    setConflict(false);
    try {
      const res = await client.writeSessionFile(sessionId, {
        path: selectedPath,
        content: draftContent,
        expectedSha256: fileSha,
      });
      setOriginalContent(draftContent);
      setFileSha(res.sha256);
      setNotice(t("workbench.files.savedNotice", { lines: res.lineCount }));
      bumpDiffRevision(sessionId);
      void loadTree();
    } catch (err) {
      if (err instanceof WorkbenchApiError && err.status === 409) {
        setConflict(true);
      } else {
        setError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      setSaving(false);
    }
  }, [sessionId, selectedPath, canEdit, dirty, client, draftContent, fileSha, t, bumpDiffRevision, loadTree]);

  const handleEditorKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "s") {
      e.preventDefault();
      void handleSave();
      return;
    }
    if (e.key === "Tab") {
      e.preventDefault();
      const target = e.currentTarget;
      const start = target.selectionStart;
      const end = target.selectionEnd;
      const next = `${draftContent.slice(0, start)}  ${draftContent.slice(end)}`;
      setDraftContent(next);
      requestAnimationFrame(() => {
        target.selectionStart = start + 2;
        target.selectionEnd = start + 2;
      });
    }
  };

  const handleAskAgent = async (e: FormEvent) => {
    e.preventDefault();
    if (!sessionId || !selectedPath || !askText.trim()) return;
    setAsking(true);
    setError(null);
    try {
      await client.sendPrompt(sessionId, {
        text: `[File: ${selectedPath}]\n${askText.trim()}`,
        wait: false,
      });
      setAskText("");
      setAskOpen(false);
      onSwitchToSession?.(sessionId);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setAsking(false);
    }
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
      <div className="wb-files__tree">
        <div className="wb-files__search">
          <Input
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
          {!query.trim() && dir && (
            <button type="button" className="wb-diff__file-btn" onClick={goParentDir}>
              <span className="wb-diff__file-name">
                <Icon name="chevronLeft" size={14} inline /> {t("workbench.files.parentDir")} ({dir})
              </span>
            </button>
          )}
          {entries.length === 0 ? (
            <p className="wb-rail__empty">{t("workbench.files.emptyDir")}</p>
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
                    void loadFile(entry.path);
                  }
                }}
              >
                <span className="wb-diff__file-name">
                  <Icon name={entry.kind === "dir" ? "archiveBox" : "file"} size={14} inline />{" "}
                  {query.trim() ? entry.path : entry.name}
                </span>
                {entry.dirty && <span className="wb-dot" data-status="waiting_user" />}
              </button>
            ))
          )}
        </div>
      </div>

      <div className="wb-files__editor">
        {!selectedPath ? (
          <div className="wb-empty">
            <Icon name="code" size={20} />
            <p className="wb-empty__hint">{t("workbench.files.selectPrompt")}</p>
          </div>
        ) : (
          <>
            <div className="wb-files__head">
              <div style={{ display: "flex", alignItems: "center", gap: 6, minWidth: 0 }}>
                <Icon name="file" size={14} />
                <code style={{ fontFamily: "var(--font-mono)", fontSize: "var(--text-xs)" }}>
                  {selectedPath}
                </code>
                {dirty && <Chip tone="waiting">{t("workbench.files.unsavedChip")}</Chip>}
              </div>
              <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                {session.tool_kind === "agent_cli" && (
                  <Button
                    variant="ghost"
                    size="sm"
                    icon="send"
                    onClick={() => setAskOpen((v) => !v)}
                  >
                    {t("workbench.files.askAgentAction")}
                  </Button>
                )}
                <Button
                  variant="ghost"
                  size="sm"
                  icon="refresh"
                  disabled={loadingFile}
                  onClick={() => void loadFile(selectedPath)}
                >
                  {t("workbench.files.reloadAction")}
                </Button>
                <Button
                  variant="primary"
                  size="sm"
                  icon="check"
                  disabled={!canEdit || !dirty || saving}
                  onClick={() => void handleSave()}
                >
                  {saving ? t("workbench.files.savingAction") : t("workbench.files.saveAction")}
                </Button>
              </div>
            </div>

            {!canEdit && (
              <div style={{ padding: "var(--space-2) var(--space-3)" }}>
                <Alert tone="neutral">{t("workbench.files.readOnlyNotice")}</Alert>
              </div>
            )}

            {conflict && (
              <div style={{ padding: "var(--space-2) var(--space-3)" }}>
                <Alert tone="danger">
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                    <span>{t("workbench.files.conflictHint")}</span>
                    <Button size="sm" variant="default" onClick={() => void loadFile(selectedPath)}>
                      {t("workbench.files.reloadAction")}
                    </Button>
                  </div>
                </Alert>
              </div>
            )}

            {notice && (
              <div style={{ padding: "var(--space-2) var(--space-3)" }}>
                <Alert tone="neutral">{notice}</Alert>
              </div>
            )}
            {error && (
              <div style={{ padding: "var(--space-2) var(--space-3)" }}>
                <Alert tone="danger">{error}</Alert>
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
                <Button type="submit" size="sm" variant="primary" disabled={asking || !askText.trim()}>
                  {t("workbench.files.askAgentSend")}
                </Button>
              </form>
            )}

            <textarea
              className="wb-files__textarea"
              value={draftContent}
              readOnly={!canEdit}
              spellCheck={false}
              onChange={(e) => setDraftContent(e.target.value)}
              onKeyDown={handleEditorKeyDown}
              aria-label={selectedPath}
            />
          </>
        )}
      </div>
    </div>
  );
}
