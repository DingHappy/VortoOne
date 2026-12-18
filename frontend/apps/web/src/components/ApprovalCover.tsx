import type { ApprovalCoverInput, AssistantTrustLevel } from "@vortoone/client";
import {
  useApprovalCovers,
  useAssistantTrust,
  useDeclineApprovalCover,
  useMe,
  useSetApprovalCover,
  useSetAssistantTrust,
} from "@vortoone/client";
import { coveringLine } from "@vortoone/client/lib/approval-words";
import { endOfDay, toYmd } from "@vortoone/client/lib/format";
import {
  Avatar,
  Button,
  Card,
  CardFooter,
  CardHeader,
  DatePicker,
  Select,
  Switch,
} from "@vortoone/ui";
import { useTranslation } from "react-i18next";
import { ApprovalHistoryCard } from "@/components/ApprovalHistoryCard";
import { LoadingLine } from "@/components/Loading";
import { PrefRow } from "@/components/NoticePrefs";
import { useOrg } from "@/components/org-context";
import { useDirectory } from "@/hooks/useDirectory";
import { usePersonalView } from "@/hooks/usePersonalView";
import { useToast } from "@/lib/toast";

/**
 * ADR-032 A6: when my own assistant asks me first. The owner sets the main assistant's, a member their private
 * assistant's; only the levels the kernel allows for that session are offered. Sending, irreversible steps and
 * browser actions always ask, and so does any turn that read outside content: the hint says so.
 */
function AssistantTrustCard() {
  const { t } = useTranslation();
  const { org } = useOrg();
  const toast = useToast();
  const trust = useAssistantTrust(org.id);
  const set = useSetAssistantTrust(org.id);
  if (!trust.data) return trust.isError ? <p className="muted">{t("assistantTrust.failed")}</p> : <LoadingLine />;
  const labels: Record<AssistantTrustLevel, string> = {
    ask: t("assistantTrust.ask"),
    reads: t("assistantTrust.reads"),
    full: t("assistantTrust.full"),
  };
  return (
    <Card aria-labelledby="assistant-trust-title">
      <CardHeader
        id="assistant-trust-title"
        icon="shield"
        title={t("assistantTrust.title")}
        subtitle={t("assistantTrust.subtitle")}
      />
      <div className="settings-rows">
        <PrefRow
          id="assistant-trust-level"
          icon="lock"
          label={t("assistantTrust.level")}
          hint={t("assistantTrust.always")}
          control={
            <Select
              value={trust.data.level}
              onValueChange={(level) =>
                set.mutate(level as AssistantTrustLevel, {
                  onError: () => toast.show(t("assistantTrust.failed"), "error"),
                })
              }
              aria-label={t("assistantTrust.level")}
              align="end"
              options={trust.data.levels.map((level) => ({ value: level, label: labels[level] }))}
            />
          }
        />
      </div>
    </Card>
  );
}

/** "Ninguém" in the person list (Radix lists take no empty value). */
const NOBODY = "none";

/**
 * Configurações › Você › Aprovações (ADR 0139): "Quem aprova por mim" (one person, always or only while my status
 * says out, until a day, risky actions off unless turned on), each change saved at once; then the people I approve
 * for, each with "Não quero cobrir". Alone in a personal workspace there is nobody to approve for you: the card waits
 * until someone joins or while a cover is set (ADR 0159).
 */
export function ApprovalsSection() {
  const { t, i18n } = useTranslation();
  const { org } = useOrg();
  const toast = useToast();
  const meId = useMe().data?.user.id ?? "";
  const dir = useDirectory(org.id);
  const covers = useApprovalCovers(org.id);
  const set = useSetApprovalCover(org.id, meId);
  const { solo } = usePersonalView();
  const decline = useDeclineApprovalCover(org.id);
  const failed = () => toast.show(t("approvalCover.failed"), "error");
  if (!covers.data) return covers.isError ? <p className="muted">{t("approvalCover.failed")}</p> : <LoadingLine />;
  const cover = covers.data.cover;
  const save = (patch: Partial<ApprovalCoverInput>) => {
    const next = {
      mode: cover?.mode ?? "while_out",
      risky: cover?.risky ?? false,
      endsAt: cover?.endsAt ?? null,
      userId: cover?.userId ?? "",
      ...patch,
    };
    set.mutate(next.userId ? next : null, { onError: failed });
  };
  const face = (userId: string) => {
    const m = dir.memberById.get(userId);
    return <Avatar kind="person" size="sm" name={m?.name ?? ""} imageUrl={m?.image} />;
  };
  const people = dir.members
    .filter((m) => m.userId !== meId)
    .map((m) => ({ value: m.userId, label: m.name, leading: face(m.userId) }));
  // A cover goes with its person's membership: one still read after they left shows Ninguém, never an empty box.
  const coverPerson = cover && people.some((p) => p.value === cover.userId) ? cover.userId : NOBODY;

  return (
    <>
      <ApprovalHistoryCard />
      <AssistantTrustCard />
      {(!solo || cover) && (
        <Card aria-labelledby="cover-title">
          <CardHeader
            id="cover-title"
            icon="audiencePeople"
            title={t("approvalCover.title")}
            subtitle={t("approvalCover.subtitle")}
          />
          <div className="settings-rows">
            <PrefRow
              id="cover-person"
              icon="person"
              label={t("approvalCover.person")}
              control={
                <Select
                  value={coverPerson}
                  onValueChange={(userId) => save({ userId: userId === NOBODY ? "" : userId })}
                  aria-label={t("approvalCover.person")}
                  align="end"
                  options={[{ value: NOBODY, label: t("approvalCover.nobody") }, ...people]}
                />
              }
            />
            {cover && (
              <>
                <PrefRow
                  id="cover-when"
                  icon="clock"
                  label={t("approvalCover.when")}
                  hint={t("approvalCover.whenHelp")}
                  control={
                    <Select
                      value={cover.mode}
                      onValueChange={(mode) => save({ mode })}
                      aria-label={t("approvalCover.when")}
                      align="end"
                      options={[
                        { value: "while_out", label: t("approvalCover.whileOut") },
                        { value: "always", label: t("approvalCover.always") },
                      ]}
                    />
                  }
                />
                <PrefRow
                  id="cover-until"
                  icon="calendar"
                  label={t("approvalCover.until")}
                  control={
                    <DatePicker
                      value={cover.endsAt ? toYmd(new Date(cover.endsAt)) : null}
                      onChange={(day) => save({ endsAt: endOfDay(day) })}
                      onClear={() => save({ endsAt: null })}
                      min={toYmd(new Date())}
                      placeholder={t("approvalCover.noDate")}
                      aria-label={t("approvalCover.until")}
                      locale={i18n.language}
                      labels={{
                        previousMonth: t("common.previousMonth"),
                        nextMonth: t("common.nextMonth"),
                        choose: t("common.chooseDate"),
                        clear: t("approvalCover.clearDate"),
                      }}
                    />
                  }
                />
                <PrefRow
                  id="cover-risky"
                  icon="alert"
                  label={t("approvalCover.risky")}
                  hint={t("approvalCover.riskyOn")}
                  control={
                    <Switch
                      checked={cover.risky}
                      onCheckedChange={(risky) => save({ risky })}
                      aria-label={t("approvalCover.risky")}
                    />
                  }
                />
              </>
            )}
          </div>
          <CardFooter icon="lock">{t("approvalCover.lock")}</CardFooter>
        </Card>
      )}

      {covers.data.covering.length > 0 && (
        <Card aria-labelledby="covering-title">
          <CardHeader
            id="covering-title"
            icon="approve"
            title={t("approvalCover.coveringTitle")}
            subtitle={t("approvalCover.coveringSubtitle")}
          />
          <div className="settings-rows">
            {covers.data.covering.map((c) => (
              <PrefRow
                key={c.userId}
                id={`covering-${c.userId}`}
                lead={face(c.userId)}
                label={dir.memberById.get(c.userId)?.name ?? ""}
                status={coveringLine(t, i18n.language, c)}
                control={
                  <Button
                    size="sm"
                    loading={decline.isPending && decline.variables === c.userId}
                    onClick={() => decline.mutate(c.userId, { onError: failed })}
                  >
                    {t("approvalCover.decline")}
                  </Button>
                }
              />
            ))}
          </div>
        </Card>
      )}
    </>
  );
}
