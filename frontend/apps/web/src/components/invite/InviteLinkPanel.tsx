import { useInviteLinks, useMakeInviteLink } from "@vortoone/client";
import { formatShortDate } from "@vortoone/client/lib/format";
import { inviteLinkDestination } from "@vortoone/client/lib/invite-start";
import { Alert, Button, Icon, Input, SwapLabel } from "@vortoone/ui";
import { useTranslation } from "react-i18next";
import { LoadingLine } from "@/components/Loading";
import { useOrg } from "@/components/org-context";
import { useCopied } from "./copied";
import { LocalInviteNotice } from "./LocalInviteNotice";
import "./invite.css";

/**
 * The workspace's invitation link (ADR 0068, 0090) on the onboarding's people step (ADR 0162): whoever opens it only
 * asks to join, and someone who may invite approves each person. The address to copy and until when it works, or
 * "Criar link" when there's none; renewing or turning it off belongs to People › Convites.
 */
export function InviteLinkPanel() {
  const { t, i18n } = useTranslation();
  const { org } = useOrg();
  const links = useInviteLinks(org.id);
  const make = useMakeInviteLink(org.id);
  const [copied, copy] = useCopied();
  const current = (links.data ?? []).find((l) => l.url !== null && l.plain !== false);
  const destination = inviteLinkDestination(current?.url, window.location.origin);
  return (
    <div className="invite-link">
      {links.isPending ? (
        <LoadingLine width={320} />
      ) : current && destination ? (
        <>
          <div className="invite-link__row">
            <Input
              readOnly
              value={destination.url}
              aria-label={t("members.link.title")}
              aria-describedby={destination.local ? "onboarding-invite-link-local" : undefined}
              onFocus={(e) => e.currentTarget.select()}
            />
            <Button variant="primary" disabled={links.isFetching} onClick={() => copy(current.id, destination.url)}>
              <SwapLabel
                icon="copy"
                altIcon="check"
                label={t(destination.local ? "invites.localLink.copy" : "members.copyLink")}
                alt={t(destination.local ? "invites.localLink.copied" : "common.copied")}
                showAlt={copied === current.id}
              />
            </Button>
          </div>
          {destination.local && <LocalInviteNotice id="onboarding-invite-link-local" />}
          <p className="invite-link__foot">
            <Icon name="clock" size={14} />
            <span>{t("members.link.until", { date: formatShortDate(i18n.language, current.expiresAt) })}</span>
          </p>
        </>
      ) : current ? (
        <Alert>{t("common.loadFailed")}</Alert>
      ) : (
        <div className="invite-link__none">
          <span className="small muted">{t("members.link.none")}</span>
          <Button icon="link" loading={make.isPending} onClick={() => make.mutate()}>
            {t("members.link.make")}
          </Button>
        </div>
      )}
    </div>
  );
}
