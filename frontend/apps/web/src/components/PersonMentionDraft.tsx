import { useApi } from "@vortoone/client";
import { errorCode } from "@vortoone/client/lib/errors";
import { Button } from "@vortoone/ui";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useOrg } from "./org-context";

export function PersonMentionDraft({ requestId, onUse }: { requestId: string; onUse: (text: string) => void }) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const api = useApi();
  const controller = useRef<AbortController | null>(null);
  const [draft, setDraft] = useState("");
  const [pending, setPending] = useState(false);
  const [failure, setFailure] = useState<"changed" | "unavailable" | null>(null);
  useEffect(() => () => controller.current?.abort(), []);

  const prepare = async () => {
    if (controller.current) return;
    const run = new AbortController();
    controller.current = run;
    setPending(true);
    setFailure(null);
    try {
      const result = await api.notifications.prepareMentionReply(org.id, requestId, run.signal);
      if (!run.signal.aborted) setDraft(result.draft);
    } catch (error) {
      if (!run.signal.aborted) setFailure(errorCode(error) === "mention.draft_changed" ? "changed" : "unavailable");
    } finally {
      controller.current = null;
      if (!run.signal.aborted) setPending(false);
    }
  };
  if (draft) return (
    <section className="nt-mention-request__draft" aria-label={t("mentions.draft.private")}>
      <p className="small muted">{t("mentions.draft.private")}</p>
      <p>{draft}</p>
      <div className="nt-mention-request__actions">
        <Button size="sm" onClick={() => { onUse(draft); setDraft(""); }}>
          {t("mentions.draft.use")}
        </Button>
        <Button size="sm" variant="ghost" onClick={() => setDraft("")}>{t("mentions.draft.discard")}</Button>
      </div>
    </section>
  );
  return (
    <div className="nt-mention-request__draft">
      <Button size="sm" onClick={() => void prepare()} loading={pending} disabled={pending}>
        {t("mentions.draft.prepare")}
      </Button>
      {failure && <p role="status">{t(`mentions.draft.${failure}`)}</p>}
    </div>
  );
}
