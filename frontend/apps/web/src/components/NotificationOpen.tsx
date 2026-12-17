import type { AiStatus, AppNotification, Dashboard, Me } from "@vortoone/client";
import { ApiError, cacheNotification, dropNotification, keys, newClientId, useApi } from "@vortoone/client";
import {
  homeTarget,
  isWorkWaitingKind,
  type OpenTarget,
  opensConnectAi,
  opensOnComputer,
  openTarget,
} from "@vortoone/client/lib/notifications";
import { blockedReplyTarget } from "@vortoone/client/lib/blocked-reply";
import { prepareWorkReply } from "@/lib/codex-continuation";
import { useQueryClient } from "@tanstack/react-query";
import { useNavigate, useRouter } from "@tanstack/react-router";
import { useCallback, useContext, useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import { requestBrowserCard } from "@/components/browser/open";
import { useConnectAi } from "@/components/ConnectAi";
import { useOpenComputer } from "@/components/computer/open";
import { OpenDetailsContext } from "@/components/details-link";
import { deviceTarget } from "@/components/devices/DeviceNotice";
import { LoadingPage } from "@/components/Loading";
import { useOrg } from "@/components/org-context";
import { fallbackTarget, type PushOpenData } from "@/lib/push-open";
import { useToast } from "@/lib/toast";

/**
 * Opening a notification, wherever the click was: the inbox's "Abrir" and a click on a browser notification
 * (ADR 0071) go to the same place, through `openTarget`.
 */

type Navigate = ReturnType<typeof useNavigate>;

/** The router's options for a target, in its workspace (`replace`: instead of the page this tab is on). */
export const targetOptions = (orgId: string, target: OpenTarget, replace = false) =>
  ({
    to: target.to,
    params: { orgId, ...("params" in target ? target.params : {}) },
    search: ("search" in target && target.search) || {},
    replace,
  }) as never;

/** Moves to where a notification opens, in its workspace (`replace`: instead of the page this tab is on). */
export function goToTarget(navigate: Navigate, orgId: string, target: OpenTarget, replace = false) {
  void navigate(targetOptions(orgId, target, replace));
}

/** A device's page (`phones/<id>` or a computer's id), or the Devices list for "". */
const deviceOptions = (orgId: string, path: string, replace = false) =>
  (path.startsWith("phones/")
    ? { to: "/org/$orgId/settings/devices/phones/$phoneId", params: { orgId, phoneId: path.slice(7) }, replace }
    : path
      ? { to: "/org/$orgId/settings/devices/$deviceId", params: { orgId, deviceId: path }, replace }
      : { to: "/org/$orgId/settings/$section", params: { orgId, section: "devices" }, search: {}, replace }) as never;

/** The inbox itself, with nothing to open. */
function goToInbox(navigate: Navigate, orgId: string, replace: boolean) {
  return navigate({ to: "/org/$orgId/notifications", params: { orgId }, search: {}, replace });
}

/** The routine whose details a target opens, when it is one. */
function routineOf(target: OpenTarget): string | null {
  return target.to === "/org/$orgId/routines" && target.search ? target.search.open : null;
}

/** What opening did: moved to a page, opened a dialog over this one, or found nowhere to go. */
export type Opened = "page" | "dialog" | null;

/**
 * Opens a notification in the workspace on screen (`orgId`): "Conectar uma IA" for a ready computer whose agents
 * have no AI (`ai`: the workspace's AI status), else its page, with an agent's help request opening its card.
 * Marking it read is the caller's (the inbox's own action, or the read that fetched it).
 */
export function useNotificationOpener() {
  const navigate = useNavigate();
  const qc = useQueryClient();
  const api = useApi();
  const connect = useConnectAi();
  const openDetails = useContext(OpenDetailsContext);
  const openComputer = useOpenComputer();
  const toast = useToast();
  const { t } = useTranslation();
  return useCallback(
    (n: AppNotification, orgId: string, options: { ai?: AiStatus; replace?: boolean; checked?: boolean } = {}): Opened => {
      const openBlocked = (current: AppNotification) => {
        const userId = qc.getQueryData<Me | null>(keys.me)?.user.id;
        const target = blockedReplyTarget(orgId, current);
        if (!target || !userId) return false;
        const key = newClientId();
        prepareWorkReply(key, { userId, target });
        void navigate({ to: "/org/$orgId/threads/$threadId", params: { orgId, threadId: target.threadId },
          search: { m: target.messageId, reply: true }, state: { codexWorkReply: key }, replace: options.replace });
        return true;
      };
      if (options.checked && openBlocked(n)) return "page";
      if (isWorkWaitingKind(n.kind) && !options.checked) {
        const viewer = qc.getQueryData<Me | null>(keys.me)?.user.id;
        void api.notifications.read(orgId, n.id, true).then((current) => {
          if (viewer !== qc.getQueryData<Me | null>(keys.me)?.user.id) return;
          if (openBlocked(current)) return;
          const target = openTarget(current);
          if (target) goToTarget(navigate, orgId, target, options.replace ?? false);
        }).catch((error: unknown) => {
          if (viewer !== qc.getQueryData<Me | null>(keys.me)?.user.id) return;
          const gone = error instanceof ApiError && (error.status === 403 || error.status === 404);
          if (gone) dropNotification(qc, orgId, n.id);
          void qc.invalidateQueries({ queryKey: keys.notifications(orgId) });
          toast.show(t(gone ? "notifications.work.unavailable" : "notifications.work.checkFailed"), gone ? "info" : "error");
        });
        return "page";
      }
      if (connect && opensConnectAi(n, options.ai)) {
        connect.open({ ready: true });
        return "dialog";
      }
      // A help request whose conversation I can't open: the agent's computer, its request and Ajudar in view.
      const computerOf = opensOnComputer(n);
      if (computerOf) {
        openComputer(computerOf);
        return "dialog";
      }
      // An agent skipped several catch-ups as handled: its queue on what it skipped, each with "Responder mesmo assim".
      const agent = n.actors[0];
      if (openDetails && n.kind === "catch_up_closed" && n.count > 1 && agent?.type === "agent") {
        openDetails({ kind: "usage_queue", id: agent.id, tab: "skipped" });
        return "dialog";
      }
      // A device's notice: its page (a phone's, a computer's), or the list where a computer asks to join.
      const device = deviceTarget(n);
      if (device !== null) {
        void navigate(deviceOptions(orgId, device, options.replace ?? false));
        return "page";
      }
      const found = openTarget(n);
      if (!found) return null;
      // A widget of My Home opens on Home (ADR 0135), when this tab knows which board that is.
      const target = homeTarget(found, qc.getQueryData<Dashboard>(keys.dashboardHome(orgId))?.id);
      // A routine's trouble: its details over the page the person is on, its state and fix in view.
      const routineId = routineOf(target);
      if (openDetails && routineId) {
        openDetails({ kind: "routine", id: routineId });
        return "dialog";
      }
      // An agent asked for help in its browser: its card opens there, in control (no page of its own).
      if (n.kind === "browser_handoff" && n.source.handoffId) requestBrowserCard({ handoffId: n.source.handoffId });
      goToTarget(navigate, orgId, target, options.replace ?? false);
      return "page";
    },
    [navigate, qc, api, connect, openDetails, openComputer, toast, t],
  );
}

/**
 * The address a notification opens at, for a new tab (Cmd/Ctrl-click, a middle click): its page, or, when it opens
 * a dialog or nothing of its own, the inbox with `?open=`, which opens it there (`OpeningNotification`).
 */
export function useNotificationHref() {
  const router = useRouter();
  return useCallback(
    (n: AppNotification, orgId: string): string => {
      const device = deviceTarget(n);
      if (device !== null) return router.buildLocation(deviceOptions(orgId, device)).href;
      const work = isWorkWaitingKind(n.kind);
      const target = work || opensOnComputer(n) || n.kind === "computer_ready" ? null : openTarget(n);
      const options = target
        ? targetOptions(orgId, target)
        : ({ to: "/org/$orgId/notifications", params: { orgId }, search: { open: n.id, ...(work && { work: true }) } } as never);
      return router.buildLocation(options).href;
    },
    [router],
  );
}

/**
 * Opens a notification a push named, in the workspace on screen: reads it the way the inbox's "Abrir" marks it
 * (the read answers the whole notification), then goes where the inbox goes. Gone or unreadable: the place the
 * push itself names (`fallbackTarget`), else the inbox.
 */
export function useOpenPushed() {
  const api = useApi();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const open = useNotificationOpener();
  const toast = useToast();
  const { t } = useTranslation();
  return useCallback(
    async (data: PushOpenData, replace: boolean): Promise<void> => {
      const { orgId, notificationId } = data;
      const viewer = qc.getQueryData<Me | null>(keys.me)?.user.id;
      const result = await api.notifications.read(orgId, notificationId, true).then(
        (item) => ({ item, gone: false }),
        (error: unknown) => ({ item: null, gone: error instanceof ApiError && (error.status === 403 || error.status === 404) }),
      );
      const n = result.item;
      if (viewer !== qc.getQueryData<Me | null>(keys.me)?.user.id) return;
      if (n) {
        cacheNotification(qc, orgId, n);
        if (n.request && viewer) {
          qc.setQueryData(keys.focusedNotice(orgId, viewer, n.id), n);
          await navigate({
            to: "/org/$orgId/notifications",
            params: { orgId },
            search: { request: n.id },
            replace,
          });
          return;
        }
        const ai =
          n.kind === "computer_ready"
            ? await qc
                .fetchQuery({
                  queryKey: keys.aiStatus(orgId),
                  queryFn: () => api.agents.aiStatus(orgId),
                  staleTime: 30_000,
                })
                .catch(() => undefined)
            : undefined;
        // A dialog over the inbox: the inbox first (without `?open`, so a reload doesn't redo it), since any
        // navigation after it would close the dialog (`DetailsHost`).
        const target = openTarget(n);
        const overInbox = replace && ((target && routineOf(target)) || opensOnComputer(n));
        if (overInbox) await goToInbox(navigate, orgId, true);
        const opened = open(n, orgId, { ai, replace, checked: true });
        if (!overInbox && (opened === null || (opened === "dialog" && replace)))
          void goToInbox(navigate, orgId, replace);
        return;
      }
      if (data.work || isWorkWaitingKind(data.kind)) {
        if (result.gone) dropNotification(qc, orgId, notificationId);
        void qc.invalidateQueries({ queryKey: keys.notifications(orgId) });
        await goToInbox(navigate, orgId, replace);
        toast.show(t(result.gone ? "notifications.work.unavailable" : "notifications.work.checkFailed"), result.gone ? "info" : "error");
        return;
      }
      const target = fallbackTarget(data);
      if (target) goToTarget(navigate, orgId, target, replace);
      else goToInbox(navigate, orgId, replace);
    },
    [api, qc, navigate, open, toast, t],
  );
}

/**
 * The inbox opened with `?open=<id>` (a notification's address):
 * opens that notification in place of this page, as the inbox would; the page shows loading meanwhile.
 */
export function OpeningNotification({ id, work }: { id: string; work?: boolean }) {
  const { org } = useOrg();
  const openPushed = useOpenPushed();
  const started = useRef<string | null>(null);
  useEffect(() => {
    if (started.current === id) return;
    started.current = id;
    void openPushed({ orgId: org.id, notificationId: id, kind: null, work }, true);
  }, [id, org.id, work, openPushed]);
  return <LoadingPage />;
}
