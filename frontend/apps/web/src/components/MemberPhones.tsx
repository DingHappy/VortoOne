import {
  type MyPhones,
  useDecidePhonePairing,
  useMemberPhones,
  useMyPhones,
  useOpenPhonePairing,
  useRevokeMemberPhone,
  useRevokeMyPhone,
} from "@vortoone/client";
import { formatTimeLeft } from "@vortoone/client/lib/actions";
import { formatShortDate, relativeTime } from "@vortoone/client/lib/format";
import { Alert, Button, Dialog, DialogBody, QrCode } from "@vortoone/ui";
import { useEffect } from "react";
import { useTranslation } from "react-i18next";
import { LoadingLine } from "@/components/Loading";
import { useNow } from "@/components/missions/MissionBits";
import { useOrg } from "@/components/org-context";
import { useToast } from "@/lib/toast";

/**
 * ADR-033: a member's own phones (Configurações › Notificações › Celular). They add one here: the phone app scans the
 * code, the phone and this screen show the same check code, and they approve. Only they can add or remove theirs; the
 * owner's phones sign in with their account elsewhere.
 */
export function MyPhonesDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { t } = useTranslation();
  return (
    <Dialog
      open={open}
      onOpenChange={(o) => !o && onClose()}
      title={t("memberPhones.title")}
      closeLabel={t("common.close")}
      width={480}
    >
      <DialogBody>{open && <MyPhonesBody />}</DialogBody>
    </Dialog>
  );
}

function MyPhonesBody() {
  const { t, i18n } = useTranslation();
  const { org } = useOrg();
  const toast = useToast();
  const phones = useMyPhones(org.id);
  const pairing = useOpenPhonePairing(org.id);
  const decide = useDecidePhonePairing(org.id);
  const remove = useRevokeMyPhone(org.id);
  const failed = () => toast.show(t("memberPhones.failed"), "error");
  const opened = phones.data?.pairing.open ?? null;
  const now = useNow(opened !== null);
  const { mutate: setWindow } = pairing;

  // Leaving the dialog closes a window still open: no phone pairs while nobody watches this screen.
  const windowOpen = opened !== null;
  useEffect(() => {
    if (!windowOpen) return;
    return () => setWindow(false);
  }, [windowOpen, setWindow]);

  if (phones.isError) return <Alert>{t("memberPhones.loadFailed")}</Alert>;
  if (!phones.data) return <LoadingLine width={320} />;
  const data: MyPhones = phones.data;
  const full = data.devices.length >= data.max;

  return (
    <div className="stack-4" style={{ gap: 16 }}>
      <span className="small muted">{t("memberPhones.hint")}</span>
      {data.devices.length === 0 ? (
        <span className="muted">{t("memberPhones.none")}</span>
      ) : (
        <div className="settings-rows">
          {data.devices.map((phone) => (
            <div key={phone.id} className="settings-row ac-actrow">
              <span className="settings-row__text ac-actrow__text">
                <span className="settings-row__label">{phone.name}</span>
                <span className="settings-row__status">
                  {t("memberPhones.added", {
                    when: formatShortDate(i18n.language, phone.createdAt),
                  })}
                </span>
              </span>
              <div className="settings-row__end">
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={remove.isPending}
                  onClick={() => remove.mutate(phone.id, { onError: failed })}
                >
                  {t("memberPhones.remove")}
                </Button>
              </div>
            </div>
          ))}
        </div>
      )}

      {!data.pairing.available ? (
        <span className="small muted">{t("memberPhones.notYet")}</span>
      ) : opened ? (
        <div className="phone-code">
          <div className="phone-code__qr">
            <QrCode text={opened.qr} label={t("memberPhones.qr")} />
          </div>
          <span className="small muted">
            {t("memberPhones.validFor", {
              time: formatTimeLeft(Math.max(0, new Date(opened.expiresAt).getTime() - now)),
            })}
          </span>
          <span className="small">{t("memberPhones.scan")}</span>
          {data.pairing.requests.map((request) => (
            <div key={request.id} className="stack-4" style={{ gap: 8 }}>
              <span>{t("memberPhones.asking", { name: request.name })}</span>
              <strong>{t("memberPhones.code", { code: request.code })}</strong>
              <span className="small muted">{t("memberPhones.codeHint")}</span>
              <span className="row">
                <Button
                  size="sm"
                  variant="primary"
                  disabled={decide.isPending}
                  onClick={() =>
                    decide.mutate({ id: request.id, code: request.code, approve: true }, { onError: failed })
                  }
                >
                  {t("memberPhones.approve")}
                </Button>
                <Button
                  size="sm"
                  disabled={decide.isPending}
                  onClick={() =>
                    decide.mutate({ id: request.id, code: request.code, approve: false }, { onError: failed })
                  }
                >
                  {t("memberPhones.reject")}
                </Button>
              </span>
            </div>
          ))}
        </div>
      ) : (
        <div className="stack-4" style={{ gap: 8 }}>
          <Button
            icon="phone"
            disabled={full || pairing.isPending}
            onClick={() => setWindow(true, { onError: failed })}
          >
            {t("memberPhones.add")}
          </Button>
          {full && <span className="small muted">{t("memberPhones.full", { count: data.max })}</span>}
        </div>
      )}
    </div>
  );
}

/** The owner, from Pessoas: a member's phones by name and date, and taking one away (a lost phone, leaving). */
export function MemberPhonesDialog({
  person,
  onClose,
}: {
  person: { userId: string; name: string } | null;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  return (
    <Dialog
      open={person !== null}
      onOpenChange={(o) => !o && onClose()}
      title={person ? t("memberPhones.ownerTitle", { name: person.name }) : ""}
      closeLabel={t("common.close")}
      width={440}
    >
      <DialogBody>{person && <MemberPhonesBody userId={person.userId} />}</DialogBody>
    </Dialog>
  );
}

function MemberPhonesBody({ userId }: { userId: string }) {
  const { t, i18n } = useTranslation();
  const { org } = useOrg();
  const toast = useToast();
  const phones = useMemberPhones(org.id, userId);
  const revoke = useRevokeMemberPhone(org.id, userId);
  if (phones.isError) return <Alert>{t("memberPhones.loadFailed")}</Alert>;
  if (!phones.data) return <LoadingLine width={280} />;
  return (
    <div className="stack-4" style={{ gap: 12 }}>
      <span className="small muted">{t("memberPhones.ownerHint")}</span>
      {phones.data.length === 0 ? (
        <span className="muted">{t("memberPhones.ownerNone")}</span>
      ) : (
        <div className="settings-rows">
          {phones.data.map((phone) => (
            <div key={phone.id} className="settings-row ac-actrow">
              <span className="settings-row__text ac-actrow__text">
                <span className="settings-row__label">{phone.name}</span>
                <span className="settings-row__status">
                  {t("memberPhones.added", {
                    when: formatShortDate(i18n.language, phone.createdAt),
                  })}
                  {phone.pushRefreshedAt &&
                    ` · ${t("memberPhones.lastPush", { when: relativeTime(t, i18n.language, phone.pushRefreshedAt) })}`}
                </span>
              </span>
              <div className="settings-row__end">
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={revoke.isPending}
                  onClick={() =>
                    revoke.mutate(phone.id, {
                      onError: () => toast.show(t("memberPhones.failed"), "error"),
                    })
                  }
                >
                  {t("memberPhones.revoke")}
                </Button>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
