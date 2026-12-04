import { createRequester, keys, useComputerSetup, useMachines } from "@vortoone/client";
import { can } from "@vortoone/client/lib/permissions";
import { Alert, Button, Card, CardHeader, Checkbox, Chip, Dialog, DialogFooter } from "@vortoone/ui";
import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import type { PrivatePreviewKind } from "../screen/private-browser-preview";
import { ComputerScreenPreview } from "./ComputerScreenPreview";
import { DEVICE_STATUS_POLL_MS } from "./devices/queries";
import { useOrg } from "./org-context";

type Pairing = { pairing_id: string; code: string; expires_at: number; home_instance_id: string };
const request = createRequester();

export function ConnectedComputerPairing() {
  const { org, me } = useOrg();
  const query = useQueryClient();
  const owner = org.role === "owner";
  const setup = useComputerSetup(org.id);
  const available = owner || setup.data?.memberPairing === true;
  const canPair = owner || can(org, "pair_computers");
  const canWatch =
    owner ||
    (["own_browsers", "own_computers", "control_browsers", "control_computers"] as const).some((permission) =>
      can(org, permission),
    );
  const canWatchDesktop =
    owner ||
    (["own_computers", "control_browsers", "control_computers"] as const).some((permission) => can(org, permission));
  const viewer = `${org.id}/${me.user.id}`;
  const [pairing, setPairing] = useState<Pairing | null>(null);
  const [watching, setWatching] = useState<{
    viewer: string;
    machine: string;
    kind: PrivatePreviewKind;
    allowControl?: boolean;
  } | null>(null);
  const [removing, setRemoving] = useState<{ id: string; name: string } | null>(null);
  const [legacy, setLegacy] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const machines = useMachines(org.id, available, (rows) => {
    const tracksSharing =
      canWatch &&
      rows?.some(
        (machine) =>
          typeof machine.browserPreviewAvailable === "boolean" ||
          (canWatchDesktop && typeof machine.desktopPreviewAvailable === "boolean"),
      );
    return pairing || tracksSharing ? 3000 : setup.data?.memberPairing ? DEVICE_STATUS_POLL_MS : false;
  });
  const active = useRef<AbortController | null>(null);
  const base = `/api/app/organizations/${encodeURIComponent(org.id)}`;
  useEffect(() => {
    setPairing(null);
    setWatching(null);
    setRemoving(null);
    setLegacy(false);
    setError("");
    setBusy(false);
    return () => active.current?.abort();
  }, [org.id, me.user.id]);
  useEffect(() => {
    if (!pairing) return;
    const timer = setTimeout(() => setPairing(null), Math.max(0, pairing.expires_at * 1000 - Date.now()));
    return () => clearTimeout(timer);
  }, [pairing]);
  if (!available) return null;

  async function act(operation: (signal: AbortSignal) => Promise<void>) {
    if (active.current) active.current.abort();
    const controller = new AbortController();
    active.current = controller;
    setBusy(true);
    setError("");
    try {
      await operation(controller.signal);
    } catch {
      if (!controller.signal.aborted) setError("请求未完成，请确认已认领这个家、使用安全连接，并刷新后重试。");
    } finally {
      if (active.current === controller) {
        active.current = null;
        setBusy(false);
      }
    }
  }

  const connectedRows = machines.data ?? [];
  const refresh = () =>
    Promise.all([machines.refetch(), query.invalidateQueries({ queryKey: keys.devices(org.id) })]);

  return (
    <Card aria-labelledby="sec-connected-computers">
      <CardHeader
        id="sec-connected-computers"
        icon="computer"
        title="电脑配对与画面共享"
        subtitle={
          canPair
            ? "生成配对码后，到目标电脑的 VortoOne 菜单「连接的电脑…」输入。"
            : owner
              ? undefined
              : "这里显示你自己配对的电脑；你当前的身份组无法生成配对码。"
        }
        action={
          <div className="row" style={{ gap: 8 }}>
            <Button size="sm" variant="ghost" disabled={busy} onClick={() => void refresh()}>
              刷新状态
            </Button>
            {canPair && (
              <Button
                size="sm"
                variant="primary"
                disabled={busy}
                onClick={() =>
                  void act(async (signal) => {
                    const result = await request<Pairing>(`${base}/computer-pairings`, {
                      json: { legacy_confirmed: owner && legacy },
                      signal,
                    });
                    if (!signal.aborted) setPairing(result);
                  })
                }
              >
                生成配对码
              </Button>
            )}
          </div>
        }
      />

      {owner && (
        <div style={{ display: "grid", gap: 4 }}>
          <label
            htmlFor="legacy-home-confirm"
            style={{ display: "inline-flex", alignItems: "center", gap: 8, fontSize: 13 }}
          >
            <Checkbox
              id="legacy-home-confirm"
              checked={legacy}
              disabled={busy || !!pairing}
              onCheckedChange={setLegacy}
            />
            <span>这是仍由我管理、仅使用所有者密钥登录的旧家</span>
          </label>
          <p className="small muted" style={{ margin: 0 }}>
            首次安装请先完成所有者认领；仅旧家需要勾选此确认。
          </p>
        </div>
      )}

      {pairing && (
        <div
          role="status"
          style={{
            display: "grid",
            gap: 6,
            padding: "12px 14px",
            borderRadius: "var(--radius-md)",
            background: "var(--sunken)",
            border: "1px solid var(--line)",
          }}
        >
          <div className="row" style={{ justifyContent: "space-between", alignItems: "center", gap: 8 }}>
            <span>
              配对码：<strong style={{ fontSize: 18, letterSpacing: "0.08em" }}>{pairing.code.match(/.{1,4}/g)?.join(" ")}</strong>
            </span>
            <Button
              size="sm"
              variant="ghost"
              disabled={busy}
              onClick={() =>
                void act(async (signal) => {
                  await request<void>(`${base}/computer-pairings/${encodeURIComponent(pairing.pairing_id)}`, {
                    method: "DELETE",
                    signal,
                  });
                  if (!signal.aborted) setPairing(null);
                })
              }
            >
              作废配对码
            </Button>
          </div>
          <p className="small muted" style={{ margin: 0 }}>
            5 分钟内有效、只能使用一次。重新生成会立即使旧码失效；请只在你核对过身份的本机窗口输入。
          </p>
          <p className="small muted" style={{ margin: 0 }}>
            家身份：<code>{pairing.home_instance_id}</code>
          </p>
        </div>
      )}

      {error && <Alert>{error}</Alert>}
      {machines.isError && <Alert>连接列表读取失败，请刷新重试。</Alert>}

      {connectedRows.length > 0 && (
        <div style={{ display: "grid", gap: 8 }}>
          {connectedRows.map((machine) => (
            <div
              key={machine.id}
              style={{
                display: "grid",
                gap: 8,
                padding: "10px 12px",
                borderRadius: "var(--radius-md)",
                border: "1px solid var(--line)",
              }}
            >
              <div
                className="row"
                style={{ justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8 }}
              >
                <div className="row" style={{ alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <strong>{machine.name}</strong>
                  <Chip tone={machine.online ? "done" : "neutral"}>{machine.online ? "已连接" : "未连接"}</Chip>
                  {canWatch && machine.online && !machines.isError && typeof machine.browserPreviewAvailable === "boolean" && (
                    <span className="small muted">
                      {machine.browserPreviewAvailable ? "浏览器画面已开放" : "等待本机开启分享"}
                    </span>
                  )}
                </div>
                <div className="row" style={{ alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                  {canWatch && machine.online && !machines.isError && machine.browserPreviewAvailable !== false && (
                    <Button
                      size="sm"
                      disabled={
                        busy ||
                        (watching?.viewer === viewer && watching.machine === machine.id && watching.kind === "browser")
                      }
                      onClick={() => setWatching({ viewer, machine: machine.id, kind: "browser" })}
                    >
                      查看浏览器画面
                    </Button>
                  )}
                  {canWatchDesktop && machine.online && !machines.isError && machine.desktopPreviewAvailable === true && (
                    <Button
                      size="sm"
                      disabled={
                        busy ||
                        (watching?.viewer === viewer && watching.machine === machine.id && watching.kind === "desktop")
                      }
                      onClick={() =>
                        setWatching({
                          viewer,
                          machine: machine.id,
                          kind: "desktop",
                          allowControl: machine.desktopControlAvailable === true,
                        })
                      }
                    >
                      查看桌面画面
                    </Button>
                  )}
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={busy}
                    onClick={() => setRemoving({ id: machine.id, name: machine.name })}
                  >
                    移除
                  </Button>
                </div>
              </div>
              {canWatch &&
                watching?.viewer === viewer &&
                watching.machine === machine.id &&
                (watching.kind === "browser" || canWatchDesktop) && (
                  <ComputerScreenPreview
                    key={watching.kind}
                    orgId={org.id}
                    machineId={machine.id}
                    name={machine.name}
                    kind={watching.kind}
                    allowControl={watching.allowControl === true}
                    close={() => setWatching(null)}
                  />
                )}
            </div>
          ))}
        </div>
      )}

      <Dialog
        open={!!removing}
        onOpenChange={(open) => !open && !busy && setRemoving(null)}
        title={removing ? `移除“${removing.name}”？` : ""}
        description="此授权将立即失效，重新使用需要在目标电脑上再次配对。"
        closeLabel="关闭"
        width={440}
      >
        <DialogFooter>
          <Button variant="ghost" disabled={busy} onClick={() => setRemoving(null)}>
            取消
          </Button>
          <Button
            variant="danger"
            loading={busy}
            disabled={busy}
            onClick={() => {
              if (!removing) return;
              const target = removing;
              if (watching?.machine === target.id) setWatching(null);
              void act(async (signal) => {
                await request<void>(`${base}/machines/${encodeURIComponent(target.id)}`, {
                  method: "DELETE",
                  signal,
                });
                if (!signal.aborted) {
                  setRemoving(null);
                  await refresh();
                }
              });
            }}
          >
            确认移除
          </Button>
        </DialogFooter>
      </Dialog>
    </Card>
  );
}
