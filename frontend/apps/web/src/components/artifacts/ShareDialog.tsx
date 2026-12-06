import type { Artifact } from "@vortoone/client";
import { useRoles } from "@vortoone/client";
import { CONVERSATION_ONLY, isPrivateArtifact, onlyItsConversation } from "@vortoone/client/lib/drive";
import { joinNames } from "@vortoone/client/lib/format";
import { isEveryone, sortRoles } from "@vortoone/client/lib/roles";
import { modeKey } from "@vortoone/client/lib/workspace-mode";
import { Avatar, Button, Dialog, DialogBody, DialogFooter, Icon, RoleMark } from "@vortoone/ui";
import { type ReactNode, useState } from "react";
import { useTranslation } from "react-i18next";
import { ActorAvatar } from "@/components/AgentAvatar";
import { useOrg } from "@/components/org-context";
import { useDirectory } from "@/hooks/useDirectory";
import { usePersonalView } from "@/hooks/usePersonalView";
import { copyText } from "@/lib/context-menu";
import { useToast } from "@/lib/toast";
import { artifactLink, useAuthorName } from "./ArtifactViewer";
import "../who-sees.css";

/**
 * Compartilhar, for any file (ADR 0157), and Copiar link: a link copies at once when everyone it may reach opens it;
 * one only a private conversation sees opens the dialog, which says so beside its own Copiar link.
 */
export function useFileShare() {
  const { t } = useTranslation();
  const { org } = useOrg();
  const toast = useToast();
  const [target, setTarget] = useState<Artifact | null>(null);
  return {
    open: (a: Artifact) => setTarget(a),
    copyLink: (a: Artifact, version?: number) => {
      if (onlyItsConversation(a)) setTarget(a);
      else
        void copyText(artifactLink(window.location.origin, org.id, a.id, version), () => toast.show(t("share.copied")));
    },
    dialog: target ? <ShareDialog key={target.id} artifact={target} onClose={() => setTarget(null)} /> : null,
  };
}

/**
 * The share dialog: the file's name, who sees it (where it lives, and anyone it was shared with), and Copiar link at
 * the bottom, an address of the app. Who sees a file isn't changed here: the server keeps every file with the
 * conversation it came from, so while only a private conversation sees it, the dialog says people outside won't open
 * the link.
 */
export function ShareDialog({ artifact: file, onClose }: { artifact: Artifact; onClose: () => void }) {
  const { t } = useTranslation();
  const { org, me } = useOrg();
  const dir = useDirectory(org.id);
  const roles = useRoles(org.id);
  const toast = useToast();
  const authorName = useAuthorName();
  const sharing = file.sharing ?? CONVERSATION_ONLY;
  const closed = isPrivateArtifact({ audience: file.audience });
  const listed = sharing.mode === "people" ? sharing : CONVERSATION_ONLY;
  const roleList = sortRoles((roles.data?.roles ?? []).filter((r) => !isEveryone(r)));
  const { solo } = usePersonalView();
  const everyoneText = t(modeKey(org, "share.everyone"));
  const aud = file.audience;
  const where =
    aud.kind === "dm"
      ? aud.between
        ? t("share.whereDmBetween", { names: joinNames(aud.between.map(authorName), t) })
        : aud.with
          ? t("share.whereDm", { name: authorName(aud.with) })
          : t("share.whereDmGone")
      : aud.kind === "channel"
        ? t("share.whereChannel", { name: aud.name })
        : everyoneText;

  return (
    <Dialog
      open
      onOpenChange={(o) => {
        if (!o) onClose();
      }}
      title={t("share.title", { name: file.title })}
      closeLabel={t("common.close")}
      width={480}
      className="share"
    >
      <DialogBody>
        {closed ? (
          <section className="share__section" aria-label={t("share.access")}>
            <h3 className="ac-eyebrow">{t("share.access")}</h3>
            <ul className="share__list">
              {sharing.mode === "everyone" ? (
                <Row lead={<Icon name="audienceEveryone" size={16} />} name={everyoneText} />
              ) : (
                <Row
                  lead={
                    aud.kind === "dm" && aud.with ? (
                      <ActorAvatar size="sm" actor={aud.with} name={authorName(aud.with)} />
                    ) : (
                      <Icon name={aud.kind === "dm" ? "message" : "channel"} size={16} />
                    )
                  }
                  name={where}
                />
              )}
              {listed.userIds.map((id) => {
                const m = dir.memberById.get(id);
                const name = m?.name ?? t("channel.unknownPerson");
                return (
                  <Row
                    key={id}
                    lead={<Avatar kind="person" size="sm" name={name} imageUrl={m?.image} />}
                    name={id === me.user.id ? t("share.you", { name }) : name}
                  />
                );
              })}
              {listed.roleIds.map((id) => {
                const r = roleList.find((role) => role.id === id);
                const name = r?.name ?? t("share.role");
                return (
                  <Row
                    key={id}
                    lead={r ? <RoleMark color={r.color} icon={r.icon} size={24} /> : <Icon name="members" size={16} />}
                    name={name}
                    detail={t("share.role")}
                  />
                );
              })}
            </ul>
            {sharing.mode === "people" && !solo && (
              <p className="small muted share__note">{t(modeKey(org, "share.admins"))}</p>
            )}
          </section>
        ) : (
          <p className="share__open ac-iconline">
            <Icon name="audienceEveryone" size={16} />
            <span>{t(modeKey(org, "share.open"))}</span>
          </p>
        )}
      </DialogBody>
      <DialogFooter
        className="share__foot"
        note={
          closed && sharing.mode === "conversation" ? (
            <span className="share__warn ac-iconline">
              <Icon name="lock" size={16} />
              <span>{t("share.onlyHere")}</span>
            </span>
          ) : undefined
        }
      >
        <Button
          icon="link"
          onClick={() =>
            void copyText(artifactLink(window.location.origin, org.id, file.id), () => toast.show(t("share.copied")))
          }
        >
          {t("share.copyLink")}
        </Button>
        <Button variant="primary" onClick={onClose}>
          {t("share.done")}
        </Button>
      </DialogFooter>
    </Dialog>
  );
}

/** One who has access: a face or mark, and a name with what it is. */
function Row({ lead, name, detail }: { lead: ReactNode; name: string; detail?: string }) {
  return (
    <li className="share__row">
      <span className="share__lead">{lead}</span>
      <span className="share__name">
        {name}
        {detail && <span className="muted"> · {detail}</span>}
      </span>
    </li>
  );
}
