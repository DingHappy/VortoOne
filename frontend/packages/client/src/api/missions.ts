import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useApi } from "./context";
import { ApiError } from "./http";
import { keys } from "./keys";
import type {
  Mission,
  MissionControl,
  MissionCreateInput,
  MissionListQuery,
} from "./types";

/**
 * React Query hooks for topic goals (ADR-038 step 7). `mission.updated`
 * keeps them live (realtime/context.tsx); every write puts the
 * fresh mission in the cache and refreshes the lists and the thread.
 */

type QC = ReturnType<typeof useQueryClient>;

/** A mission view came back: the one, its thread's, and every list. */
export function cacheMission(qc: QC, orgId: string, mission: Mission) {
  qc.setQueryData(keys.mission(orgId, mission.id), mission);
  qc.setQueryData(keys.threadMission(orgId, mission.threadId), mission);
  if (!mission.basis) {
    void qc.invalidateQueries({ queryKey: keys.mission(orgId, mission.id) });
    void qc.invalidateQueries({ queryKey: keys.threadMission(orgId, mission.threadId) });
  }
  void qc.invalidateQueries({ queryKey: [...keys.missions(orgId), "list"] });
  void qc.invalidateQueries({ queryKey: keys.threads(orgId), predicate: (q) => q.queryKey[3] !== "one" });
}

/** The sidebar's count of the missions waiting for me (`counts.waitingYou`): the device's snapshot keeps it. */
export const MISSIONS_WAITING_COUNT: MissionListQuery = { status: "waiting_you", limit: 1 };

/** The Missões tab (server filters) and the sidebar's count (`counts.waitingYou`): open missions by default. */
export function useMissionList(orgId: string, query: MissionListQuery = { status: "open" }, enabled = true) {
  const api = useApi();
  return useQuery({
    queryKey: keys.missionList(orgId, JSON.stringify(query)),
    queryFn: () => api.missions.list(orgId, query),
    enabled,
    staleTime: 15_000,
    placeholderData: (previous) => previous,
  });
}

/** "Nova missão": every agent, each saying whether it can run one for me and why not. */
export function useEligibleAgents(orgId: string, enabled = true) {
  const api = useApi();
  return useQuery({
    queryKey: [...keys.missions(orgId), "eligible"],
    queryFn: () => api.missions.eligibleAgents(orgId),
    enabled,
    // Fresh each time the dialog opens: a computer just chosen for an agent shows at once.
    staleTime: 0,
  });
}

export function useMission(orgId: string, missionId: string | null | undefined) {
  const api = useApi();
  return useQuery({
    queryKey: keys.mission(orgId, missionId ?? ""),
    queryFn: () => api.missions.get(orgId, missionId ?? ""),
    enabled: Boolean(missionId),
    staleTime: 15_000,
  });
}

/** The mission of a thread: null when it has none (`mission.not_found`), no error. */
export function useThreadMission(orgId: string, threadId: string | null | undefined, enabled = true) {
  const api = useApi();
  return useQuery({
    queryKey: keys.threadMission(orgId, threadId ?? ""),
    queryFn: async (): Promise<Mission | null> => {
      try {
        return await api.missions.ofThread(orgId, threadId ?? "");
      } catch (error) {
        if (error instanceof ApiError && error.status === 404) return null;
        throw error;
      }
    },
    enabled: Boolean(threadId) && enabled,
    staleTime: 15_000,
  });
}

function useMissionPart<T>(
  orgId: string,
  missionId: string | null | undefined,
  name: string,
  load: () => Promise<T>,
  enabled = true,
) {
  return useQuery({
    queryKey: keys.missionPart(orgId, missionId ?? "", name),
    queryFn: load,
    enabled: Boolean(missionId) && enabled,
    staleTime: 15_000,
  });
}

export function useMissionDecisions(orgId: string, missionId: string | null | undefined) {
  const api = useApi();
  return useMissionPart(orgId, missionId, "decisions", () => api.missions.decisions(orgId, missionId ?? ""));
}
/** The delivery cards (`complete_mission`, or the automatic "Tudo pronto"), newest first. */
export function useMissionDeliveries(orgId: string, missionId: string | null | undefined) {
  const api = useApi();
  return useMissionPart(orgId, missionId, "deliveries", () => api.missions.deliveries(orgId, missionId ?? ""));
}
export function useMissionPlan(orgId: string, missionId: string | null | undefined, enabled = true) {
  const api = useApi();
  return useMissionPart(orgId, missionId, "plan", () => api.missions.plan(orgId, missionId ?? ""), enabled);
}
export function useMissionParticipants(orgId: string, missionId: string | null | undefined, enabled = true) {
  const api = useApi();
  return useMissionPart(
    orgId,
    missionId,
    "participants",
    () => api.missions.participants(orgId, missionId ?? ""),
    enabled,
  );
}

/** Refetch what a mission change touches (one part, or all of them). */
export function refreshMission(qc: QC, orgId: string, missionId: string, parts?: string[]) {
  void qc.invalidateQueries({ queryKey: keys.mission(orgId, missionId) });
  void qc.invalidateQueries({ queryKey: [...keys.missions(orgId), "thread"] });
  void qc.invalidateQueries({ queryKey: [...keys.missions(orgId), "list"] });
  if (!parts) void qc.invalidateQueries({ queryKey: [...keys.missions(orgId), "part", missionId] });
  else for (const p of parts) void qc.invalidateQueries({ queryKey: keys.missionPart(orgId, missionId, p) });
}

export function useCreateMission(orgId: string) {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    meta: { silent: true },
    mutationFn: (input: MissionCreateInput) => api.missions.create(orgId, input),
    onSuccess: (mission) => cacheMission(qc, orgId, mission),
  });
}

/** "Quem faz o trabalho": the brain and its model (the dialog's model select). */
export function useMissionBrain(orgId: string, missionId: string | null | undefined, enabled = true) {
  const api = useApi();
  return useMissionPart(orgId, missionId, "brain", () => api.missions.brain(orgId, missionId ?? ""), enabled);
}

/** "Retomar sozinho quando ele voltar". */
export function useSetResumeTasks(orgId: string, missionId: string) {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    meta: { silent: true },
    mutationFn: (resumeTasks: boolean) => api.missions.setResumeTasks(orgId, missionId, resumeTasks),
    onSuccess: (mission) => cacheMission(qc, orgId, mission),
  });
}

/** Começar, Pausar, Retomar, Parar. Errors are the caller's to say (translated by code). */
export function useMissionControl(orgId: string) {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    meta: { silent: true },
    mutationFn: ({ missionId, action }: { missionId: string; action: MissionControl }) =>
      api.missions.control(orgId, missionId, action),
    onSuccess: (mission) => cacheMission(qc, orgId, mission),
  });
}

export function useCloseMission(orgId: string) {
  const api = useApi();
  const qc = useQueryClient();
  return useMutation({
    meta: { silent: true },
    mutationFn: ({
      missionId,
      ...input
    }: {
      missionId: string;
      outcome: "done" | "canceled";
      saveToWiki?: boolean;
      note?: string;
    }) => api.missions.close(orgId, missionId, input),
    onSuccess: (mission) => {
      cacheMission(qc, orgId, mission);
      void qc.invalidateQueries({ queryKey: keys.threadInfo(orgId, mission.threadId) });
    },
  });
}

/** Decide, review, suggestions, approve provisional: one mutation that refreshes the mission after. */
export function useMissionAct<I, O>(orgId: string, missionId: string, run: (input: I) => Promise<O>) {
  const qc = useQueryClient();
  return useMutation({
    meta: { silent: true },
    mutationFn: run,
    onSuccess: () => refreshMission(qc, orgId, missionId),
  });
}
