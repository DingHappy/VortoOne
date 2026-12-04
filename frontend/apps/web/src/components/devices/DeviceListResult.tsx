import type { ReactNode } from "react";
import { ErrorState, LoadingList } from "../Loading";
import type { useDevices } from "./queries";

export function DeviceListResult({
  devices,
  children,
}: {
  devices: Pick<
    ReturnType<typeof useDevices>,
    "data" | "error" | "isError" | "isLoading" | "refetch"
  >;
  children: ReactNode;
}) {
  return (
    <>
      {devices.isLoading && <LoadingList count={4} trailing />}
      {devices.isError && (
        <ErrorState
          error={devices.error}
          onRetry={() => void devices.refetch({ cancelRefetch: false })}
        />
      )}
      {devices.data && children}
    </>
  );
}
