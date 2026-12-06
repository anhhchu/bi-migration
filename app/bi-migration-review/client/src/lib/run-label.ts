/** What the run list knows about a run. */
export type LabelledRun = { migrationName?: string | null; runFolder: string; createdAt?: string | null };

/**
 * How people know a run: its migration and when it started, such as "upload-test · Dec 5, 23:10". The run ID means
 * nothing to them, so it is shown only in the run's details.
 */
export function runLabel(run: LabelledRun, options: { locale?: string; timeZone?: string } = {}): string {
  const name = run.migrationName || run.runFolder;
  const started = run.createdAt ? new Date(run.createdAt) : null;
  if (!started || Number.isNaN(started.getTime())) return name;
  const time = new Intl.DateTimeFormat(options.locale, {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
    timeZone: options.timeZone,
  }).format(started);
  return `${name} · ${time}`;
}
