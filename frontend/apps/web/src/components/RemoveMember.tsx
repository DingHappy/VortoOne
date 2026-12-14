import { type Person, usePeople, useRemovalPreview, useRemoveMember } from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import { removalLines } from "@vortoone/client/lib/removal";
import { Alert, Avatar, Button, Checkbox, Dialog, DialogBody, DialogFooter, Select } from "@vortoone/ui";
import { useNavigate } from "@tanstack/react-router";
import { createContext, type ReactNode, useContext, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { LoadingList } from "@/components/Loading";
import { useOrg } from "@/components/org-context";
import { useToast } from "@/lib/toast";

/**
 * "Remover do workspace" (or "Sair do workspace" on one's own row): says what goes with the person, as the server
 * reads it (`GET …/members/{userId}/removal`, refused as the removal would be), then removes them. Removing someone
 * else can name a successor who takes over their team work (docs/DEPARTURE_HANDOVER.md); leaving can't.
 */
export function RemoveMemberDialog({
  person,
  onClose,
}: {
  person: Pick<Person, "userId" | "name"> | null;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const { org, me } = useOrg();
  const toast = useToast();
  const navigate = useNavigate();
  const remove = useRemoveMember(org.id);
  const mine = person?.userId === me.user.id;
  const [heir, setHeir] = useState(NO_HEIR);
  // Their Drive goes to the successor only when ticked; unticked by default (docs/DEPARTURE_HANDOVER.md).
  const [drive, setDrive] = useState(false);
  useEffect(() => {
    setHeir(NO_HEIR);
    setDrive(false);
  }, [person?.userId]);
  const people = usePeople(org.id);
  const heirs = (people.data ?? []).filter((p) => p.userId !== person?.userId);
  const preview = useRemovalPreview(org.id, person?.userId ?? null, mine ? "" : heir);
  const name = person?.name ?? "";
  const p = preview.data;
  const handsDrive = !mine && heir !== NO_HEIR && drive;
  const lines = p ? removalLines(t, p, { name, org: org.name, mine, meId: me.user.id, drive: handsDrive }) : [];
  const confirm = () => {
    if (!person) return;
    remove.mutate({ userId: person.userId, heir: mine ? undefined : heir || undefined, drive: handsDrive }, {
      onSuccess: (result) => {
        onClose();
        if (result && result.handover && result.handover.failed.length > 0)
          toast.show(t("members.remove.handover.failed", { name }), "error");
        if (mine) {
          toast.show(t("members.remove.left", { org: org.name }));
          void navigate({ to: "/", replace: true });
        } else {
          // Agents left without that person's plan: the first one's "Quem pensa", one click away.
          const lost = p?.losePlan[0];
          toast.show(
            t("members.remove.done", { name, org: org.name }),
            "success",
            lost && {
              label: t("usageCard.chooseBrain"),
              run: () =>
                void navigate({
                  to: "/org/$orgId/agents/$agentId",
                  params: { orgId: org.id, agentId: lost.id },
                  search: { tab: "settings", sec: "brain", brain: "switch" },
                }),
            },
          );
        }
      },
      onError: (e) => toast.show(errorText(t, e), "error"),
    });
  };
  return (
    <Dialog
      open={person !== null}
      onOpenChange={(o) => !o && onClose()}
      title={
        mine ? t("members.remove.leaveTitle", { org: org.name }) : t("members.remove.title", { name, org: org.name })
      }
      closeLabel={t("common.close")}
      width={480}
    >
      <DialogBody>
        {!mine && (
          <div className="members-remove__heir">
            <Select
              aria-label={t("members.remove.handover.label")}
              value={heir}
              onValueChange={setHeir}
              options={[
                { value: NO_HEIR, label: t("members.remove.handover.none") },
                ...heirs.map((p) => ({
                  value: p.userId,
                  label: p.userId === me.user.id ? t("members.remove.you") : p.name,
                  leading: <Avatar kind="person" size="sm" name={p.name} imageUrl={p.image} />,
                })),
              ]}
            />
            <p className="members-remove__help">{t("members.remove.handover.help")}</p>
            {heir !== NO_HEIR && (p?.driveFiles ?? 0) > 0 && (
              <span className="members-remove__drive">
                <Checkbox id="members-remove-drive" checked={drive} onCheckedChange={(on) => setDrive(on === true)} />
                <label htmlFor="members-remove-drive">
                  {t("members.remove.handover.drive", { count: p?.driveFiles ?? 0 })}
                </label>
              </span>
            )}
          </div>
        )}
        {preview.isLoading && <LoadingList count={3} />}
        {preview.error && <Alert>{errorText(t, preview.error)}</Alert>}
        {lines.length > 0 && (
          <ul className="members-remove__lines">
            {lines.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        )}
      </DialogBody>
      <DialogFooter>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
        <Button variant="danger" disabled={!p} loading={remove.isPending} onClick={confirm}>
          {mine ? t("members.remove.confirmLeave", { org: org.name }) : t("members.remove.confirm", { name })}
        </Button>
      </DialogFooter>
    </Dialog>
  );
}

/** The successor picker's "no one": remove without handing anything over, as before. */
const NO_HEIR = "";

type Removing = Pick<Person, "userId" | "name">;
const RemoveContext = createContext<((person: Removing) => void) | null>(null);

/** Opens "Remover do workspace" (or "Sair") for a person; null outside the workspace shell. */
export const useRemoveMemberDialog = () => useContext(RemoveContext);

/** One removal dialog for the workspace: Members, a person's card and their right click open it. */
export function RemoveMemberProvider({ children }: { children: ReactNode }) {
  const [person, setPerson] = useState<Removing | null>(null);
  const open = useMemo(() => (p: Removing) => setPerson({ userId: p.userId, name: p.name }), []);
  return (
    <RemoveContext.Provider value={open}>
      {children}
      <RemoveMemberDialog person={person} onClose={() => setPerson(null)} />
    </RemoveContext.Provider>
  );
}
