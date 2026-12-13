import { useMutation } from "@tanstack/react-query";
import { ApiError, type DeliveryPlan, useApi } from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import { Button, Dialog, DialogBody, DialogFooter, type ButtonProps } from "@vortoone/ui";
import { useState } from "react";
import { useTranslation } from "react-i18next";

interface Props extends Pick<ButtonProps, "size" | "variant" | "disabled" | "loading"> {
  orgId: string;
  project: string;
  branch: string;
  head?: string;
  /** 读去向的方式；交付卡用自己的接口（有批准权限的成员也能读），默认走项目分支接口（只给所有者）。 */
  plan?: () => Promise<DeliveryPlan>;
  onConfirm: (confirmation: string) => void;
}

/** Read the actual target on demand, never for every old channel message. */
export function DeliveryAction(props: Props) {
  return <DeliveryPreview key={JSON.stringify([props.orgId, props.project, props.branch, props.head])} {...props} />;
}

function DeliveryPreview({ orgId, project, branch, head, plan: readPlan, onConfirm, ...button }: Props) {
  const { t, i18n } = useTranslation();
  const api = useApi();
  const [open, setOpen] = useState(false);
  const preview = useMutation({ mutationFn: () => readPlan ? readPlan() : api.approvals.deliveryPlan(orgId, project, branch) });
  const plan = preview.data;
  // Older servers can return an ordinary branch list. Never guess a delivery mode.
  const valid = plan && (plan.mode === "local_merge" || plan.mode === "pull_request") &&
    plan.base && plan.branch === branch && plan.head && (!head || plan.head === head) &&
    /^[a-f0-9]{64}$/.test(plan.confirmation);
  const local = plan?.mode === "local_merge";
  const title = t("channelMessageTask.deliveryTarget");
  const error = preview.error;
  const reason = error instanceof ApiError && error.code === "delivery_target_unavailable"
    ? i18n.language.startsWith("zh") ? error.message : t("channelMessageTask.targetUnavailable")
    : error instanceof ApiError && error.code === "delivery.owner_local_merge"
    ? t("channelMessageTask.localMergeOwner")
    : error ? errorText(t, error, i18n.language) : t("channelMessageTask.targetUnavailable");
  return (
    <>
      <Button type="button" {...button} aria-haspopup="dialog" onClick={() => {
        preview.mutate();
        setOpen(true);
      }}>
        {title}
      </Button>
      <Dialog open={open} onOpenChange={setOpen} width={440} closeLabel={t("common.close")}
        title={title} description={project}>
        <DialogBody>
          {preview.isPending ? (
            <p role="status">{t("channelMessageTask.checkingTarget")}</p>
          ) : !valid ? (
            <p role="alert">{reason}</p>
          ) : (
            <div style={{ display: "grid", gap: 12, overflowWrap: "anywhere" }}>
              <code dir="ltr">{branch} · {plan.head.slice(0, 10)} → {plan.base}</code>
              <p>{t(local ? "channelMessageTask.localTarget" : "channelMessageTask.remoteTarget", { base: plan.base })}</p>
            </div>
          )}
        </DialogBody>
        <DialogFooter>
          <Button type="button" onClick={() => setOpen(false)}>{t("common.cancel")}</Button>
          {valid && (
            <Button type="button" variant="primary" disabled={button.disabled || button.loading} onClick={() => {
              setOpen(false);
              onConfirm(plan.confirmation);
            }}>
              {t(local ? "channelMessageTask.confirmMerge" : "channelMessageTask.confirmPush")}
            </Button>
          )}
        </DialogFooter>
      </Dialog>
    </>
  );
}
