import { usePhoneKeyAction, usePhoneKeys } from "@vortoone/client";
import { formatShortDate } from "@vortoone/client/lib/format";
import { Button, Card, CardHeader } from "@vortoone/ui";
import { useTranslation } from "react-i18next";
import { useOrg } from "@/components/org-context";
import { useToast } from "@/lib/toast";

/**
 * The owner's phones (Configurações › Notificações): a new phone that signed in asks for write keys, and the owner
 * approves them here after checking the code matches the phone's. Approving trusts that pair of keys, so the same phone
 * signing in again needs no new approval; removing a trusted phone stops its next write. Shown only when there is
 * something to decide or a trusted phone to remove.
 */
export function PhoneKeysCard() {
  const { t, i18n } = useTranslation();
  const { org } = useOrg();
  const toast = useToast();
  const owner = org.role === "owner";
  const keys = usePhoneKeys(org.id, owner);
  const { decide, remove } = usePhoneKeyAction(org.id);
  const failed = () => toast.show(t("phoneKeys.failed"), "error");
  const data = keys.data;
  if (!owner || !data || (data.pending.length === 0 && data.trusted.length === 0)) return null;
  const date = (seconds: number) => formatShortDate(i18n.language, new Date(seconds * 1000).toISOString());

  return (
    <Card aria-labelledby="phone-keys">
      <CardHeader id="phone-keys" icon="phone" title={t("phoneKeys.title")} />
      <div className="settings-rows">
        {data.pending.map((item) => (
          <div key={item.deviceId} className="settings-row ac-actrow">
            <span className="settings-row__text ac-actrow__text">
              <span className="settings-row__label">{t("phoneKeys.asking", { name: item.name })}</span>
              <span className="settings-row__status">
                {t("phoneKeys.code", {
                  code: item.code,
                  when: date(item.requestedAt),
                })}
              </span>
              <span className="settings-row__status">{t("phoneKeys.codeHint")}</span>
            </span>
            <div className="settings-row__end row">
              <Button
                size="sm"
                variant="primary"
                disabled={decide.isPending}
                onClick={() => decide.mutate({ deviceId: item.deviceId, approve: true }, { onError: failed })}
              >
                {t("phoneKeys.approve")}
              </Button>
              <Button
                size="sm"
                disabled={decide.isPending}
                onClick={() => decide.mutate({ deviceId: item.deviceId, approve: false }, { onError: failed })}
              >
                {t("phoneKeys.reject")}
              </Button>
            </div>
          </div>
        ))}
        {data.trusted.map((item) => (
          <div key={item.code} className="settings-row ac-actrow">
            <span className="settings-row__text ac-actrow__text">
              <span className="settings-row__label">{item.name}</span>
              <span className="settings-row__status">
                {t("phoneKeys.trusted", {
                  code: item.code,
                  when: date(item.approvedAt),
                })}
              </span>
            </span>
            <div className="settings-row__end">
              <Button
                size="sm"
                variant="ghost"
                disabled={remove.isPending}
                onClick={() => remove.mutate(item.code, { onError: failed })}
              >
                {t("phoneKeys.remove")}
              </Button>
            </div>
          </div>
        ))}
      </div>
    </Card>
  );
}
