import { type ChannelAgreement, type ChannelAgreementDecision, keys } from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import { approves } from "@vortoone/client/lib/permissions";
import { Alert, Button, Dialog, DialogBody, DialogFooter, Field, Select, Textarea } from "@vortoone/ui";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useApi } from "@/api/context";
import { useOrg } from "@/components/org-context";
import { useToast } from "@/lib/toast";

type Scope = ChannelAgreementDecision["scope"];

export function MessageAgreementDialog({ channelId, messageId, selection, onClose }: {
  channelId: string;
  messageId: string;
  selection: string;
  onClose: () => void;
}) {
  const { t, i18n } = useTranslation();
  const { org, me } = useOrg();
  const api = useApi();
  const source = useQuery({
    queryKey: ["message-agreement", org.id, me.user.id, channelId, messageId],
    queryFn: () => api.chat.messageAgreement(org.id, channelId, messageId),
    gcTime: 0,
    retry: false,
    refetchOnWindowFocus: false,
  });
  if (!source.data) return (
    <Dialog open onOpenChange={(open) => { if (!open) onClose(); }}
      title={t("consensus.record")} closeLabel={t("common.close")}>
      <DialogBody>
        {source.isError ? <Alert>{errorText(t, source.error, i18n.language)}</Alert> : t("common.loading")}
      </DialogBody>
    </Dialog>
  );
  const entry = source.data;
  return <AgreementDialog channelId={channelId} onClose={onClose}
    entry={entry.scope === "suggestion" ? { ...entry, text: selection } : entry} />;
}

function AgreementDialog({ channelId, entry, onClose }: {
  channelId: string;
  entry: ChannelAgreement;
  onClose: () => void;
}) {
  const { t, i18n } = useTranslation();
  const { org, me } = useOrg();
  const api = useApi();
  const qc = useQueryClient();
  const toast = useToast();
  const candidate = entry.scope === "suggestion";
  const [scope, setScope] = useState<Scope>(entry.scope === "suggestion" ? "topic" : entry.scope);
  const [text, setText] = useState(entry.text);
  const save = useMutation({
    meta: { silent: true },
    mutationFn: (target: Scope) => api.chat.decideAgreement(org.id, channelId, {
      ...entry, scope: target, text: target === "dismissed" ? "" : text.trim(),
    }),
    onSuccess: (result, target) => {
      if (result.proposalId) void qc.invalidateQueries({ queryKey: keys.proposals(org.id) });
      toast.show(t(result.proposalId ? "consensus.proposed" : target === "dismissed"
        ? (candidate ? "consensus.ignored" : "consensus.withdrawn") : "consensus.saved"));
      onClose();
    },
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: keys.channelBoard(org.id, channelId, me.user.id) });
    },
  });
  const length = Array.from(text.trim()).length;
  return (
    <Dialog open onOpenChange={(open) => { if (!open && !save.isPending) onClose(); }}
      title={t(candidate ? "consensus.record" : "consensus.edit")} closeLabel={t("common.close")}
      unsaved={text !== entry.text} width={510}>
      <DialogBody>
        <Field label={t("consensus.content")} id="agreement-text">
          <Textarea id="agreement-text" rows={5} value={text} onChange={(e) => setText(e.target.value)}
            disabled={save.isPending} />
        </Field>
        <p className="small muted">{length} / 600</p>
        <Field label={t("consensus.scope")}>
          <Select aria-label={t("consensus.scope")} value={scope} disabled={save.isPending}
            options={(["topic", "channel", "workspace"] as const).map((value) => ({
              value, label: t(`consensus.${value}`),
            }))}
            onValueChange={(value) => setScope(value as Scope)} />
        </Field>
        <p className="small muted">{t(scope === "workspace" ? "consensus.workspaceHelp" :
          scope === "channel" ? "consensus.channelHelp" : "consensus.topicHelp")}</p>
        {save.isError && <Alert>{errorText(t, save.error, i18n.language)}</Alert>}
      </DialogBody>
      <DialogFooter bar>
        <Button variant="ghost" disabled={save.isPending} onClick={() => save.mutate("dismissed")}>
          {t(candidate ? "consensus.ignore" : "consensus.withdraw")}
        </Button>
        <Button variant="ghost" disabled={save.isPending} onClick={onClose}>{t("common.cancel")}</Button>
        <Button variant="primary" disabled={save.isPending || !length || length > 600}
          onClick={() => save.mutate(scope)}>
          {t(scope === "workspace" ? "consensus.propose" : "consensus.confirm")}
        </Button>
      </DialogFooter>
    </Dialog>
  );
}

export function ChannelAgreements({ channelId, entries, onOpenMessage }: {
  channelId: string;
  entries: ChannelAgreement[];
  onOpenMessage?: (messageId: string, threadId?: string) => void;
}) {
  const { org } = useOrg();
  const { t } = useTranslation();
  const [selected, setSelected] = useState<ChannelAgreement | null>(null);
  return (
    <section className="channel-task-board__agreements">
      {([true, false] as const).map((pending) => {
        const rows = entries.filter((entry) => (entry.scope === "suggestion") === pending);
        if (!rows.length) return null;
        return (
          <details key={String(pending)} open={pending}>
            <summary>{t(pending ? "consensus.pending" : "consensus.confirmed")} ({rows.length})</summary>
            {pending && <p className="small muted">{t("consensus.hint")}</p>}
            {rows.map((entry) => (
              <article key={entry.messageId}>
                {!pending && <span className="small muted">{t(entry.scope === "topic" ? "consensus.topic" : "consensus.channel")}</span>}
                <p>{entry.text}</p>
                <div>
                  {onOpenMessage && (
                    <Button size="sm" variant="ghost" onClick={() =>
                      onOpenMessage(entry.messageId, entry.messageId === entry.threadId ? undefined : entry.threadId)}>
                      {t("channelBoard.openMessage")}
                    </Button>
                  )}
                  {approves(org) && (
                    <Button size="sm" onClick={() => setSelected(entry)}>
                      {t(pending ? "consensus.review" : "consensus.edit")}
                    </Button>
                  )}
                </div>
              </article>
            ))}
          </details>
        );
      })}
      {selected && <AgreementDialog channelId={channelId} entry={selected} onClose={() => setSelected(null)} />}
    </section>
  );
}
