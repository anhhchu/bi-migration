import { describe, expect, it } from 'vitest';
import { isProcessingRuns, processingRunKey, type ProcessingRun, withProcessingRun } from './processing-runs';

const run = (runId: number, status: ProcessingRun['status'] = 'running'): ProcessingRun => ({
  runId,
  runUrl: null,
  status,
  message: `Run ${runId}`,
});

describe('processingRunKey', () => {
  it('keeps each migration and each pair of Volume paths apart', () => {
    const volume = 'main.raw.tableau_inputs';
    expect(processingRunKey('upload', volume, 'sales-q4')).not.toBe(processingRunKey('upload', volume, 'hr'));
    expect(processingRunKey('volume', '/Volumes/a/b/c/tableau', '/Volumes/a/b/c/map.yaml')).not.toBe(
      processingRunKey('upload', volume, 'sales-q4')
    );
  });

  it('ignores spaces and trailing slashes in pasted paths', () => {
    expect(processingRunKey('volume', ' /Volumes/a/b/c/tableau/ ', '/Volumes/a/b/c/map.yaml')).toBe(
      processingRunKey('volume', '/Volumes/a/b/c/tableau', '/Volumes/a/b/c/map.yaml')
    );
  });
});

describe('withProcessingRun', () => {
  it('replaces the run for the same inputs and keeps the others', () => {
    const runs = withProcessingRun({ sales: run(1), hr: run(2) }, 'sales', run(3));
    expect(runs).toEqual({ hr: run(2), sales: run(3) });
  });

  it('forgets the oldest runs beyond the limit', () => {
    let runs: Record<string, ProcessingRun> = {};
    for (let index = 0; index < 25; index += 1) runs = withProcessingRun(runs, `migration-${index}`, run(index));
    expect(Object.keys(runs)).toHaveLength(20);
    expect(runs['migration-0']).toBeUndefined();
    expect(runs['migration-24']).toEqual(run(24));
  });
});

describe('isProcessingRuns', () => {
  it('accepts remembered runs and rejects anything else', () => {
    expect(isProcessingRuns({ sales: run(1, 'complete') })).toBe(true);
    expect(isProcessingRuns({ sales: { runId: '1' } })).toBe(false);
    expect(isProcessingRuns(['sales'])).toBe(false);
    expect(isProcessingRuns(null)).toBe(false);
  });
});
