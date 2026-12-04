/** A Propose (or paused inventory) Job run this browser started. */
export type ProcessingRun = {
  runId: number;
  runUrl: string | null;
  status: 'running' | 'complete' | 'failed';
  message: string;
};

/** Runs this browser remembers, so returning to a migration shows its own latest run. */
const REMEMBERED_RUNS = 20;

/** Key a run by the inputs it read: each migration folder, and each pair of Volume paths, keeps its own run. */
export function processingRunKey(inputMethod: 'upload' | 'volume', ...parts: string[]) {
  return [inputMethod, ...parts.map((part) => part.trim().replace(/\/+$/, ''))].join('|');
}

/** Record `run` under `key` as the newest entry, forgetting the oldest beyond the remembered limit. */
export function withProcessingRun(runs: Record<string, ProcessingRun>, key: string, run: ProcessingRun) {
  const entries = Object.entries(runs).filter(([existing]) => existing !== key);
  return Object.fromEntries([...entries, [key, run] as const].slice(-REMEMBERED_RUNS));
}

const isProcessingRun = (value: unknown): value is ProcessingRun => {
  if (!value || typeof value !== 'object') return false;
  const run = value as Record<string, unknown>;
  return (
    typeof run.runId === 'number' &&
    (typeof run.runUrl === 'string' || run.runUrl === null) &&
    (run.status === 'running' || run.status === 'complete' || run.status === 'failed') &&
    typeof run.message === 'string'
  );
};

export const isProcessingRuns = (value: unknown): value is Record<string, ProcessingRun> =>
  !!value && typeof value === 'object' && !Array.isArray(value) && Object.values(value).every(isProcessingRun);
