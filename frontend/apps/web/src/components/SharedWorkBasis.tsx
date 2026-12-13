import type { ConfirmedAgreement, MentionEvidenceSource, SharedWorkBasis as Basis } from "@vortoone/client";
import { formatFullDate } from "@vortoone/client/lib/format";
import { Link } from "@tanstack/react-router";
import type { ReactNode, SyntheticEvent } from "react";
import { useTranslation } from "react-i18next";
import { FoldedBody } from "@/chat/FoldedBody";
import { useOrg } from "./org-context";
import "./shared-work-basis.css";

export function SourceLink({ source, children }: { source: MentionEvidenceSource; children: ReactNode }) {
  const { org } = useOrg();
  return source.threadId ? (
    <Link className="ac-link" to="/org/$orgId/threads/$threadId"
      params={{ orgId: org.id, threadId: source.threadId }} search={{ m: source.messageId }}>{children}</Link>
  ) : (
    <Link className="ac-link" to="/org/$orgId/c/$channelId"
      params={{ orgId: org.id, channelId: source.channelId }} search={{ m: source.messageId }}>{children}</Link>
  );
}

export function SharedWorkBasis({ basis, agreements: olderAgreements, onRead }: {
  basis?: Basis;
  agreements?: ConfirmedAgreement[];
  onRead?: () => void;
}) {
  const { t, i18n } = useTranslation();
  const facts = basis?.facts;
  const agreements = facts?.agreements ?? olderAgreements ?? [];
  const decisions = [...(facts?.decisions ?? []), ...(facts?.discussionDecisions ?? [])];
  const spec = facts?.approvedHandoff;
  const changes = facts?.deliveryChanges;
  const missing = Boolean(basis?.missing?.length);
  const conflicts = Boolean(basis?.conflicts?.length);
  const hasFacts = Boolean(agreements.length || decisions.length || facts?.background || facts?.memories?.length || spec || changes);
  if (!hasFacts && !missing && !conflicts) return null;

  const revision = (value: number | string) => t("channel.workBasis.revision", {
    revision: typeof value === "number" ? value : formatFullDate(i18n.language, value) || value,
  });
  const readsBasis = (e: SyntheticEvent<HTMLDetailsElement>) => {
    if (e.currentTarget.open) onRead?.();
  };
  return (
    <div className="shared-work-basis">
      {missing && <p role="status" className="small muted">{t("channel.workBasis.missing")}</p>}
      {conflicts && <p role="status" className="small muted">{t("channel.workBasis.conflict")}</p>}
      {hasFacts && <details onToggle={readsBasis}>
        <summary>{t("channel.workBasis.title")}</summary>
        {spec && (
          <section>
            <h4><SourceLink source={spec.source}>{t("channel.workBasis.approvedSpec", { title: spec.title, version: spec.version })}</SourceLink></h4>
            {spec.body && <FoldedBody body={spec.body} />}
            {spec.goal && <p>{spec.goal}</p>}
            {spec.acceptance?.length ? (
              <ol>{spec.acceptance.map((item, index) => <li key={`${index}:${item}`}>{item}</li>)}</ol>
            ) : null}
            {spec.outOfScope && <p>{t("channel.workBasis.outOfScope", { text: spec.outOfScope })}</p>}
          </section>
        )}
        {changes && (
          <section>
            <h4>
              <SourceLink source={changes.source}>{t("missions.delivery.changesAsked")}</SourceLink>
              {" "}<small>{revision(changes.revision)}</small>
            </h4>
            <p>{changes.note}</p>
            {changes.summary && <p>{changes.summary}</p>}
          </section>
        )}
        {decisions.map((decision) => (
          <section key={`${decision.source.messageId}:${decision.revision}`}>
            <h4><SourceLink source={decision.source}>{t("channel.workBasis.decided")}</SourceLink> <small>{revision(decision.revision)}</small></h4>
            <p><strong>{decision.question}</strong> · {decision.chosen}</p>
            {decision.summary && <p>{decision.summary}</p>}
            {decision.note && <p>{decision.note}</p>}
          </section>
        ))}
        {agreements.map((agreement) => (
          <section key={`${agreement.source.messageId}:${agreement.scope}:${agreement.revision}`}>
            <h4>
              <SourceLink source={agreement.source}>{t(`mentions.request.agreement.${agreement.scope}`)}</SourceLink>
              {" "}<small>{revision(agreement.revision)}</small>
            </h4>
            <p>{agreement.text}</p>
          </section>
        ))}
        {(facts?.background || Boolean(facts?.memories?.length)) && (
          <section>
            <h4>
              {t("channelBoard.sharedContext")}
              {facts?.backgroundRevision && (
                <small> · {t("channel.workBasis.revision", { revision: facts.backgroundRevision.slice(0, 8) })}</small>
              )}
            </h4>
            {facts?.background && <p>{facts.background}</p>}
            {facts?.memories?.map((memory, index) => {
              const version = facts.memoryVersions?.[index];
              return <p key={version?.id ?? `${index}:${memory}`}>
                {memory}{version && <> · <small>{revision(version.revision)}</small></>}
              </p>;
            })}
          </section>
        )}
      </details>}
    </div>
  );
}
