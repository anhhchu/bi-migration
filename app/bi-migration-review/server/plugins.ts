import { files, jobs, server } from '@databricks/appkit';
import { z } from 'zod';
import { migrationJobParams } from './approval-runs';

/**
 * The App's AppKit plugins: the upload Volume and the workflow Jobs it starts. AppKit checks at start that every
 * resource they need has its environment variable (app.yaml binds them); server/plugins.test.ts checks the same.
 */
export function appPlugins() {
  return [
    server(),
    files({
      maxUploadSize: 100 * 1024 * 1024,
      volumes: {
        files: {
          auth: 'on-behalf-of-user',
          policy: files.policy.allowAll(),
        },
      },
    }),
    jobs({
      jobs: {
        semantic_proposal: {
          params: z.object({
            // One input folder holding datasources/ and mappings/, or the two paths separately.
            job_parameters: z.union([
              z.object({ input_volume_path: z.string().startsWith('/Volumes/'), migration_name: z.string() }),
              z.object({
                datasources_path: z.string().startsWith('/Volumes/'),
                mappings_path: z.string().startsWith('/Volumes/'),
                migration_name: z.string(),
              }),
            ]),
          }),
        },
        semantic_migration: { params: migrationJobParams },
        // "Rebuild this group": build one group's Metric View again from its (changed) mapping.
        semantic_group: {
          params: z.object({
            job_parameters: z.object({
              workflow_run_id: z.string().min(1),
              semantic_groups_index_path: z.string().startsWith('/Volumes/'),
              group_selector: z.string().min(1),
            }),
          }),
        },
        // After a decision is saved: rebuild that group's reports from saved files (no SQL, no Genie).
        semantic_report_refresh: {
          params: z.object({
            job_parameters: z.object({ group_path: z.string().startsWith('/Volumes/') }),
          }),
        },
        // "Create Genie Agent": one group's development Genie Agent on its Metric View, with its business questions.
        semantic_genie_agent: {
          params: z.object({
            job_parameters: z.object({
              group_path: z.string().startsWith('/Volumes/'),
              requested_by: z.string(),
            }),
          }),
        },
        // "Repair and recheck": applies people's decisions to one group's Metric View, then checks its numbers.
        semantic_repair: {
          params: z.object({
            job_parameters: z.object({
              group_path: z.string().startsWith('/Volumes/'),
              mode: z.literal('decisions'),
              requested_by: z.string(),
            }),
          }),
        },
      },
    }),
  ];
}
