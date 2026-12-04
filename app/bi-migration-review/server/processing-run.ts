export type ProcessingStatus = 'running' | 'complete' | 'failed';

// A failed serverless task ends the run in INTERNAL_ERROR, not TERMINATED.
const FINISHED_STATES = new Set(['TERMINATED', 'SKIPPED', 'INTERNAL_ERROR']);

/** Where a Propose or inventory Job run stands, from its life cycle and result states. */
export function processingStatus(lifeCycleState: string, resultState: string): ProcessingStatus {
  if (!FINISHED_STATES.has(lifeCycleState)) return 'running';
  return resultState === 'SUCCESS' ? 'complete' : 'failed';
}

/** The folder a migration's inputs are in: the migration folder, or its inputs/ folder in paused dashboard mode. */
export function migrationInputsRoot(volumeRoot: string, migrationName: string, mode: 'semantic_model' | 'dashboard') {
  return mode === 'semantic_model' ? `${volumeRoot}/${migrationName}` : `${volumeRoot}/${migrationName}/inputs`;
}
