import { describe, expect, it } from 'vitest';
import { runLabel } from './run-label';

const utc = { locale: 'en-US', timeZone: 'UTC' };

describe('runLabel', () => {
  it('names a run by its migration and start time, not its run ID', () => {
    const run = {
      migrationName: 'upload-test',
      runFolder: '123456789012345--2026-11-30T21-24Z',
      createdAt: '2026-11-30T21:24:05Z',
    };
    expect(runLabel(run, utc)).toBe('upload-test · Nov 30, 21:24');
  });

  it('falls back to the run folder and leaves out a missing start time', () => {
    expect(runLabel({ runFolder: 'sales--2026-12-05T23-10Z', createdAt: null }, utc)).toBe('sales--2026-12-05T23-10Z');
    expect(runLabel({ migrationName: 'sales', runFolder: 'x', createdAt: 'not a date' }, utc)).toBe('sales');
  });
});
