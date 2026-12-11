import type { ChannelBoardItem } from "@vortoone/client";
import { ApiError, cacheMessage, keys, newClientId, useApi, useAuthConfig } from "@vortoone/client";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { formatFullDate } from "@vortoone/client/lib/format";
import { Button, Spinner } from "@vortoone/ui";
import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useDirectory } from "@/hooks/useDirectory";
import { STORAGE_KEYS, sessionStore } from "@/lib/storage";
import { useToast } from "@/lib/toast";
import { ErrorState } from "./Loading";
import { useOrg } from "./org-context";

export function WorkProgressActions({
  channelId,
  item,
  onOpenMessage,
}: {
  channelId: string;
  item: ChannelBoardItem;
  onOpenMessage?: (messageId: string, threadId?: string) => void;
}) {
  const { org, me } = useOrg();
  const recipient = item.progressRecipientId;
  if (!recipient) return null;
  if (recipient === me.user.id) return <WorkProgressPolicy channelId={channelId} workRef={item.id} />;
  return <WorkProgressQuery key={JSON.stringify([org.id, channelId, item.id, me.user.id, recipient])}
    channelId={channelId} workRef={item.id} recipient={recipient} onOpenMessage={onOpenMessage} />;
}

function WorkProgressQuery({
  channelId,
  workRef,
  recipient,
  onOpenMessage,
}: {
  channelId: string;
  workRef: string;
  recipient: string;
  onOpenMessage?: (messageId: string, threadId?: string) => void;
}) {
  const { t } = useTranslation();
  const { org, me } = useOrg();
  const api = useApi();
  const queries = useQueryClient();
  const dir = useDirectory(org.id);
  const toast = useToast();
  const receiptKey = `${STORAGE_KEYS.workProgress}.${JSON.stringify([me.user.id, org.id, channelId, workRef, recipient])}`;
  const receipt = useRef<string | null>(null);
  const clear = () => {
    receipt.current = null;
    sessionStore.remove(receiptKey);
  };
  const ask = useMutation({
    meta: { silent: true },
    mutationFn: () => {
      const pending = receipt.current ?? sessionStore.get(receiptKey) ?? newClientId();
      receipt.current = pending;
      sessionStore.set(receiptKey, pending);
      return api.chat.askWorkProgress(org.id, channelId, workRef, { personId: recipient, clientId: pending }, me.user.id);
    },
    onSuccess: (result) => {
      clear();
      cacheMessage(queries, org.id, result.message);
      if (result.reply) cacheMessage(queries, org.id, result.reply);
      toast.show(t("mentions.progress.sent"), "success", onOpenMessage ? {
        label: t("mentions.request.original"),
        run: () => onOpenMessage(result.message.id, result.message.threadId ?? undefined),
      } : undefined);
    },
    onError: (error) => {
      if (error instanceof ApiError && error.status >= 400 && error.status < 500) clear();
    },
  });
  const name = dir.memberById.get(recipient)?.name;
  if (ask.isError) return <ErrorState error={ask.error} onRetry={() => ask.mutate()} />;
  return (
    <Button size="sm" onClick={() => ask.mutate()} loading={ask.isPending} disabled={ask.isPending}>
      {name ? t("mentions.progress.ask", { name }) : t("mentions.progress.askAny")}
    </Button>
  );
}

function WorkProgressPolicy({ channelId, workRef }: { channelId: string; workRef: string }) {
  const { t, i18n } = useTranslation();
  const { org, me } = useOrg();
  const api = useApi();
  const queries = useQueryClient();
  const config = useAuthConfig();
  const [expanded, setExpanded] = useState(false);
  const queryKey = keys.workProgressPolicy(org.id, channelId, workRef, me.user.id);
  const policy = useQuery({
    queryKey,
    queryFn: () => api.chat.workProgressPolicy(org.id, channelId, workRef),
    enabled: expanded,
    retry: false,
    gcTime: 0,
  });
  const save = useMutation({
    mutationFn: ({ enabled, expectedRevision }: { enabled: boolean; expectedRevision: number }) =>
      api.chat.setWorkProgressPolicy(org.id, channelId, workRef,
        { enabled, expectedRevision, ...(enabled && { days: 7 }) }, me.user.id),
    onSuccess: (result) => queries.setQueryData(queryKey, result),
    onError: () => queries.invalidateQueries({ queryKey }),
  });
  const current = policy.data;
  const granted = current?.granted ?? current?.enabled ?? false;
  const paused = config.data?.personMentionProxy !== true;
  return (
    <details className="channel-task-board__context" onToggle={(event) => setExpanded(event.currentTarget.open)}>
      <summary>{t("mentions.progress.permission")}</summary>
      <p>{t("mentions.progress.scope")}</p>
      {expanded && (policy.isError ? (
        <ErrorState error={policy.error} onRetry={() => void policy.refetch()} />
      ) : current ? (
        <>
          {granted && current.expiresAt && (
            <p>
              {t("mentions.progress.expires", { date: formatFullDate(i18n.language, current.expiresAt) })}
            </p>
          )}
          {paused && <p>{t("mentions.progress.paused")}</p>}
          <Button size="sm" disabled={save.isPending || (paused && !granted)} loading={save.isPending}
            onClick={() => save.mutate({ enabled: !granted, expectedRevision: current.revision })}>
            {t(granted ? "mentions.progress.revoke" : "mentions.progress.allow")}
          </Button>
        </>
      ) : <Spinner />)}
    </details>
  );
}
