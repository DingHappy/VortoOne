import { useTeamPermissionsMatrix } from "@vortoone/client";
import { Alert, Button, Card, CardHeader, Chip } from "@vortoone/ui";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useOrg } from "@/components/org-context";

type MatrixTab = "roles" | "channels" | "agents" | "wiki" | "audits";

/**
 * 团队统一权限矩阵（Owner 只读总览）：
 * 一屏查看 身份组 × 频道可见性 × AI 专员权限 × Wiki 空间 ACL 及最近权限变更审计。
 */
export function TeamPermissionsMatrixCard() {
  const { i18n } = useTranslation();
  const zh = i18n.language.toLowerCase().startsWith("zh");
  const { org } = useOrg();
  const isOwner = !org.deletion && org.role === "owner";
  const [tab, setTab] = useState<MatrixTab>("wiki");
  const matrixQuery = useTeamPermissionsMatrix(org.id, isOwner);

  if (!isOwner) return null;

  const data = matrixQuery.data;
  const roleName = (id: string) => data?.roles.find((r) => r.id === id)?.name ?? id;
  const memberName = (id: string) => data?.members.find((m) => m.id === id)?.name ?? id;

  const formatAcl = (acl: { roleIds: string[]; userIds: string[] } | null) => {
    if (!acl) return zh ? "全员" : "Everyone";
    const parts = [...acl.roleIds.map((id) => `@${roleName(id)}`), ...acl.userIds.map(memberName)];
    return parts.length > 0 ? parts.join("、") : zh ? "仅所有者" : "Owner only";
  };

  return (
    <Card aria-labelledby="team-matrix-title" style={{ marginTop: 16 }}>
      <CardHeader
        id="team-matrix-title"
        icon="lock"
        title={zh ? "团队统一权限矩阵" : "Team Permissions Matrix"}
        subtitle={
          zh
            ? "集中审计身份组、频道、AI 专员与 Wiki 知识库空间的访问和编辑边界。"
            : "Central overview of roles, channels, AI specialists, Wiki spaces, and recent permission audits."
        }
        action={
          <Button size="sm" loading={matrixQuery.isFetching} onClick={() => matrixQuery.refetch()}>
            {zh ? "刷新" : "Refresh"}
          </Button>
        }
      />

      <div className="row" style={{ gap: 6, flexWrap: "wrap", padding: "0 16px 12px" }}>
        {(
          [
            ["wiki", zh ? `Wiki 空间 (${data?.wikiFolders.length ?? 0})` : `Wiki (${data?.wikiFolders.length ?? 0})`],
            ["roles", zh ? `身份组 (${data?.roles.length ?? 0})` : `Roles (${data?.roles.length ?? 0})`],
            ["channels", zh ? `频道 (${data?.channels.length ?? 0})` : `Channels (${data?.channels.length ?? 0})`],
            ["agents", zh ? `AI 专员 (${data?.agents.length ?? 0})` : `Agents (${data?.agents.length ?? 0})`],
            ["audits", zh ? `权限审计 (${data?.recentAudits.length ?? 0})` : `Audits (${data?.recentAudits.length ?? 0})`],
          ] as const
        ).map(([key, label]) => (
          <Button
            key={key}
            size="sm"
            variant={tab === key ? "primary" : "ghost"}
            onClick={() => setTab(key)}
          >
            {label}
          </Button>
        ))}
      </div>

      <div style={{ padding: "0 16px 16px" }}>
        {matrixQuery.isLoading && <p className="small muted">{zh ? "正在汇总权限矩阵…" : "Loading matrix…"}</p>}
        {matrixQuery.isError && (
          <Alert tone="danger">{zh ? "暂时无法加载团队权限矩阵" : "Failed to load team permissions matrix"}</Alert>
        )}

        {data && tab === "wiki" && (
          <div style={{ display: "grid", gap: 8 }}>
            <div className="row small muted" style={{ gap: 12, flexWrap: "wrap" }}>
              <span>{zh ? `总页面：${data.wikiSummary.totalPages}` : `Total pages: ${data.wikiSummary.totalPages}`}</span>
              <span>{zh ? `受限页面：${data.wikiSummary.restrictedPages}` : `Restricted: ${data.wikiSummary.restrictedPages}`}</span>
              <span>
                {zh
                  ? `开放给 Agent：${data.wikiSummary.agentEnabledPages}`
                  : `Agent-readable: ${data.wikiSummary.agentEnabledPages}`}
              </span>
            </div>
            {data.wikiFolders.length === 0 ? (
              <p className="small muted">{zh ? "还没有 Wiki 页面或文件夹权限规则。" : "No Wiki folders yet."}</p>
            ) : (
              data.wikiFolders.map((f) => (
                <div
                  key={f.folder || "__root__"}
                  className="row small"
                  style={{
                    justifyContent: "space-between",
                    gap: 8,
                    padding: "8px 10px",
                    borderRadius: 8,
                    background: "var(--surface-2, rgba(128,128,128,0.06))",
                    flexWrap: "wrap",
                  }}
                >
                  <div className="row" style={{ gap: 6, alignItems: "center" }}>
                    <strong>{f.folder || (zh ? "（根目录）" : "(Root)")}</strong>
                    <Chip tone="neutral">{zh ? `${f.pageCount} 页` : `${f.pageCount} pages`}</Chip>
                    {f.restricted && <Chip tone="waiting">{zh ? "受控空间" : "Restricted"}</Chip>}
                  </div>
                  <div className="row muted" style={{ gap: 10, flexWrap: "wrap" }}>
                    <span>{zh ? `可见：${formatAcl(f.audience)}` : `View: ${formatAcl(f.audience)}`}</span>
                    <span>
                      {zh
                        ? `编辑：${f.editors ? formatAcl(f.editors) : "所有可写成员"}`
                        : `Edit: ${f.editors ? formatAcl(f.editors) : "All writers"}`}
                    </span>
                  </div>
                </div>
              ))
            )}
          </div>
        )}

        {data && tab === "roles" && (
          <div style={{ display: "grid", gap: 8 }}>
            {data.roles.map((r) => (
              <div
                key={r.id}
                className="row small"
                style={{
                  justifyContent: "space-between",
                  gap: 8,
                  padding: "8px 10px",
                  borderRadius: 8,
                  background: "var(--surface-2, rgba(128,128,128,0.06))",
                  flexWrap: "wrap",
                }}
              >
                <div className="row" style={{ gap: 6, alignItems: "center" }}>
                  <strong>{r.name}</strong>
                  <Chip tone="neutral">{zh ? `${r.memberCount} 人` : `${r.memberCount} members`}</Chip>
                </div>
                <div className="row muted" style={{ gap: 10 }}>
                  <span>{zh ? `权限项：${r.permissions.length}` : `Permissions: ${r.permissions.length}`}</span>
                  <span>{zh ? `行动级别：${r.act}` : `Act: ${r.act}`}</span>
                </div>
              </div>
            ))}
          </div>
        )}

        {data && tab === "channels" && (
          <div style={{ display: "grid", gap: 8 }}>
            {data.channels.length === 0 ? (
              <p className="small muted">{zh ? "还没有活跃团队频道。" : "No active channels."}</p>
            ) : (
              data.channels.map((c) => (
                <div
                  key={c.id}
                  className="row small"
                  style={{
                    justifyContent: "space-between",
                    gap: 8,
                    padding: "8px 10px",
                    borderRadius: 8,
                    background: "var(--surface-2, rgba(128,128,128,0.06))",
                    flexWrap: "wrap",
                  }}
                >
                  <div className="row" style={{ gap: 6, alignItems: "center" }}>
                    <strong>#{c.name}</strong>
                    <Chip tone={c.visibility === "public" ? "neutral" : "waiting"}>{c.visibility}</Chip>
                  </div>
                  <div className="row muted" style={{ gap: 10 }}>
                    <span>{zh ? `${c.memberCount} 成员` : `${c.memberCount} members`}</span>
                    {c.audienceRoleIds.length > 0 && (
                      <span>{zh ? `身份组：${c.audienceRoleIds.map(roleName).join("、")}` : `Roles: ${c.audienceRoleIds.map(roleName).join(", ")}`}</span>
                    )}
                    {c.agentHandles.length > 0 && <span>{`Agents: ${c.agentHandles.join(", ")}`}</span>}
                  </div>
                </div>
              ))
            )}
          </div>
        )}

        {data && tab === "agents" && (
          <div style={{ display: "grid", gap: 8 }}>
            {data.agents.map((a) => (
              <div
                key={a.id}
                className="row small"
                style={{
                  justifyContent: "space-between",
                  gap: 8,
                  padding: "8px 10px",
                  borderRadius: 8,
                  background: "var(--surface-2, rgba(128,128,128,0.06))",
                  flexWrap: "wrap",
                }}
              >
                <div className="row" style={{ gap: 6, alignItems: "center" }}>
                  <strong>{a.name}</strong>
                  <span className="muted">@{a.handle}</span>
                  {a.engine && <Chip tone="neutral">{a.engine}</Chip>}
                </div>
                <Chip tone={a.audienceMode === "everyone" ? "done" : "waiting"}>
                  {a.audienceMode === "everyone"
                    ? zh
                      ? "全员可用"
                      : "Everyone"
                    : a.audienceMode === "restricted"
                      ? zh
                        ? "按身份组/成员受限"
                        : "Restricted"
                      : zh
                        ? "仅所有者"
                        : "Owner only"}
                </Chip>
              </div>
            ))}
          </div>
        )}

        {data && tab === "audits" && (
          <div style={{ display: "grid", gap: 6 }}>
            {data.recentAudits.length === 0 ? (
              <p className="small muted">{zh ? "暂无权限变更审计记录。" : "No permission audit records yet."}</p>
            ) : (
              data.recentAudits.map((a, idx) => (
                <div
                  key={`${a.at}-${idx}`}
                  className="row small"
                  style={{
                    justifyContent: "space-between",
                    gap: 8,
                    padding: "6px 10px",
                    borderRadius: 8,
                    background: "var(--surface-2, rgba(128,128,128,0.06))",
                    flexWrap: "wrap",
                  }}
                >
                  <span>
                    <strong>{a.operation}</strong>
                    {a.target ? ` · ${a.target}` : ""}
                  </span>
                  <span className="muted">{a.at ? a.at.slice(0, 19).replace("T", " ") : ""}</span>
                </div>
              ))
            )}
          </div>
        )}
      </div>
    </Card>
  );
}
