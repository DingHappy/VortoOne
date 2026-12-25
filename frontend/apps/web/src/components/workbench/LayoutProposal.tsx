import { useMe } from "@vortoone/client";
import { useMatch, useNavigate } from "@tanstack/react-router";
import { Alert, Button, Dialog, DialogBody, Icon } from "@vortoone/ui";
import { lazy, Suspense, useState } from "react";
import { useTranslation } from "react-i18next";
import { layoutKey, type WorkspaceLayout } from "./layout";
import { saveLayout } from "./use-layout";

const TaskPreview = lazy(async () => ({ default: (await import("./TaskWorkspace")).TaskPreview }));

export function LayoutProposal({ layout }: { layout: WorkspaceLayout }) {
  const me = useMe().data;
  const match = useMatch({ from: "/org/$orgId", shouldThrow: false });
  const desk = useMatch({ from: "/workbench/$deskId", shouldThrow: false });
  const org =
    me?.organizations.find((o) => o.id === match?.params.orgId) ??
    (desk && me?.organizations.length === 1 ? me.organizations[0] : undefined);
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [failed, setFailed] = useState(false);
  const navigate = useNavigate();
  const summary = (
    <div style={{ display: "grid", gap: 8, lineHeight: 1.6, overflowWrap: "anywhere" }}>
      <strong style={{ display: "flex", alignItems: "center", gap: 6 }}>
        <Icon name="grid" size={16} />
        {layout.title}
      </strong>
      <div>
        {t("workbench.board.form")} · {t(`workbench.board.${layout.view ?? "split"}`)}
        {" · "}
        {t("workbench.board.scope")} · {t(`workbench.board.${layout.scope}`)}
      </div>
      {layout.filters?.length ? (
        <div>
          {t("workbench.board.filters")} · {layout.filters.map((id) => t(`workbench.board.${id}`)).join(" + ")}
        </div>
      ) : null}
      <div style={{ color: "var(--muted)" }}>{layout.panels.map((id) => t(`workbench.board.${id}`)).join(" → ")}</div>
    </div>
  );
  if (!org || !me) return summary;
  function apply(surface: "team" | "personal") {
    if (!org || !me) return;
    if (!saveLayout(layoutKey(me.user.id, org.id, surface), layout)) return setFailed(true);
    setOpen(false);
    if (surface === "personal") void navigate({ to: "/workbench", search: { orgId: org.id } });
    else void navigate({ to: "/org/$orgId/team", params: { orgId: org.id }, search: { workspace: true } });
  }
  return (
    <>
      <div style={{ display: "grid", gap: 14, justifyItems: "start", padding: 12, color: "var(--ink)" }}>
        {summary}
        <Button size="sm" onClick={() => setOpen(true)}>
          {t("workbench.board.preview")}
        </Button>
      </div>
      <Dialog
        open={open}
        onOpenChange={setOpen}
        width={960}
        title={t("workbench.board.preview") + " · " + org.name}
        closeLabel={t("common.close")}
        actions={
          <>
            <Button onClick={() => apply("personal")}>{t("workbench.board.applyMine")}</Button>
            <Button variant="primary" onClick={() => apply("team")}>
              {t("workbench.board.applyTeam")}
            </Button>
          </>
        }
      >
        <DialogBody>
          {summary}
          {open && (
            <Suspense fallback={<p role="status">{t("workbench.launchpad.loading")}</p>}>
              <TaskPreview org={org} userId={me.user.id} layout={layout} />
            </Suspense>
          )}
          <small style={{ color: "var(--muted)" }}>{t("workbench.board.local")}</small>
          {failed && <Alert tone="danger">{t("workbench.board.saveError")}</Alert>}
        </DialogBody>
      </Dialog>
    </>
  );
}
