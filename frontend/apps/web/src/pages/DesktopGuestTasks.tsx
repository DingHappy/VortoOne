import { useInfiniteQuery, useQuery, QueryClient, QueryClientProvider, useQueryClient } from "@tanstack/react-query";
import { STATUS_ICON } from "@vortoone/client/lib/issues";
import { Icon } from "@vortoone/ui";
import { useEffect, useRef, useState, type Dispatch, type SetStateAction } from "react";
import { useTranslation } from "react-i18next";
import {
  exchange,
  type GuestAction,
  type GuestTask,
  type GuestTaskDetail,
  type GuestTaskList,
  type Workspace,
} from "@/lib/desktop-guest";

type Words = (zh: string, en: string) => string;
type Drafts = Record<string, string>;
type Props = {
  t: Words;
  workspace: Workspace;
  online: boolean;
  active: boolean;
  retry: () => void;
  offlineReason?: string;
};

export function DesktopGuestTasks({ t, workspace, online, active, retry, offlineReason }: Props) {
  // The parent is keyed by workspace. Drafts survive reconnecting to that
  // workspace, but task data and permissions must be read on each new link.
  const [drafts, setDrafts] = useState<Drafts>({});
  const [scope, setScope] = useState<"mine" | "team">("mine");
  if (!online || !workspace.tasks) {
    return active ? (
      <div className="guest-center" role="status">
        <p>
          {offlineReason ??
            t("连接已断开。重连后再查看和更新任务。", "Disconnected. Reconnect to view or update tasks.")}
        </p>
        <button onClick={retry}>{t("重新连接", "Reconnect")}</button>
      </div>
    ) : null;
  }
  return (
    <TaskConnection
      key={workspace.generation}
      t={t}
      active={active}
      route={workspace.route}
      drafts={drafts}
      setDrafts={setDrafts}
      scope={scope}
      setScope={setScope}
    />
  );
}

type BoardProps = {
  t: Words;
  route: string;
  active: boolean;
  drafts: Drafts;
  setDrafts: Dispatch<SetStateAction<Drafts>>;
  scope: "mine" | "team";
  setScope: (value: "mine" | "team") => void;
};

function TaskConnection(props: BoardProps) {
  // No shared organization cache, persisted data or automatic offline writes.
  const [host] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: { gcTime: 0, retry: false, networkMode: "always", refetchInterval: 30_000 },
        },
      }),
  );
  return (
    <QueryClientProvider client={host}>
      <Board {...props} />
    </QueryClientProvider>
  );
}

function Stage({ task }: { task: GuestTask }) {
  const { t } = useTranslation();
  return (
    <span className="task-stage" data-stage={task.status}>
      <Icon name={STATUS_ICON[task.status]} size={16} />
      {t(`issues.status.${task.status}`)}
    </span>
  );
}

type Write = {
  action: GuestAction;
  fields?: Record<string, string>;
  draftKey?: string;
};

function Board({ t, active, route, drafts, setDrafts, scope, setScope }: BoardProps) {
  const host = useQueryClient();
  const [selection, select] = useState<string>();
  const [expanded, expand] = useState(false);
  const [busy, setBusy] = useState(false);
  const sending = useRef(false);
  const connected = useRef(true);
  useEffect(() => {
    connected.current = true;
    return () => {
      connected.current = false;
    };
  }, []);
  const [result, setResult] = useState<{ id: string; error?: string }>();
  const list = useInfiniteQuery({
    queryKey: ["tasks", scope],
    initialPageParam: "",
    getNextPageParam: (last: GuestTaskList) => last.before || undefined,
    enabled: active && !busy,
    queryFn: ({ pageParam, signal }) =>
      exchange<GuestTaskList>(route, "tasks", { scope, ...(pageParam ? { before: pageParam } : {}) }, signal),
  });
  const viewer = list.data?.pages[0]?.viewerId;
  const tasks = list.isError
    ? []
    : (list.data?.pages.flatMap((page) => (page.viewerId === viewer ? page.tasks : [])) ?? []);
  const id = selection === undefined ? tasks[0]?.id : tasks.find((task) => task.id === selection)?.id;
  const detail = useQuery({
    queryKey: ["task", viewer, id],
    enabled: active && !!id && !busy,
    queryFn: async ({ signal }) => {
      const data = await exchange<GuestTaskDetail>(route, "task_detail", { taskId: id! }, signal);
      if (data.viewerId !== viewer || data.task.id !== id) throw Error("unavailable");
      return data;
    },
  });

  function refresh() {
    if (busy) return;
    void host.invalidateQueries();
  }

  async function write({ action, fields, draftKey }: Write) {
    const task = detail.data?.task;
    if (!task || detail.isError || task.id !== id || !task.actions.includes(action) || sending.current || !active)
      return;
    sending.current = true;
    setBusy(true);
    setResult(undefined);
    void host.cancelQueries();
    try {
      const data = await exchange<GuestTaskDetail>(route, "task_action", {
        taskId: task.id,
        expectedUpdatedAt: task.updatedAt,
        action,
        ...fields,
      });
      if (!connected.current) return;
      if (data.viewerId !== viewer || data.task.id !== id) throw Error("unavailable");
      host.setQueryData(["task", viewer, id], data);
      if (draftKey) setDrafts((all) => (all[draftKey] === drafts[draftKey] ? { ...all, [draftKey]: "" } : all));
      setResult({ id });
    } catch (error) {
      setResult({ id, error: (error as Error).message || "unavailable" });
    } finally {
      // The host may have applied an action even when its response was lost.
      // Only reads are retried. Re-enabling the queries rechecks both views.
      void host.invalidateQueries();
      sending.current = false;
      setBusy(false);
    }
  }

  if (!active) return null;
  const showing = expanded && !!id;
  const changed = !!selection && !id && list.isSuccess;
  return (
    <main className="task-workspace guest-tasks">
      <div className="task-split" data-details={showing}>
        <aside className="task-list">
          <div className="task-tabs" role="group" aria-label={t("任务范围", "Task scope")}>
            {(["mine", "team"] as const).map((value) => (
              <button
                key={value}
                aria-pressed={scope === value}
                disabled={busy}
                onClick={() => {
                  if (value === scope) return;
                  setScope(value);
                  select(undefined);
                  expand(false);
                }}
              >
                {value === "mine" ? t("我的任务", "My tasks") : t("团队任务", "Team tasks")}
              </button>
            ))}
            <button aria-label={t("刷新任务", "Refresh tasks")} disabled={busy || list.isFetching} onClick={refresh}>
              <Icon name="refresh" size={16} />
            </button>
          </div>
          {list.isError ? (
            <p role="alert">
              {t("未能获取任务。请检查连接与权限，再刷新。", "Cannot load tasks. Check access and refresh.")}
            </p>
          ) : list.isPending ? (
            <p role="status">{t("正在同步…", "Syncing…")}</p>
          ) : !tasks.length ? (
            <p>
              {scope === "mine"
                ? t("还没有分配给你的任务。", "No tasks assigned to you yet.")
                : t("暂无可见的团队任务。", "No team tasks available.")}
            </p>
          ) : (
            <div className="task-rows">
              {tasks.map((task) => (
                <button
                  key={task.id}
                  className="task-row"
                  aria-pressed={id === task.id}
                  disabled={busy}
                  onClick={() => {
                    select(task.id);
                    expand(true);
                  }}
                >
                  <span>
                    <strong>
                      #{task.number} {task.title}
                    </strong>
                    <small>
                      <Stage task={task} />
                      {task.dueDate && <time>{task.dueDate}</time>}
                    </small>
                    <small>{task.assignee?.name ?? t("未分配", "Unassigned")}</small>
                  </span>
                </button>
              ))}
              {list.hasNextPage && (
                <button disabled={busy || list.isFetching} onClick={() => void list.fetchNextPage()}>
                  {t("加载更多任务", "Load more tasks")}
                </button>
              )}
            </div>
          )}
          {changed && <p role="status">{t("任务已移出当前范围。", "This task is no longer in this view.")}</p>}
        </aside>
        <article
          className="task-detail"
          key={id}
          onFocusCapture={() => {
            if (id) select(id);
          }}
        >
          <div className="guest-task-head">
            <button className="task-back" onClick={() => expand(false)}>
              <Icon name="chevronLeft" size={16} />
              {t("任务列表", "Task list")}
            </button>
            {id && (
              <button
                disabled={busy || detail.isFetching}
                onClick={refresh}
                aria-label={t("刷新详情", "Refresh details")}
              >
                <Icon name="refresh" size={16} />
              </button>
            )}
          </div>
          {id &&
            result &&
            result.id === id &&
            (result.error ? (
              <p role="alert">
                {result.error === "invalid"
                  ? t(
                      "请使用纯文字，避开网址、密钥、本机路径、命令和 @ 提及。",
                      "Use plain text without links, secrets, local paths, commands or mentions.",
                    )
                  : t(
                      "更新未确认。请核对最新状态、讨论和权限，再决定是否重试。",
                      "Update unconfirmed. Check the status, discussion and access before retrying.",
                    )}
              </p>
            ) : (
              <p role="status">{t("已同步到团队。", "Synced with the team.")}</p>
            ))}
          {!id ? (
            <div className="task-placeholder">
              {t("从列表选择一项任务，查看详情和讨论。", "Choose a task to see details and discussion.")}
            </div>
          ) : detail.isError ? (
            <p role="alert">
              {t("任务详情不可用。请检查权限并刷新。", "Task unavailable. Check your access and refresh.")}
            </p>
          ) : detail.data ? (
            <TaskDetail
              key={detail.data.task.updatedAt}
              data={detail.data}
              t={t}
              busy={busy}
              write={write}
              drafts={drafts}
              setDrafts={setDrafts}
            />
          ) : (
            <p role="status">{t("正在同步…", "Syncing…")}</p>
          )}
        </article>
      </div>
    </main>
  );
}

type Intent = "comment" | "submit" | "return" | "accept";

function TaskDetail({
  data,
  t,
  busy,
  write,
  drafts,
  setDrafts,
}: {
  data: GuestTaskDetail;
  t: Words;
  busy: boolean;
  write: (request: Write) => void;
  drafts: Drafts;
  setDrafts: Dispatch<SetStateAction<Drafts>>;
}) {
  const { task, comments, viewerId } = data;
  const { t: translate } = useTranslation();
  const allowed = (action: GuestAction) => task.actions.includes(action);
  const [choice, setIntent] = useState<Intent>();
  const intent = choice && allowed(choice) ? choice : undefined;
  const mode = intent ?? (allowed("comment") ? "comment" : undefined);
  const withText = mode === "comment" || mode === "return" || (mode === "submit" && allowed("comment"));
  const key = JSON.stringify([viewerId, task.id, mode]);
  const draft = drafts[key] ?? "";
  const text = draft.trim();
  const checked = task.criteria.filter((c) => c.done).length;
  const labels = {
    submit: t("完成并提交验收", "Submit for review"),
    return: t("退回重做", "Return for changes"),
    accept: t("通过验收", "Accept work"),
    comment: t("发送反馈", "Post feedback"),
  };
  return (
    <>
      <div className="task-meta">
        <span>#{task.number}</span>
        <Stage task={task} />
        <span data-priority={task.priority}>{translate(`issues.priority.${task.priority}`)}</span>
        {!task.actions.length && <span>{t("只读", "Read only")}</span>}
      </div>
      <h3>{task.title}</h3>
      <div className="task-facts">
        <span>
          {t("下发人", "Assigned by")}
          <b>{task.assignedBy?.name || "—"}</b>
        </span>
        <span>
          {t("负责人", "Assignee")}
          <b>{task.assignee?.name || t("未分配", "Unassigned")}</b>
        </span>
        <span>
          {t("截止日期", "Due date")}
          <b>{task.dueDate || "—"}</b>
        </span>
      </div>
      {task.description && <p className="task-text">{task.description}</p>}
      <section className="task-panel">
        <h4>
          {t("验收标准", "Acceptance criteria")}{" "}
          <small>
            {checked} / {task.criteria.length}
          </small>
        </h4>
        {task.criteria.length > 0 ? (
          <>
            <progress aria-label={t("验收进度", "Criteria completed")} max={task.criteria.length} value={checked} />
            {task.criteria.map((item) => (
              <label className="task-check" data-done={item.done} key={item.id}>
                <input
                  type="checkbox"
                  checked={item.done}
                  disabled={busy || !allowed("criterion") || item.hidden}
                  onChange={() =>
                    write({
                      action: "criterion",
                      fields: {
                        criterionId: item.id,
                        done: item.done ? "0" : "1",
                        text: item.text,
                      },
                    })
                  }
                />
                <span>{item.text}</span>
              </label>
            ))}
          </>
        ) : (
          <p>{t("尚未约定验收标准。", "No criteria yet.")}</p>
        )}
      </section>
      {!intent && (
        <div className="task-actions">
          {allowed("start") && (
            <button className="guest-primary" disabled={busy} onClick={() => write({ action: "start" })}>
              {t("开始处理", "Start work")}
            </button>
          )}
          {(["submit", "accept", "return"] as const).map(
            (action) =>
              allowed(action) && (
                <button
                  key={action}
                  className={action === "return" ? "" : "guest-primary"}
                  disabled={busy}
                  onClick={() => setIntent(action)}
                >
                  {labels[action]}
                </button>
              ),
          )}
        </div>
      )}
      {mode && allowed(mode) && (
        <form
          className="guest-task-form"
          onSubmit={(event) => {
            event.preventDefault();
            if (busy || ((mode === "return" || mode === "comment") && !text)) return;
            write({
              action: mode,
              ...(withText ? { fields: text ? { text } : {}, draftKey: key } : {}),
            });
          }}
        >
          {!withText ? (
            <strong>
              {mode === "accept"
                ? t("确认验收通过并完成任务？", "Accept this work and mark the task done?")
                : t("确认提交给下发人验收？", "Send this task to the person who assigned it for review?")}
            </strong>
          ) : (
            <label>
              {mode === "return"
                ? t("需要重做的内容（必填）", "Required changes (required)")
                : mode === "submit"
                  ? t("交付说明（可选）", "Delivery note (optional)")
                  : t("给团队反馈", "Team feedback")}
              <textarea
                disabled={busy}
                rows={3}
                maxLength={2000}
                required={mode !== "submit"}
                value={draft}
                placeholder={t("发送纯文字到任务讨论", "Post plain text to the task discussion")}
                onChange={(event) => {
                  const next = event.target.value;
                  setDrafts((all) => ({ ...all, [key]: next }));
                }}
              />
            </label>
          )}
          <div>
            {intent && (
              <button type="button" disabled={busy} onClick={() => setIntent(undefined)}>
                {t("取消", "Cancel")}
              </button>
            )}
            <button
              type="submit"
              className="guest-primary"
              disabled={busy || ((mode === "return" || mode === "comment") && !text)}
            >
              {busy ? t("同步中…", "Syncing…") : intent ? t("确认", "Confirm") + " · " + labels[mode] : labels[mode]}
            </button>
          </div>
        </form>
      )}
      <section className="task-panel">
        <h4>
          {t("任务讨论", "Task discussion")} <small>{t("最近 10 条", "Latest 10")}</small>
        </h4>
        {comments.map((comment) => (
          <div key={comment.id} className="guest-task-comment">
            <div className="task-event">
              <b>{comment.author.name}</b>
              <time dateTime={comment.createdAt}>{new Date(comment.createdAt).toLocaleString()}</time>
            </div>
            <p className="task-text">{comment.text}</p>
          </div>
        ))}
        {!comments.length && <p>{t("还没有人发言。", "No comments yet.")}</p>}
      </section>
    </>
  );
}
