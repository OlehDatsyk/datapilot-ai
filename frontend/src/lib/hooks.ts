import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api } from "./api";
import { useWorkspace } from "./auth";
import type { Dataset, DatasetList, Meta, Profile } from "./types";

export function usePublicConfig() {
  return useQuery({
    queryKey: ["public-config"],
    queryFn: () => api<{ registration_enabled: boolean }>("/api/auth/config", { auth: false }),
    staleTime: Infinity,
  });
}

/** Server capabilities: limits, AI configuration and formula functions. */
export function useMeta() {
  return useQuery({ queryKey: ["meta"], queryFn: () => api<Meta>("/api/meta", { auth: false }), staleTime: 5 * 60_000 });
}

export const isActive = (status: string | undefined) => status === "queued" || status === "running";

/** Datasets that are ready for charts, questions and reports. */
export function useReadyDatasets() {
  const { id, path } = useWorkspace();
  return useQuery({
    queryKey: ["ws", id, "datasets", "ready"],
    queryFn: () => api<DatasetList>(path("/datasets?ready=true&limit=200")),
  });
}

export function useDataset(datasetId: string | undefined) {
  const { id, path } = useWorkspace();
  return useQuery({
    queryKey: ["ws", id, "dataset", datasetId],
    queryFn: () => api<Dataset>(path(`/datasets/${datasetId}`)),
    enabled: Boolean(datasetId),
    refetchInterval: (q) => (isActive(q.state.data?.status) || isActive(q.state.data?.job?.status) ? 1000 : false),
  });
}

export function useProfile(datasetId: string | undefined, versionId: string | null | undefined) {
  const { id, path } = useWorkspace();
  return useQuery({
    queryKey: ["ws", id, "dataset", datasetId, "profile", versionId],
    queryFn: () => api<Profile>(path(`/datasets/${datasetId}/profile?version_id=${versionId}`)),
    enabled: Boolean(datasetId && versionId),
    staleTime: Infinity, // versions never change
  });
}

export function useDocumentTitle(title: string) {
  useEffect(() => {
    document.title = title ? `${title} · DataPilot AI` : "DataPilot AI";
  }, [title]);
}

export function useDebounced<T>(value: T, ms = 300): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setDebounced(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return debounced;
}
