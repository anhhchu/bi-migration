import { describe, expect, it } from 'vitest';
import { isOutdatedReport, missingReportParts, REPORT_CHANGES, REPORT_VERSION } from './report-version';

describe('report version', () => {
  it('flags a report written before versions existed or by an older version, not a missing one', () => {
    expect(isOutdatedReport({})).toBe(true);
    expect(isOutdatedReport({ report_version: REPORT_VERSION - 1 })).toBe(true);
    expect(isOutdatedReport({ report_version: REPORT_VERSION })).toBe(false);
    expect(isOutdatedReport(null)).toBe(false);
  });

  it('says what a rebuild adds, from the change of every newer version', () => {
    for (let version = 2; version <= REPORT_VERSION; version += 1) expect(REPORT_CHANGES[version]).toBeTruthy();
    expect(missingReportParts({})).toHaveLength(REPORT_VERSION - 1);
    expect(missingReportParts({ report_version: REPORT_VERSION })).toEqual([]);
  });
});
