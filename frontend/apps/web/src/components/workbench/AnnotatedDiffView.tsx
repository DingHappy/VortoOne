import type {
  WorkbenchAnnotation,
  WorkbenchAnnotationStatus,
  WorkbenchDiffSnapshot,
  WorkbenchFileDiff,
  WorkbenchSession,
} from "@vortoone/client";
import { highlightCode } from "@vortoone/client/lib/code";
import { Alert, Button, Chip, type ChipTone, Icon, Textarea } from "@vortoone/ui";
import { Fragment, memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { fileLanguage } from "./tool-meta";
import { countAnnotationsByFile, type LineSelection, selectDiffLine } from "./review-helpers";
import { sessionBusy, useWorkbench } from "./WorkbenchProvider";

export interface AnnotatedDiffViewProps {
  session: WorkbenchSession | null;
  onSwitchToSession: (sessionId: string) => void;
  onEditFile?: (filePath: string) => void;
  onFileCount?: (count: number) => void;
}

const DiffCode = memo(function DiffCode({ text, lang }: { text: string; lang: string }) {
  // Keep prose and very long generated lines cheap, and never inject source as HTML.
  if (!lang || lang === "md" || text.length > 2000 || text.includes("\n")) return <>{text}</>;
  return <>{highlightCode(text, lang)[0]?.map((token, index) => (
    <span key={index} className={`code-tok code-tok--${token.kind}`}>{token.text}</span>
  ))}</>;
});

function statusBadge(status: WorkbenchFileDiff["status"]): string {
  switch (status) {
    case "added":
      return "A";
    case "deleted":
      return "D";
    case "renamed":
      return "R";
    case "untracked":
      return "U";
    default:
      return "M";
  }
}

function annotationTone(status: WorkbenchAnnotationStatus): ChipTone {
  switch (status) {
    case "open":
      return "info";
    case "sent":
      return "waiting";
    case "resolved":
      return "done";
    default:
      return "neutral";
  }
}

function annotationStatusKey(status: WorkbenchAnnotationStatus) {
  switch (status) {
    case "open":
      return "workbench.diff.statusOpen" as const;
    case "sent":
      return "workbench.diff.statusSent" as const;
    case "resolved":
      return "workbench.diff.statusResolved" as const;
    default:
      return "workbench.diff.statusOutdated" as const;
  }
}

export function AnnotatedDiffView({ session, onSwitchToSession, onEditFile, onFileCount }: AnnotatedDiffViewProps) {
  const { t } = useTranslation();
  const {
    client,
    sessionAnnotations,
    diffRevision,
    setSessionAnnotations,
    launchPrompt,
  } = useWorkbench();

  const [snapshot, setSnapshot] = useState<WorkbenchDiffSnapshot | null>(null);
  const [selectedPath, setSelectedPath] = useState<string | null>(null);
  const [selection, setSelection] = useState<LineSelection | null>(null);
  const [commentText, setCommentText] = useState("");
  const [loading, setLoading] = useState(false);
  const [savingComment, setSavingComment] = useState(false);
  const [sendingBack, setSendingBack] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const sessionId = session?.id ?? null;
  const rev = sessionId ? (diffRevision[sessionId] ?? 0) : 0;
  const annotations: WorkbenchAnnotation[] = sessionId ? (sessionAnnotations[sessionId] ?? []) : [];

  const request = useRef(0);
  const loadDiffAndAnnotations = useCallback(async () => {
    if (!sessionId) {
      setSnapshot(null);
      return;
    }
    const id = ++request.current;
    setLoading(true);
    setError(null);
    try {
      const [diffRes, annRes] = await Promise.all([
        client.getSessionDiff(sessionId),
        client.listAnnotations(sessionId),
      ]);
      if (id !== request.current) return;
      onFileCount?.(diffRes.diff.files.length);
      setSnapshot(diffRes.diff);
      setSessionAnnotations(sessionId, annRes.annotations);
      setSelectedPath((prev) => {
        if (prev && diffRes.diff.files.some((f) => f.path === prev)) return prev;
        return diffRes.diff.files[0]?.path ?? null;
      });
    } catch (err) {
      if (id === request.current) setError(err instanceof Error ? err.message : String(err));
    } finally {
      if (id === request.current) setLoading(false);
    }
  }, [client, sessionId, setSessionAnnotations, onFileCount]);

  useEffect(() => {
    setSelection(null);
    setCommentText("");
    void loadDiffAndAnnotations();
    return () => { request.current++; };
  }, [loadDiffAndAnnotations, rev]);

  const countsByFile = useMemo(() => countAnnotationsByFile(annotations), [annotations]);
  const openAnnotations = useMemo(() => annotations.filter((a) => a.status === "open"), [annotations]);
  const currentFile = useMemo(
    () => snapshot?.files.find((f) => f.path === selectedPath) ?? snapshot?.files[0] ?? null,
    [snapshot, selectedPath],
  );

  const lang = fileLanguage(currentFile?.path ?? "");
  const fileAnnotations = useMemo(() => {
    if (!currentFile) return [];
    return annotations.filter((a) => a.file_path === currentFile.path);
  }, [annotations, currentFile]);

  const handleSaveAnnotation = async () => {
    if (!sessionId || !selection || !commentText.trim()) return;
    setSavingComment(true);
    setError(null);
    try {
      const res = await client.createAnnotation(sessionId, {
        filePath: selection.filePath,
        side: selection.side,
        startLine: selection.startLine,
        endLine: selection.endLine,
        lineSnippet: selection.snippet,
        comment: commentText.trim(),
      });
      setSessionAnnotations(sessionId, [...annotations, res.annotation]);
      setSelection(null);
      setCommentText("");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSavingComment(false);
    }
  };

  const handleUpdateStatus = async (ann: WorkbenchAnnotation, nextStatus: WorkbenchAnnotationStatus) => {
    if (!sessionId) return;
    try {
      const res = await client.updateAnnotation(ann.id, { status: nextStatus });
      setSessionAnnotations(
        sessionId,
        annotations.map((a) => (a.id === ann.id ? res.annotation : a)),
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleDeleteAnnotation = async (annId: string) => {
    if (!sessionId) return;
    try {
      await client.deleteAnnotation(annId);
      setSessionAnnotations(
        sessionId,
        annotations.filter((a) => a.id !== annId),
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleSendAnnotationsToTool = async () => {
    if (!session || !sessionId || sessionBusy(session) || sendingBack || openAnnotations.length === 0) return;
    setSendingBack(true);
    setError(null);
    try {
      await launchPrompt(session, t("workbench.diff.defaultFixPrompt"), openAnnotations.map((a) => a.id));
      onSwitchToSession(sessionId);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSendingBack(false);
    }
  };

  if (!session) {
    return (
      <div className="wb-empty">
        <Icon name="gitPull" size={20} />
        <p className="wb-empty__hint">{t("workbench.diff.noSession")}</p>
      </div>
    );
  }

  const rangeLabel = selection
    ? selection.startLine === selection.endLine
      ? t("workbench.diff.lineSingle", { start: selection.startLine })
      : t("workbench.diff.lineRange", { start: selection.startLine, end: selection.endLine })
    : "";

  return (
    <div className="wb-diff">
      <div className="wb-diff__bar">
        <div className="wb-diff__summary">
          <strong>{t("workbench.diff.title")}</strong>
          {snapshot && (
            <>
              <span>{t("workbench.diff.filesChanged", { count: snapshot.files.length })}</span>
              <span className="wb-diff__add">+{snapshot.total_additions}</span>
              <span className="wb-diff__del">-{snapshot.total_deletions}</span>
            </>
          )}
          {openAnnotations.length > 0 && (
            <Chip tone="info">{t("workbench.diff.annotationsOpen", { count: openAnnotations.length })}</Chip>
          )}
        </div>
        <div className="wb-pane__controls">
          {onEditFile && currentFile && currentFile.status !== "deleted" && (
            <Button variant="ghost" size="sm" icon="edit" onClick={() => onEditFile(currentFile.path)}>
              {t("workbench.files.editFromDiff")}
            </Button>
          )}
          <Button variant="ghost" size="sm" icon="refresh" onClick={() => void loadDiffAndAnnotations()}>
            {t("workbench.diff.refresh")}
          </Button>
          {openAnnotations.length > 0 && session.tool_kind === "agent_cli" && session.tool_id !== "builtin" && (
            <Button
              variant="primary"
              size="sm"
              icon="send"
              disabled={sendingBack || sessionBusy(session)}
              onClick={() => void handleSendAnnotationsToTool()}
            >
              {sendingBack
                ? t("workbench.diff.sendingAnnotations")
                : t("workbench.diff.sendAnnotations", { count: openAnnotations.length })}
            </Button>
          )}
        </div>
      </div>

      {error && (
        <div style={{ padding: "var(--space-2) var(--space-3)" }}>
          <Alert tone="danger">{error}</Alert>
        </div>
      )}

      {snapshot?.truncated && (
        <div style={{ padding: "var(--space-2) var(--space-3)" }}>
          <Alert tone="neutral">{t("workbench.diff.truncatedDiff")}</Alert>
        </div>
      )}

      {!snapshot ? (
        loading && <div className="wb-empty" role="status"><Icon name="spinner" /></div>
      ) : snapshot.files.length === 0 ? (
        !error &&
        <div className="wb-empty">
          <Icon name="check" size={20} />
          <p className="wb-empty__hint">{t("workbench.diff.clean")}</p>
        </div>
      ) : (
        <div className="wb-diff__body">
          <nav className="wb-diff__files" aria-label={t("workbench.diff.title")}>
            {(snapshot?.files ?? []).map((file) => {
              const annCount = countsByFile[file.path] ?? 0;
              return (
                <button
                  key={file.path}
                  type="button"
                  className="wb-diff__file-btn"
                  data-active={currentFile?.path === file.path || undefined}
                  title={file.path}
                  onClick={() => {
                    setSelectedPath(file.path);
                    setSelection(null);
                  }}
                >
                  <span className="wb-diff__file-name">
                    [{statusBadge(file.status)}] {file.path}
                  </span>
                  <span style={{ display: "inline-flex", alignItems: "center", gap: 4, flex: "none" }}>
                    {annCount > 0 && <Chip tone="info">{annCount}</Chip>}
                    <span className="wb-diff__add">+{file.additions}</span>
                    <span className="wb-diff__del">-{file.deletions}</span>
                  </span>
                </button>
              );
            })}
          </nav>

          <div className="wb-diff__viewer">
            {currentFile && (
              <>
                <div className="wb-diff__summary">
                  <code style={{ fontFamily: "var(--font-mono)" }}>{currentFile.path}</code>
                  <span>·</span>
                  <span>{t("workbench.diff.clickLineHint")}</span>
                </div>

                {currentFile.is_binary ? (
                  <Alert tone="neutral">{t("workbench.diff.binaryFile")}</Alert>
                ) : (
                  currentFile.hunks.map((hunk, hunkIdx) => (
                    <section key={`${hunk.header}-${hunkIdx}`} className="wb-diff__hunk">
                      <header className="wb-diff__hunk-head">{hunk.header}</header>
                      {hunk.lines.map((line, lineIdx) => {
                        const lineSide = line.kind === "del" ? "old" : "new";
                        const lineno = lineSide === "old" ? line.old_lineno : line.new_lineno;
                        const isSelected =
                          selection !== null &&
                          selection.filePath === currentFile.path &&
                          selection.side === lineSide &&
                          lineno !== null &&
                          lineno >= selection.startLine &&
                          lineno <= selection.endLine;
                        const showComposerAfter =
                          selection !== null &&
                          selection.filePath === currentFile.path &&
                          selection.side === lineSide &&
                          lineno === selection.endLine;
                        const lineAnns =
                          lineno === null
                            ? []
                            : fileAnnotations.filter((a) => a.side === lineSide && a.end_line === lineno);
                        const sign = line.kind === "add" ? "+" : line.kind === "del" ? "-" : " ";

                        return (
                          <Fragment key={`${hunkIdx}-${lineIdx}`}>
                            {/* biome-ignore lint/a11y/useSemanticElements: grid row inside unified diff */}
                            <div
                              role="button"
                              tabIndex={0}
                              className="wb-diff__line"
                              data-kind={line.kind}
                              data-selected={isSelected || undefined}
                              onClick={(e) => {
                                const next = selectDiffLine(selection, currentFile.path, line, e.shiftKey);
                                setSelection(next);
                              }}
                              onKeyDown={(e) => {
                                if (e.key === "Enter" || e.key === " ") {
                                  e.preventDefault();
                                  const next = selectDiffLine(selection, currentFile.path, line, e.shiftKey);
                                  setSelection(next);
                                }
                              }}
                            >
                              <span className="wb-diff__ln">{line.old_lineno ?? ""}</span>
                              <span className="wb-diff__ln">{line.new_lineno ?? ""}</span>
                              <span className="wb-diff__sign">{sign}</span>
                              <span className="wb-diff__code"><DiffCode lang={lang} text={line.text} /></span>
                            </div>

                            {lineAnns.map((ann) => (
                              <article key={ann.id} className="wb-ann-card" data-status={ann.status}>
                                <header className="wb-ann-card__head">
                                  <span>
                                    {ann.start_line === ann.end_line
                                      ? t("workbench.diff.lineSingle", { start: ann.start_line })
                                      : t("workbench.diff.lineRange", {
                                          start: ann.start_line,
                                          end: ann.end_line,
                                        })}{" "}
                                    ({ann.side})
                                  </span>
                                  <div className="wb-ann-card__acts">
                                    <Chip tone={annotationTone(ann.status)}>{t(annotationStatusKey(ann.status))}</Chip>
                                    <Button
                                      variant="ghost"
                                      size="sm"
                                      onClick={() =>
                                        void handleUpdateStatus(ann, ann.status === "resolved" ? "open" : "resolved")
                                      }
                                    >
                                      {ann.status === "resolved"
                                        ? t("workbench.diff.reopen")
                                        : t("workbench.diff.resolve")}
                                    </Button>
                                    <Button
                                      variant="ghost"
                                      size="sm"
                                      iconOnly
                                      icon="trash"
                                      aria-label={t("workbench.diff.delete")}
                                      onClick={() => void handleDeleteAnnotation(ann.id)}
                                    />
                                  </div>
                                </header>
                                <p style={{ margin: 0, whiteSpace: "pre-wrap" }}>{ann.comment}</p>
                              </article>
                            ))}

                            {showComposerAfter && (
                              <div className="wb-ann-box">
                                <Textarea
                                  value={commentText}
                                  onChange={(e) => setCommentText(e.target.value)}
                                  placeholder={t("workbench.diff.commentPlaceholder", { range: rangeLabel })}
                                  rows={2}
                                  autoFocus
                                />
                                <div className="wb-ann-card__acts" style={{ justifyContent: "flex-end" }}>
                                  <Button
                                    variant="ghost"
                                    size="sm"
                                    onClick={() => {
                                      setSelection(null);
                                      setCommentText("");
                                    }}
                                  >
                                    {t("workbench.diff.cancel")}
                                  </Button>
                                  <Button
                                    variant="primary"
                                    size="sm"
                                    disabled={savingComment || !commentText.trim()}
                                    onClick={() => void handleSaveAnnotation()}
                                  >
                                    {t("workbench.diff.addAnnotation")}
                                  </Button>
                                </div>
                              </div>
                            )}
                          </Fragment>
                        );
                      })}
                    </section>
                  ))
                )}
              </>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
