import {
  type AuditExportFormat,
  type AuditQuery,
  useApi,
  useAuditRetention,
  useSetAuditRetention,
} from "@vortoone/client";
import { auditExportPeriod, auditKeepChoices, auditKeepPeriod } from "@vortoone/client/lib/audit";
import { Button, DatePicker, Dialog, DialogBody, DialogFooter, Field, Segmented, Select } from "@vortoone/ui";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { fileSaver } from "@/components/artifacts/fileSaver";
import { useOrg } from "@/components/org-context";
import { useToast } from "@/lib/toast";

/**
 * The bar over the audit list (owner's decisions of 2026-12-14): how long the audit is kept, which only the owner
 * changes (6 months to 7 years), and Export, for whoever may view the audit — the period and format it asks for,
 * the page's filters as they are. An admin gets the team's part, as on the page. The server records each export.
 */
export function AuditBar({ query, owner }: { query: AuditQuery; owner: boolean }) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const toast = useToast();
  const keep = useAuditRetention(org.id);
  const change = useSetAuditRetention(org.id);
  const [exporting, setExporting] = useState(false);
  const r = keep.data;
  return (
    <div className="audit__bar">
      {r && (
        <span className="audit__keep">
          <span className="muted">{t("audit.keep.label")}</span>
          {r.canChange ? (
            <Select
              size="sm"
              value={String(r.months)}
              aria-label={t("audit.keep.label")}
              disabled={change.isPending}
              onValueChange={(v) =>
                change.mutate(Number(v), {
                  onSuccess: (next) => toast.show(t("audit.keep.changed", { period: auditKeepPeriod(t, next.months) })),
                })
              }
              options={auditKeepChoices(r.months, r.min, r.max).map((m) => ({
                value: String(m),
                label: auditKeepPeriod(t, m),
              }))}
            />
          ) : (
            <strong>{auditKeepPeriod(t, r.months)}</strong>
          )}
          <span className="small muted">{t("audit.keep.help")}</span>
        </span>
      )}
      <Button size="sm" icon="download" onClick={() => setExporting(true)}>
        {t("audit.export.button")}
      </Button>
      {exporting && <AuditExportDialog query={query} owner={owner} onClose={() => setExporting(false)} />}
    </div>
  );
}

function AuditExportDialog({ query, owner, onClose }: { query: AuditQuery; owner: boolean; onClose: () => void }) {
  const { t, i18n } = useTranslation();
  const { org } = useOrg();
  const api = useApi();
  const [period, setPeriod] = useState(() => auditExportPeriod(new Date()));
  const [format, setFormat] = useState<AuditExportFormat>("csv");
  const labels = {
    previousMonth: t("common.previousMonth"),
    nextMonth: t("common.nextMonth"),
    choose: t("common.chooseDate"),
  };
  const valid = period.since <= period.until;
  const download = () => {
    const { waiting: _waiting, ...filters } = query;
    fileSaver.save(
      api.orgs.auditExportUrl(org.id, { ...filters, format, ...period }),
      `audit-${period.since}-to-${period.until}.${format}`,
    );
    onClose();
  };
  return (
    <Dialog
      open
      onOpenChange={(o) => !o && onClose()}
      title={t("audit.export.title")}
      closeLabel={t("common.close")}
    >
      <DialogBody>
        <div className="audit-export__period">
          <Field label={t("audit.export.from")}>
            <DatePicker
              value={period.since}
              max={period.until}
              onChange={(since) => setPeriod((p) => ({ ...p, since }))}
              locale={i18n.language}
              labels={labels}
              aria-label={t("audit.export.from")}
            />
          </Field>
          <Field label={t("audit.export.to")}>
            <DatePicker
              value={period.until}
              min={period.since}
              onChange={(until) => setPeriod((p) => ({ ...p, until }))}
              locale={i18n.language}
              labels={labels}
              aria-label={t("audit.export.to")}
            />
          </Field>
        </div>
        <Field label={t("audit.export.format")}>
          <Segmented
            label={t("audit.export.format")}
            value={format}
            onValueChange={setFormat}
            options={[
              { value: "csv" as const, label: t("audit.export.csv") },
              { value: "jsonl" as const, label: t("audit.export.jsonl") },
            ]}
          />
        </Field>
        <ul className="audit-export__notes small muted">
          <li>{owner ? t("audit.export.filters") : t("audit.export.teamOnly")}</li>
          <li>{t("audit.export.limit")}</li>
          <li>{t("audit.export.recorded")}</li>
        </ul>
      </DialogBody>
      <DialogFooter>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
        <Button variant="primary" icon="download" disabled={!valid} onClick={download}>
          {t("audit.export.start")}
        </Button>
      </DialogFooter>
    </Dialog>
  );
}
