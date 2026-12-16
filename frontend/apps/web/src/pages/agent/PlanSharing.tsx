import { type Agent, keys, useApi } from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import { Button, Checkbox, Dialog, DialogBody, DialogFooter, Switch } from "@vortoone/ui";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useId, useState } from "react";
import { useTranslation } from "react-i18next";
import { useOrg } from "@/components/org-context";
import { useToast } from "@/lib/toast";

/**
 * An agent on the owner's personal subscription (Claude Code and other local harnesses) answers only the owner
 * until the owner shares it (ADR-038 §10). Turning it on first asks the owner to confirm the plan allows it.
 * Only shown when the server says this viewer may change it (`canManagePlanSharing`).
 */
export function PlanSharing({ agent }: { agent: Pick<Agent, "id" | "planShared"> }) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const api = useApi();
  const queryClient = useQueryClient();
  const toast = useToast();
  const id = useId();
  const [asking, setAsking] = useState(false);
  const [agreed, setAgreed] = useState(false);
  const shared = agent.planShared === true;
  const save = useMutation({
    meta: { silent: true },
    mutationFn: (on: boolean) =>
      api.agents.setPlanSharing(org.id, agent.id, on ? { shared: true, acknowledged: true } : { shared: false }),
    onSuccess: (current) => {
      void queryClient.invalidateQueries({ queryKey: keys.agents(org.id) });
      setAsking(false);
      toast.show(t(current.planShared ? "agentPage.planSharing.shared" : "agentPage.planSharing.unshared"));
    },
  });

  return (
    <div className="stack-4">
      <strong id={`${id}-title`}>{t("agentPage.planSharing.title")}</strong>
      <label htmlFor={id}>
        <Switch
          id={id}
          checked={shared}
          disabled={save.isPending}
          aria-describedby={`${id}-help`}
          onCheckedChange={(on) => {
            save.reset();
            if (on) {
              setAgreed(false);
              setAsking(true);
            } else {
              save.mutate(false);
            }
          }}
        />{" "}
        {t("agentPage.planSharing.label")}
      </label>
      <p id={`${id}-help`} className="small muted">
        {t(shared ? "agentPage.planSharing.on" : "agentPage.planSharing.off")}
      </p>
      {!asking && save.isError && <p role="alert">{errorText(t, save.error)}</p>}
      <Dialog
        open={asking}
        onOpenChange={(next) => {
          if (!save.isPending) setAsking(next);
        }}
        title={t("agentPage.planSharing.dialogTitle")}
        closeLabel={t("common.close")}
        width={480}
      >
        <DialogBody>
          <div className="ac-form">
            <p>{t("agentPage.planSharing.dialogBody")}</p>
            <label htmlFor={`${id}-terms`}>
              <Checkbox
                id={`${id}-terms`}
                checked={agreed}
                disabled={save.isPending}
                onCheckedChange={(on) => setAgreed(on === true)}
              />{" "}
              {t("agentPage.planSharing.terms")}
            </label>
            {save.isError && <p role="alert">{errorText(t, save.error)}</p>}
          </div>
        </DialogBody>
        <DialogFooter>
          <Button onClick={() => setAsking(false)} disabled={save.isPending}>
            {t("common.cancel")}
          </Button>
          <Button variant="primary" loading={save.isPending} disabled={!agreed} onClick={() => save.mutate(true)}>
            {t("agentPage.planSharing.confirm")}
          </Button>
        </DialogFooter>
      </Dialog>
    </div>
  );
}
