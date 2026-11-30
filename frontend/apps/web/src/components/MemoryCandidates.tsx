import { type MemoryCandidate, useDecideMemoryCandidate, useMemoryCandidates } from "@vortoone/client";
import { Button, Card, CardHeader, Checkbox, Chip } from "@vortoone/ui";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useOrg } from "@/components/org-context";
import { useToast } from "@/lib/toast";

/**
 * What my own assistant proposed to remember (the owner's main assistant, or a member's private one): it noticed these
 * in conversation or while compacting a long one, and none takes effect until I keep it. Keeping one can also replace
 * older memories it updates — only those the server lists as related. Shown only when something waits.
 */
export function MemoryCandidatesCard() {
  const { t } = useTranslation();
  const { org } = useOrg();
  const candidates = useMemoryCandidates(org.id);
  const list = candidates.data?.candidates ?? [];
  if (list.length === 0) return null;
  return (
    <Card aria-labelledby="memory-candidates">
      <CardHeader id="memory-candidates" icon="waiting" title={t("memoryCandidates.title", { count: list.length })} />
      <span className="small muted">{t("memoryCandidates.hint")}</span>
      <div className="settings-rows">
        {list.map((item) => (
          <CandidateRow key={item.id} item={item} />
        ))}
      </div>
    </Card>
  );
}

function CandidateRow({ item }: { item: MemoryCandidate }) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const toast = useToast();
  const decide = useDecideMemoryCandidate(org.id);
  const [replace, setReplace] = useState<string[]>([]);
  const failed = () => toast.show(t("memoryCandidates.failed"), "error");
  const flip = (id: string, on: boolean) => setReplace((now) => (on ? [...now, id] : now.filter((x) => x !== id)));

  return (
    <div className="settings-row ac-actrow">
      <span className="settings-row__text ac-actrow__text">
        <span className="settings-row__label">{item.text}</span>
        {item.fromOutside && (
          <Chip tone="waiting" icon="alert">
            {t("memoryCandidates.fromOutside")}
          </Chip>
        )}
        {item.related.length > 0 && (
          <span className="stack-4" style={{ gap: 4 }}>
            <span className="settings-row__status">{t("memoryCandidates.related")}</span>
            {item.related.map((old) => (
              <label key={old.id} className="row small">
                <Checkbox checked={replace.includes(old.id)} onCheckedChange={(on) => flip(old.id, on === true)} />
                {old.text}
              </label>
            ))}
          </span>
        )}
      </span>
      <div className="settings-row__end row">
        <Button
          size="sm"
          variant="primary"
          disabled={decide.isPending}
          onClick={() => decide.mutate({ id: item.id, approve: true, replace }, { onError: failed })}
        >
          {replace.length > 0 ? t("memoryCandidates.keepReplace") : t("memoryCandidates.keep")}
        </Button>
        <Button
          size="sm"
          disabled={decide.isPending}
          onClick={() => decide.mutate({ id: item.id, approve: false }, { onError: failed })}
        >
          {t("memoryCandidates.drop")}
        </Button>
      </div>
    </div>
  );
}
