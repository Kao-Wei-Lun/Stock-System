import { fetchWithPolicy } from "../utils/requestPolicy";

async function readOperationalData(path, policy) {
  const response = await fetchWithPolicy(path, {}, policy);
  const contentType = response.headers?.get?.("content-type") || "";
  const payload = contentType.includes("application/json") ? await response.json() : null;
  if (!response.ok) {
    throw new Error(payload?.detail || `HTTP ${response.status}`);
  }
  return payload;
}

export function getOperationalStatus({ timeoutMs = import.meta.env.MODE === "test" ? 0 : 5_000 } = {}) {
  return readOperationalData("/api/system/operations", { timeoutMs });
}

export async function getOperationalMetricsHistory({
  hours = 24,
  resolution = "auto",
  timeoutMs = import.meta.env.MODE === "test" ? 0 : 15_000,
} = {}) {
  const params = new URLSearchParams({
    hours: String(hours),
    resolution: String(resolution),
  });
  return readOperationalData(
    `/api/system/metrics/history?${params.toString()}`,
    { timeoutMs, retries: import.meta.env.MODE === "test" ? 0 : 1 },
  );
}
