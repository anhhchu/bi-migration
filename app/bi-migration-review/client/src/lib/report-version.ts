/**
 * The report shape this App reads (REPORT_VERSION in the workflow's reporting.py; keep them equal). A group report
 * written by an older workflow version lacks newer parts, so the App lists what a rebuild adds and offers to rebuild
 * it. Reports from before versions existed count as version 1.
 */
export const REPORT_VERSION = 8;

/** What each report version added, in a few words. Raising REPORT_VERSION adds one line here, nothing else. */
export const REPORT_CHANGES: Record<number, string> = {
  2: 'the measures behind each count (Show measures) and decided items under their group',
  3: 'SQL laid out as code',
  4: 'simpler explanations',
  5: "Genie Code's fixes applied and checked, its note shown once, and the Repair and recheck history",
  6: 'the business questions the reports answer, for groups built since',
  7: "each measure's Tableau formula next to its Metric View SQL, and the tables it reads with their rows and keys",
  8: 'no questions about measures the check could not compare, and column answers instead of Table mapping',
};

const versionOf = (report: { report_version?: number }) => report.report_version ?? 1;

/** Whether a report was written by an older workflow version than this App reads. */
export function isOutdatedReport(report: { report_version?: number } | null | undefined): boolean {
  return Boolean(report) && versionOf(report ?? {}) < REPORT_VERSION;
}

/** What a rebuild adds to a report: the changes of every version after the one that wrote it. */
export function missingReportParts(report: { report_version?: number } | null | undefined): string[] {
  if (!report) return [];
  return Object.entries(REPORT_CHANGES)
    .filter(([version]) => Number(version) > versionOf(report) && Number(version) <= REPORT_VERSION)
    .sort(([left], [right]) => Number(left) - Number(right))
    .map(([, change]) => change);
}
