import { describe, expect, it } from 'vitest';
import { migrationInputsRoot, processingStatus } from './processing-run';

describe('processingStatus', () => {
  it('is running until the run reaches a final state', () => {
    expect(processingStatus('PENDING', '')).toBe('running');
    expect(processingStatus('RUNNING', '')).toBe('running');
    expect(processingStatus('TERMINATING', '')).toBe('running');
  });

  it('is complete only when the run succeeded', () => {
    expect(processingStatus('TERMINATED', 'SUCCESS')).toBe('complete');
    expect(processingStatus('TERMINATED', 'FAILED')).toBe('failed');
  });

  it('treats a failed serverless task and a skipped run as finished', () => {
    expect(processingStatus('INTERNAL_ERROR', 'FAILED')).toBe('failed');
    expect(processingStatus('SKIPPED', '')).toBe('failed');
  });
});

describe('migrationInputsRoot', () => {
  const volume = '/Volumes/main/raw/tableau_inputs';

  it('gives two migrations two folders', () => {
    expect(migrationInputsRoot(volume, 'sales-q4', 'semantic_model')).toBe(`${volume}/sales-q4`);
    expect(migrationInputsRoot(volume, 'hr', 'semantic_model')).toBe(`${volume}/hr`);
  });

  it('keeps paused dashboard inputs in inputs/', () => {
    expect(migrationInputsRoot(volume, 'sales-q4', 'dashboard')).toBe(`${volume}/sales-q4/inputs`);
  });
});
