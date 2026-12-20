import { Alert, Button, Chip } from "@vortoone/ui";
import { useEffect, useState } from "react";
import { guest } from "@/lib/desktop-guest";

type Trial = {
  hostname: string | null;
  address: string | null;
  revision: number;
  checked: boolean;
};
type Action = "allocate" | "change" | "check" | "release";

function request(
  operation: "status" | Action,
  hostname?: string,
  signal?: AbortSignal,
) {
  return guest<Trial>(
    "ddns-preview",
    { operation, ...(hostname ? { hostname } : {}) },
    signal,
  );
}

/** The trial never submits the address form or creates a member invitation. */
export function DdnsPreview({ zh }: { zh: boolean }) {
  const [state, setState] = useState<Trial>();
  const [pending, setPending] = useState<Action>();
  const [last, setLast] = useState<Action>();
  const [error, setError] = useState("");
  const [confirm, setConfirm] = useState(false);
  const [refresh, setRefresh] = useState(0);

  useEffect(() => {
    const ctrl = new AbortController();
    void request("status", undefined, ctrl.signal).then(
      (result) => {
        if (!ctrl.signal.aborted) setState(result);
      },
      () => {
        if (!ctrl.signal.aborted)
          setError(
            zh
              ? "未能读取本机测试域名。"
              : "Could not load the local test name.",
          );
      },
    );
    return () => ctrl.abort();
  }, [refresh, zh]);

  const run = async (action: Action) => {
    if (pending || !state) return;
    setError("");
    setPending(action);
    setConfirm(false);
    try {
      const result = await request(
        action,
        action === "allocate" ? undefined : (state.hostname ?? undefined),
      );
      setState(result);
      setLast(action);
    } catch (e) {
      setLast(undefined);
      const failed = (e as Error).message === "probe_failed";
      setError(
        failed
          ? zh
            ? "本机连接验证失败。请检查本机是否支持 IPv4 和 IPv6 回环访问。"
            : "Check that both IPv4 and IPv6 loopback connections are available."
          : zh
            ? "未能完成操作，已重新读取分配状态。"
            : "Action failed. Refreshing the assignment.",
      );
      setState(undefined);
      setRefresh((n) => n + 1);
    } finally {
      setPending(undefined);
    }
  };

  const name = state?.hostname;
  const checked = state?.checked && !pending;
  return (
    <div className="stack-4" style={{ gap: 10 }} aria-busy={!!pending}>
      <p className="small muted" style={{ margin: 0 }}>
        {zh
          ? "仅在这台电脑上分配测试域名。可以模拟 IP 变化，验证原域名能否重新连接。现有邀请和网络设置保持不变。"
          : "Test a changing IP with the same name on this computer. This leaves your invites and network settings untouched."}
      </p>
      {error && <Alert>{error}</Alert>}
      {!state ? (
        error ? (
          <Button
            size="sm"
            onClick={() => {
              setError("");
              setRefresh((n) => n + 1);
            }}
          >
            {zh ? "重试" : "Retry"}
          </Button>
        ) : (
          <span role="status">{zh ? "正在读取…" : "Checking…"}</span>
        )
      ) : name ? (
        <>
          <div
            className="row"
            style={{ gap: 8, flexWrap: "wrap", alignItems: "center" }}
          >
            <code style={{ overflowWrap: "anywhere", fontSize: 13 }}>
              {name}
            </code>
            <Chip tone="neutral">
              {zh ? "仅本机 · 不可邀请" : "Local only · No invites"}
            </Chip>
          </div>
          <div role="status" className="small">
            {pending ? (
              zh ? (
                "正在验证本机连接…"
              ) : (
                "Checking the local connection…"
              )
            ) : checked ? (
              <>
                {last === "change" &&
                  (zh
                    ? "IP 已切换，原域名重新连接成功。"
                    : "Reconnected at the same name after changing IP. ")}
                {zh
                  ? "HTTPS 和 WebSocket 验证通过"
                  : "HTTPS and WebSocket verified"}
                {" · "}
                {state.address === "::1" ? "IPv6" : "IPv4"}
              </>
            ) : state.address ? (
              zh ? (
                "已分配，可重新验证连接。"
              ) : (
                "Assigned. Run another connection check."
              )
            ) : zh ? (
              "域名已保留，重新验证即可续用。"
            ) : (
              "Name reserved. Check again to renew the local record."
            )}
          </div>
          {confirm && (
            <p className="small" style={{ margin: 0 }}>
              {zh
                ? "释放后无法恢复此测试域名。已配置的自建地址会保留。"
                : "This test name cannot be recovered. Your configured address will be kept."}
            </p>
          )}
          <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
            {confirm ? (
              <>
                <Button size="sm" onClick={() => setConfirm(false)}>
                  {zh ? "取消" : "Cancel"}
                </Button>
                <Button size="sm" onClick={() => void run("release")}>
                  {zh ? "确认释放" : "Confirm release"}
                </Button>
              </>
            ) : (
              <>
                <Button
                  variant="primary"
                  size="sm"
                  disabled={!!pending}
                  onClick={() => void run("change")}
                >
                  {zh ? "模拟更换 IP" : "Simulate IP change"}
                </Button>
                <Button
                  size="sm"
                  disabled={!!pending}
                  onClick={() => void run("check")}
                >
                  {zh ? "重新验证" : "Check again"}
                </Button>
                <Button
                  variant="ghost"
                  size="sm"
                  disabled={!!pending}
                  onClick={() => setConfirm(true)}
                >
                  {zh ? "释放测试域名" : "Release test name"}
                </Button>
              </>
            )}
          </div>
        </>
      ) : (
        <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
          <Button
            variant="primary"
            size="sm"
            loading={!!pending}
            onClick={() => void run("allocate")}
          >
            {zh ? "分配并验证测试域名" : "Assign and test a local name"}
          </Button>
          {last === "release" && (
            <span role="status" className="small">
              {zh ? "测试域名已释放" : "Test name released"}
            </span>
          )}
        </div>
      )}
    </div>
  );
}
