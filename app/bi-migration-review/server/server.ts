import { createApp, files, getExecutionContext, jobs, server } from '@databricks/appkit';
import { createHash, randomUUID } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { isDeepStrictEqual } from 'node:util';
import path from 'node:path';
import { parse as parseYaml } from 'yaml';
import { stringify as stringifyYaml } from 'yaml';
import { z } from 'zod';
import type { Request, Response } from 'express';
import {
  INPUT_FOLDERS,
  MAPPINGS_FOLDER,
  MAPPING_FILE,
  countTableauFiles,
  inputFilesInFolder,
  migrationNameFromInput,
} from './migration-inputs';
import {
  NOT_BUILT_STATUSES,
  TABLE_DECISIONS_FILE,
  buildTableChoices,
  parseTableDecisions,
  proposedGroups,
  tableChoiceSchema,
  withColumnDetail,
  withGroupChoice,
  withNewGroup,
  withoutPlacement,
  withPlacement,
  withRename,
  withTableChoice,
  type GroupMember,
  type MatchEvidence,
  type ProposedGroup,
  type ProposedGrouping,
  type TableMatch,
  type UnplacedMember,
} from './table-choices';
import { approvalRuns, migrationJobParams, type GroupingApproval } from './approval-runs';
import { migrationInputsRoot, processingStatus } from './processing-run';
import { BUSINESS_QUESTIONS_DROPPED_FILE, questionsToShow, withDropped } from './business-questions';
import { GENIE_AGENT_FILE, parseGenieAgent } from './genie-agent';
import {
  appendDecision,
  DECISIONS_FILE,
  hasWorkForRepair,
  parseDecisionInputs,
  parseDecisions,
  REPAIR_HISTORY_FILE,
  repairRunsToShow,
  withStartedRun,
} from './decisions';
import {
  applyMappingEdit,
  MAPPING_CHANGES_FILE,
  MAPPING_FILE_NAME,
  MappingConflictError,
  mappingEditSchema,
  missingColumns,
  parseMappingChanges,
  type GroupMapping,
} from './mapping';

// Databricks Apps provide DATABRICKS_HOST at runtime; derive the URL used for workspace links from it.
if (!process.env.DATABRICKS_WORKSPACE_URL && process.env.DATABRICKS_HOST) {
  const host = process.env.DATABRICKS_HOST.replace(/\/$/, '');
  process.env.DATABRICKS_WORKSPACE_URL = host.startsWith('http') ? host : `https://${host}`;
}

type SemanticRunGroup = {
  group_id: string;
  display_name: string;
  group_path: string;
  report_path?: string;
  candidate_metric_view_fqn?: string;
  status: string;
};

const appRoot = process.cwd();
// Each browser sends the migration it is working on; this default is used until it has chosen one.
const defaultMigrationName = process.env.BI_MIGRATION_NAME ?? 'my-migration';
const defaultTargetCatalog = process.env.BI_MIGRATION_TARGET_CATALOG ?? 'main';
const defaultTargetSchema = process.env.BI_MIGRATION_TARGET_SCHEMA ?? 'superstore';
const volumeRoot = process.env.DATABRICKS_VOLUME_FILES?.replace(/\/$/, '') ?? '';
// The upload Volume this App was installed with. Requests never change it, so one page cannot move everyone's uploads.
const activeVolumeRoot = volumeRoot;
const namespaceSchema = z.string().min(1).max(255);
const migrationNameSchema = z
  .string()
  .trim()
  .min(2)
  .max(64)
  .transform((value) =>
    value
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, '-')
      .replace(/^-|-$/g, '')
  )
  .refine(Boolean, 'Enter a migration name using letters or numbers.');
const uploadExtensions = new Set(['.twb', '.twbx', '.tds', '.tdsx', '.txt', '.csv', '.json', '.yaml', '.yml', '.md']);
// Text files the Upload page can open: table lists (.txt too) and other mapping evidence.
const previewExtensions = new Set(['.txt', '.csv', '.json', '.yaml', '.yml', '.md']);
const absoluteVolumePathSchema = z
  .string()
  .trim()
  .startsWith('/Volumes/')
  .refine((value) => !value.split('/').includes('..'), 'Volume paths cannot contain parent traversal.');
function normalizeVolumePath(value: string) {
  return value.trim().replace(/\/+$/, '');
}

function volumeRootFromPath(value: string) {
  const match = normalizeVolumePath(value).match(/^\/Volumes\/([^/]+)\/([^/]+)\/([^/]+)/);
  return match ? `/Volumes/${match[1]}/${match[2]}/${match[3]}` : '';
}

function workspaceRunUrl(jobId: string | undefined, runId: number | null) {
  const workspaceUrl = process.env.DATABRICKS_WORKSPACE_URL?.replace(/\/$/, '');
  return workspaceUrl && jobId && runId ? `${workspaceUrl}/jobs/${jobId}/runs/${runId}` : null;
}

await createApp({
  plugins: [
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
  ],
  onPluginsReady(appkit) {
    appkit.server.extend((app) => {
      // Local development only: REPORT_PREVIEW_DIR holds reports built with local code (same /Volumes/... paths
      // under it). A file found there is read instead of the Volume's, so new reports can be seen before deploying.
      const previewDir =
        process.env.NODE_ENV === 'development' ? process.env.REPORT_PREVIEW_DIR?.replace(/\/$/, '') : undefined;
      const withPreview = <T extends { read: (filePath: string) => Promise<string> }>(handle: T): T =>
        previewDir
          ? new Proxy(handle, {
              get: (target, property) => {
                if (property === 'read')
                  return (filePath: string) =>
                    readFile(`${previewDir}${filePath}`, 'utf8').catch(() => target.read(filePath));
                const value = Reflect.get(target, property) as unknown;
                return typeof value === 'function' ? (value.bind(target) as unknown) : value;
              },
            })
          : handle;
      const volumeHandle = (request: Request) =>
        process.env.NODE_ENV === 'development'
          ? withPreview(appkit.files('files'))
          : appkit.files('files').asUser(request);
      // Run folders found by the run ID in their manifest; a run's folder never changes.
      const runPathsById = new Map<string, string>();
      const resolveSemanticRunPath = async (request: Request, root: string, runId: string) => {
        const known = runPathsById.get(`${root}|${runId}`);
        if (known) return known;
        const volume = volumeHandle(request);
        const entries = (await volume.list(`${root}/runs`)).map((entry) => normalizeVolumePath(entry.path ?? ''));
        // Older folders begin with the run ID; newer ones are <migration>--<time> and keep it in manifest.json.
        let matches = entries.filter((entryPath) => {
          const folderName = entryPath.split('/').pop() ?? '';
          return folderName === runId || folderName.startsWith(`${runId}--`);
        });
        if (!matches.length) {
          const runIds = await Promise.all(
            entries.map((entryPath) =>
              volume
                .read(`${entryPath}/manifest.json`)
                .then((content) => {
                  const id = (JSON.parse(content) as { workflow_run_id?: unknown }).workflow_run_id;
                  return typeof id === 'string' || typeof id === 'number' ? String(id) : '';
                })
                .catch(() => '')
            )
          );
          matches = entries.filter((_, index) => runIds[index] === runId);
        }
        if (matches.length === 1) {
          runPathsById.set(`${root}|${runId}`, matches[0]);
          return matches[0];
        }
        if (matches.length === 0) throw new Error(`Semantic workflow run ${runId} was not found.`);
        throw new Error(`Semantic workflow run ${runId} matches multiple retained folders.`);
      };
      const volumePathFromName = (name: string) =>
        /^([A-Za-z_][\w-]*)\.([A-Za-z_][\w-]*)\.([A-Za-z_][\w-]*)$/.test(name)
          ? `/Volumes/${name.split('.').join('/')}`
          : '';
      const volumeNameFromPath = (volumePath: string) => {
        const match = volumePath.match(/^\/Volumes\/([^/]+)\/([^/]+)\/([^/]+)$/);
        return match ? `${match[1]}.${match[2]}.${match[3]}` : volumePath;
      };
      // One folder per migration, directly in the upload Volume: <migration>/datasources/ and <migration>/mappings/.
      const migrationRoot = migrationInputsRoot;
      // The migration a request is for, or null if the name is invalid. Nothing about it is kept on the server,
      // so people using the App at the same time never switch each other's migration.
      const requestMigrationName = (value: unknown) => {
        const parsed = migrationNameSchema.safeParse(
          typeof value === 'string' && value.trim() ? value : defaultMigrationName
        );
        return parsed.success ? parsed.data : null;
      };
      // List the input folders themselves, so files added or deleted outside the App show up as they are.
      const listMigrationInputs = async (request: Request, root: string, name: string) => {
        if (!root) return [];
        const volume = volumeHandle(request);
        const listings = await Promise.all(
          INPUT_FOLDERS.map(async (folder) => {
            const folderPath = `${migrationRoot(root, name)}/${folder.folder}`;
            const entries = await volume.list(folderPath).catch(() => []);
            return inputFilesInFolder(folderPath, folder, entries);
          })
        );
        return listings.flat();
      };
      app.post('/api/migration-context', (request, response) => {
        const parsed = z.object({ name: migrationNameSchema }).safeParse(request.body);
        if (!parsed.success) {
          response.status(400).json({ error: parsed.error.issues[0]?.message ?? 'Enter a valid migration context.' });
          return;
        }
        // Only checks and tidies the name: the browser keeps it and sends it with each request.
        response.json({
          name: parsed.data.name,
          root: activeVolumeRoot ? migrationRoot(activeVolumeRoot, parsed.data.name) : null,
        });
      });
      // The browser that started a Propose run asks for that run's status by its ID.
      app.get('/api/processing-runs/:runId', async (request, response) => {
        const runId = Number(request.params.runId);
        if (!Number.isSafeInteger(runId) || runId <= 0) {
          response.status(400).json({ error: 'Invalid Job run ID.' });
          return;
        }
        const runResult = await appkit.jobs('semantic_proposal').getRun(runId);
        const runUrl = workspaceRunUrl(process.env.DATABRICKS_JOB_SEMANTIC_PROPOSAL, runId);
        if (!runResult.ok) {
          response.status(502).json({ error: `Could not read Job run ${runId}.`, runUrl });
          return;
        }
        const resultState = String(runResult.data.state?.result_state ?? '');
        const status = processingStatus(String(runResult.data.state?.life_cycle_state ?? ''), resultState);
        const label = 'Semantic grouping';
        response.json({
          runId,
          runUrl,
          status,
          message:
            status === 'running'
              ? `${label} job run ${runId} is running.`
              : status === 'complete'
                ? `${label} job run ${runId} completed.`
                : `Job run ${runId} finished with ${resultState || 'an error'}.`,
        });
      });

      app.get('/api/uploads', async (request, response) => {
        const requestedVolume =
          typeof request.query.volume === 'string' ? volumePathFromName(request.query.volume) : '';
        const selectedVolume = requestedVolume || activeVolumeRoot;
        const migrationName = requestMigrationName(request.query.migration);
        if (!migrationName) {
          response.status(400).json({ error: 'Enter a migration name using letters or numbers.' });
          return;
        }
        const files = await listMigrationInputs(request, selectedVolume, migrationName);
        response.json({
          migrationName,
          migrationRoot: selectedVolume ? migrationRoot(selectedVolume, migrationName) : null,
          storage: selectedVolume ? `Unity Catalog Volume: ${selectedVolume}` : 'Choose a Unity Catalog Volume',
          uploadDestination: selectedVolume
            ? { fullName: volumeNameFromPath(selectedVolume), path: selectedVolume }
            : null,
          files,
        });
      });

      const sendAppDocument = async (response: Response, fileName: string) => {
        try {
          response.type('text/markdown').send(await readFile(path.join(appRoot, 'docs', fileName), 'utf8'));
        } catch (error) {
          response.status(404).type('text/plain').send('Documentation is unavailable in this deployment.');
          console.error(`Could not load App document ${fileName}`, error);
        }
      };

      app.get('/api/docs/installation', async (_request, response) => {
        await sendAppDocument(response, 'INSTALLATION_GUIDE.md');
      });
      // Older links to the user guide now open the installation guide; usage lives on the Home page.
      app.get('/api/docs/project-plan', async (_request, response) => {
        await sendAppDocument(response, 'INSTALLATION_GUIDE.md');
      });

      app.get('/api/docs/mapping-guide', async (_request, response) => {
        await sendAppDocument(response, 'MAPPING_GUIDE.md');
      });

      app.get('/api/docs/release-notes', async (_request, response) => {
        await sendAppDocument(response, 'RELEASE_NOTES.md');
      });

      app.get('/api/session', async (request, response) => {
        // The Apps proxy sets these headers for every signed-in user, with or without user authorization.
        const headerUserName =
          request.header('x-forwarded-preferred-username') || request.header('x-forwarded-email') || '';
        try {
          const user = await appkit.asUser(request).run(async () => getExecutionContext().client.currentUser.me());
          response.json({
            displayName: user.displayName || user.userName || headerUserName || 'Databricks user',
            userName: user.userName || headerUserName,
            workspaceUrl: process.env.DATABRICKS_WORKSPACE_URL ?? null,
          });
        } catch (error) {
          console.warn(
            `Could not look up ${headerUserName || 'the signed-in user'} with their user token:`,
            error instanceof Error ? error.message : error
          );
          response.json({
            displayName: headerUserName || 'Signed-in Databricks user',
            userName: headerUserName,
            workspaceUrl: process.env.DATABRICKS_WORKSPACE_URL ?? null,
          });
        }
      });

      app.post('/api/volume-inputs/inspect', async (request, response) => {
        const parsed = z
          .object({ datasourcePath: absoluteVolumePathSchema, mappingPath: absoluteVolumePathSchema })
          .safeParse(request.body);
        if (!parsed.success) {
          response.status(400).json({ error: parsed.error.issues[0]?.message ?? 'Enter Unity Catalog Volume paths.' });
          return;
        }
        const datasourcesPath = normalizeVolumePath(parsed.data.datasourcePath);
        const mappingPath = normalizeVolumePath(parsed.data.mappingPath);
        const mappingIsFile = MAPPING_FILE.test(mappingPath);
        const mappingFolder = mappingIsFile ? mappingPath.slice(0, mappingPath.lastIndexOf('/')) : mappingPath;
        const volume = volumeHandle(request);
        // List folders instead of exists(): exists() does not report directories.
        const [datasourceCount, mappingEntries] = await Promise.all([
          countTableauFiles((folder) => volume.list(folder), datasourcesPath),
          volume.list(mappingFolder).catch(() => null),
        ]);
        const tableMappings = inputFilesInFolder(mappingFolder, MAPPINGS_FOLDER, mappingEntries ?? []).filter(
          (file) => MAPPING_FILE.test(file.name) && (!mappingIsFile || file.volumePath === mappingPath)
        );
        const problem =
          datasourceCount === null
            ? `${datasourcesPath} was not found, or the App cannot read it. Enter the folder that holds your Tableau files.`
            : datasourceCount === 0
              ? `${datasourcesPath} and its subfolders have no .tds, .tdsx, .twb, or .twbx files.`
              : tableMappings.length > 0
                ? null
                : mappingIsFile || !mappingEntries
                  ? `${mappingPath} was not found, or the App cannot read it.`
                  : `${mappingPath} has no table list. Enter a .txt, .csv, .yaml, or .json file, or a folder that holds one.`;
        if (problem) {
          response.status(404).json({ error: problem });
          return;
        }
        response.json({
          status: 'ready',
          datasourcesPath,
          mappingPath,
          datasourceCount,
          mappingFiles: tableMappings.map((file) => file.name),
        });
      });

      app.get('/api/semantic-runs', async (request, response) => {
        const requestedRoot = typeof request.query.root === 'string' ? request.query.root : '';
        const defaultRoot = process.env.DATASOURCE_SEMANTIC_OUTPUT_PATH ?? '';
        const parsedRoot = absoluteVolumePathSchema.safeParse(requestedRoot || defaultRoot);
        if (!parsedRoot.success) {
          response.status(400).json({ error: 'Enter the semantic workflow output folder as a /Volumes/... path.' });
          return;
        }
        const root = normalizeVolumePath(parsedRoot.data);
        try {
          const volume = volumeHandle(request);
          const entries = await volume.list(`${root}/runs`);
          const runs = await Promise.all(
            entries.map(async (entry) => {
              const entryPath = normalizeVolumePath(entry.path ?? '');
              const runFolder = entryPath.split('/').pop() ?? '';
              if (!runFolder) return null;
              const readJson = async <T>(artifactPath: string): Promise<T | null> =>
                volume
                  .read(artifactPath)
                  .then((content) => JSON.parse(content) as T)
                  .catch(() => null);
              const [manifest, groupsIndex, review, approval] = await Promise.all([
                readJson<{
                  workflow_run_id?: string;
                  migration_name?: string;
                  status?: string;
                  created_at?: string;
                  input?: { input_volume_path?: string };
                }>(`${entryPath}/manifest.json`),
                readJson<{
                  groups?: SemanticRunGroup[];
                  summary?: Record<string, number>;
                  table_mapping_skipped?: Array<{ file?: string; where?: string; reason?: string }>;
                }>(`${entryPath}/_internal/semantic-groups-index.json`),
                readJson<{ status?: string; headline?: string; totals?: Record<string, number> }>(
                  `${entryPath}/reports/index.json`
                ),
                readJson<GroupingApproval>(`${entryPath}/reports/grouping-approval.json`),
              ]);
              if (!manifest && !groupsIndex && !review) return null;
              const groups = await Promise.all(
                (groupsIndex?.groups ?? []).map(async (group) => {
                  const migrationReview = await readJson<{
                    readiness?: string;
                    status?: string;
                    gate?: { status?: string; headline?: string };
                    action_groups?: { groups?: Array<{ category?: string; items?: Array<{ settled?: boolean }> }> };
                    business_questions?: { answerable?: number; total?: number } | null;
                  }>(`${entryPath}/reports/groups/${group.group_id}/migration-review.json`);
                  return {
                    ...group,
                    readiness: migrationReview?.readiness ?? null,
                    gateStatus: migrationReview?.gate?.status ?? null,
                    gateHeadline: migrationReview?.gate?.headline ?? null,
                    migrationStatus: migrationReview?.status ?? null,
                    // What the group list shows under each name: items to decide (sign-off apart) and questions.
                    toDecide: migrationReview?.action_groups
                      ? (migrationReview.action_groups.groups ?? [])
                          .filter((item) => item.category !== 'sign_off')
                          .flatMap((item) => item.items ?? [])
                          .filter((item) => !item.settled).length
                      : null,
                    questions: migrationReview?.business_questions
                      ? {
                          answerable: migrationReview.business_questions.answerable ?? 0,
                          total: migrationReview.business_questions.total ?? 0,
                        }
                      : null,
                  };
                })
              );
              const runId = manifest?.workflow_run_id ?? runFolder.split('--')[0];
              if (manifest?.workflow_run_id) runPathsById.set(`${root}|${manifest.workflow_run_id}`, entryPath);
              return {
                runId,
                runFolder,
                // People know a run by its migration and start time; the run ID stays in Run details.
                migrationName:
                  manifest?.migration_name || migrationNameFromInput(manifest?.input?.input_volume_path) || runFolder,
                runPath: entryPath,
                createdAt: manifest?.created_at ?? null,
                inputVolumePath: manifest?.input?.input_volume_path ?? null,
                // Each finished group rewrites reports/index.json, so trust the manifest while migration is running.
                status:
                  manifest?.status === 'MIGRATION_RUNNING'
                    ? 'MIGRATION_RUNNING'
                    : (review?.status ?? manifest?.status ?? 'IN_PROGRESS'),
                manifestStatus: manifest?.status ?? null,
                supersededBy: null as string | null,
                headline:
                  review?.headline ?? `${groups.length} proposed semantic group${groups.length === 1 ? '' : 's'}.`,
                totals: review?.totals ?? groupsIndex?.summary ?? {},
                groups,
                // Mapping files and rows the Propose run could not use, so step 2 can list them.
                mappingSkipped: groupsIndex?.table_mapping_skipped ?? [],
                reportPath: `${entryPath}/reports/index.json`,
                approval: approval
                  ? {
                      approvedBy: approval.approved_by ?? null,
                      approvedAt: approval.approved_at ?? null,
                      migrationRunId: approval.migration_run_id ? String(approval.migration_run_id) : null,
                      migrationRunUrl: approval.migration_run_id
                        ? workspaceRunUrl(
                            process.env.DATABRICKS_JOB_SEMANTIC_MIGRATION,
                            Number(approval.migration_run_id)
                          )
                        : null,
                      // Every migration run of this proposal: the first approval, then each later build.
                      runs: approvalRuns(approval, (runId) =>
                        workspaceRunUrl(process.env.DATABRICKS_JOB_SEMANTIC_MIGRATION, runId)
                      ),
                    }
                  : null,
              };
            })
          );
          const sortedRuns = runs
            .filter((run): run is NonNullable<typeof run> => run !== null)
            .sort((left, right) => (right.createdAt ?? '').localeCompare(left.createdAt ?? ''));
          // Mirror the migration Job's resolver: the newest proposal for an input folder supersedes older ones.
          const newestPendingByInput = new Map<string, string>();
          for (const run of sortedRuns) {
            if (run.manifestStatus !== 'GROUPING_REVIEW_REQUIRED') continue;
            const inputKey = run.inputVolumePath ?? '';
            const newest = newestPendingByInput.get(inputKey);
            if (newest) run.supersededBy = newest;
            else newestPendingByInput.set(inputKey, run.runFolder);
          }
          response.json({ root, defaultRoot: normalizeVolumePath(defaultRoot), runs: sortedRuns });
        } catch (error) {
          response.status(404).json({
            error: 'Semantic workflow runs could not be loaded from this Volume folder.',
            detail: error instanceof Error ? error.message : String(error),
          });
        }
      });

      app.get('/api/semantic-runs/:runId/groups/:groupId', async (request, response) => {
        const parsed = z
          .object({
            root: absoluteVolumePathSchema,
            runId: z.string().regex(/^\d+$/),
            groupId: z.string().regex(/^[a-z0-9]+(?:-[a-z0-9]+)*$/),
          })
          .safeParse({ root: request.query.root, ...request.params });
        if (!parsed.success) {
          response.status(400).json({ error: 'A valid run folder and semantic group are required.' });
          return;
        }
        try {
          const volume = volumeHandle(request);
          const runPath = await resolveSemanticRunPath(
            request,
            normalizeVolumePath(parsed.data.root),
            parsed.data.runId
          );
          const groupReportPath = `${runPath}/reports/groups/${parsed.data.groupId}`;
          const readJson = async <T>(artifactPath: string): Promise<T | null> =>
            volume
              .read(artifactPath)
              .then((content) => JSON.parse(content) as T)
              .catch(() => null);
          const readText = async (artifactPath: string): Promise<string | null> =>
            volume.read(artifactPath).catch(() => null);
          const groupFolder = `${runPath}/groups/${parsed.data.groupId}`;
          const [
            groupsIndex,
            migrationReview,
            repairReview,
            sourceSummary,
            migrationReviewHtml,
            repairReviewHtml,
            decisions,
            mappingText,
            mappingChanges,
            groupManifest,
            repairHistory,
            droppedQuestions,
            genieAgentText,
          ] = await Promise.all([
            readJson<{ groups?: SemanticRunGroup[] }>(`${runPath}/_internal/semantic-groups-index.json`),
            readJson<Record<string, unknown>>(`${groupReportPath}/migration-review.json`),
            readJson<Record<string, unknown>>(`${groupReportPath}/repair-review.json`),
            readJson<Record<string, unknown>>(`${runPath}/groups/${parsed.data.groupId}/_internal/source-summary.json`),
            readText(`${groupReportPath}/migration-review.html`),
            readText(`${groupReportPath}/repair-review.html`),
            readText(`${runPath}/groups/${parsed.data.groupId}/${DECISIONS_FILE}`),
            readText(`${groupFolder}/${MAPPING_FILE_NAME}`),
            readText(`${groupFolder}/${MAPPING_CHANGES_FILE}`),
            readJson<{ datasources?: Array<{ datasource_name?: string; datasource_ir_path?: string }> }>(
              `${groupFolder}/_internal/group-manifest.json`
            ),
            readText(`${groupFolder}/${REPAIR_HISTORY_FILE}`),
            readText(`${groupFolder}/${BUSINESS_QUESTIONS_DROPPED_FILE}`),
            readText(`${groupFolder}/${GENIE_AGENT_FILE}`),
          ]);
          // The BI tables of the group's datasources and their columns: the mapping form lists each BI column
          // beside the Databricks table's columns, and offers the tables the mapping does not have yet.
          // The parser lists every relation at the top level (children are relation IDs).
          type Relation = {
            relation_type?: string;
            name?: string;
            columns?: Array<{ name?: string; datatype?: string }>;
          };
          const tableRelations = (relations: unknown[] = []): Relation[] =>
            relations.filter(
              (relation): relation is Relation =>
                typeof relation === 'object' &&
                relation !== null &&
                (relation as Relation).relation_type === 'table' &&
                Boolean((relation as Relation).name)
            );
          const sourceTables = (
            await Promise.all(
              (groupManifest?.datasources ?? []).map(async (datasource) => {
                const ir = datasource.datasource_ir_path
                  ? await readJson<{ datasource_name?: string; relations?: Relation[] }>(datasource.datasource_ir_path)
                  : null;
                return tableRelations(ir?.relations).map((relation) => ({
                  datasource: ir?.datasource_name ?? datasource.datasource_name ?? '',
                  table: relation.name ?? '',
                  columns: (relation.columns ?? []).flatMap((column) =>
                    column.name ? [{ name: column.name, datatype: column.datatype ?? '' }] : []
                  ),
                }));
              })
            )
          )
            .flat()
            // A group can hold several copies of a datasource (two workbooks embed it): list each table once.
            .filter(
              (source, index, all) =>
                all.findIndex((other) => other.datasource === source.datasource && other.table === source.table) ===
                index
            );
          const group = groupsIndex?.groups?.find((item) => item.group_id === parsed.data.groupId);
          if (!group) {
            response.status(404).json({ error: 'Semantic group was not found in this run.' });
            return;
          }
          response.json({
            group,
            sourceSummary,
            // The repair history as it is now: also a Repair and recheck started since the report was written.
            migrationReview: migrationReview && {
              ...migrationReview,
              repair_history: repairRunsToShow(migrationReview.repair_history, repairHistory, (runId) =>
                workspaceRunUrl(process.env.DATABRICKS_JOB_SEMANTIC_REPAIR, Number(runId))
              ),
              // Counted with the questions people dropped since the report was written.
              business_questions: questionsToShow(migrationReview.business_questions, droppedQuestions),
            },
            repairReview,
            decisions: parseDecisions(decisions),
            // The group's development Genie Agent, once the Datasource Genie Agent Job created it.
            genieAgent: parseGenieAgent(genieAgentText),
            mapping: mappingText ? (parseYaml(mappingText) as GroupMapping) : null,
            mappingChanges: parseMappingChanges(mappingChanges).changes,
            sourceTables,
            reports: {
              migrationReviewHtml,
              repairReviewHtml,
            },
            artifacts: {
              migrationReview: `${groupReportPath}/migration-review.json`,
              migrationReviewHtml: `${groupReportPath}/migration-review.html`,
              repairReview: `${groupReportPath}/repair-review.json`,
              repairReviewHtml: `${groupReportPath}/repair-review.html`,
            },
          });
        } catch (error) {
          response.status(404).json({
            error: 'Migration review artifacts are not available for this semantic group.',
            detail: error instanceof Error ? error.message : String(error),
          });
        }
      });

      const semanticGroupParams = z.object({
        root: absoluteVolumePathSchema,
        runId: z.string().regex(/^\d+$/),
        groupId: z.string().regex(/^[a-z0-9]+(?:-[a-z0-9]+)*$/),
      });
      // Start a Job for a semantic group. A Job the App is not configured with (a local .env without its ID) or a
      // start that fails comes back as a message, never as an error that stops the server.
      const startJob = async (
        job: 'semantic_report_refresh' | 'semantic_group' | 'semantic_repair' | 'semantic_genie_agent',
        jobParameters: Record<string, string>
      ): Promise<{ runId?: number; error?: string }> => {
        try {
          const result = await appkit.jobs(job).runNow({ job_parameters: jobParameters });
          return result.ok && result.data.run_id ? { runId: result.data.run_id } : { error: 'The Job did not start.' };
        } catch (error) {
          return { error: error instanceof Error ? error.message : String(error) };
        }
      };
      const signedInUser = (request: Request) =>
        request.header('x-forwarded-email') || request.header('x-forwarded-user') || '';

      // Save one decision on an action item, as the signed-in user (it needs write access to the output Volume).
      app.post('/api/semantic-runs/:runId/groups/:groupId/decisions', async (request, response) => {
        // One decision, or several at once (one answer for a table of items): written together, one report refresh.
        const body = (request.body ?? {}) as { root?: string; decision?: unknown; decisions?: unknown };
        const params = semanticGroupParams.safeParse({ root: body.root, ...request.params });
        const decisions = parseDecisionInputs(body);
        if (!params.success || !decisions.success) {
          response.status(400).json({
            error: decisions.success
              ? 'A valid run folder and semantic group are required.'
              : 'The decision is incomplete.',
            detail: decisions.success ? undefined : decisions.error.issues.map((issue) => issue.message).join(' '),
          });
          return;
        }
        try {
          const volume = volumeHandle(request);
          const runPath = await resolveSemanticRunPath(
            request,
            normalizeVolumePath(params.data.root),
            params.data.runId
          );
          const decisionsPath = `${runPath}/groups/${params.data.groupId}/${DECISIONS_FILE}`;
          const current = parseDecisions(await volume.read(decisionsPath).catch(() => null));
          const decidedBy = signedInUser(request) || 'unknown user';
          const now = new Date();
          const updated = decisions.data.reduce(
            (document, decision) => appendDecision(document, decision, { id: randomUUID(), decidedBy, now }),
            current
          );
          await volume.upload(decisionsPath, `${JSON.stringify(updated, null, 2)}\n`, { overwrite: true });
          // The App shows the decision at once; this rebuilds the saved reports (counts, gate, HTML) to match.
          // The decision is saved even when the refresh cannot start; the next refresh or run counts it.
          const refresh = await startJob('semantic_report_refresh', {
            group_path: `${runPath}/groups/${params.data.groupId}`,
          });
          response.json({
            decisions: updated,
            reportRefreshRunUrl: refresh.runId
              ? workspaceRunUrl(process.env.DATABRICKS_JOB_SEMANTIC_REPORT_REFRESH, refresh.runId)
              : null,
          });
        } catch (error) {
          response.status(403).json({
            error: 'The decision was not saved. Saving needs write access to the semantic workflow output Volume.',
            detail: error instanceof Error ? error.message : String(error),
          });
        }
      });

      // Drop a business question from the group (it is listed, not counted, and not used as a Genie Agent
      // benchmark), or keep one dropped before; saved as the signed-in user. No Job runs: the App counts drops live.
      app.post('/api/semantic-runs/:runId/groups/:groupId/business-questions', async (request, response) => {
        const body = (request.body ?? {}) as { root?: string; id?: unknown; question?: unknown; dropped?: unknown };
        const params = semanticGroupParams.safeParse({ root: body.root, ...request.params });
        const change = z
          .object({
            id: z.string().regex(/^[0-9a-f]{12}$/),
            question: z.string().max(500).optional(),
            dropped: z.boolean(),
          })
          .safeParse({ id: body.id, question: body.question, dropped: body.dropped });
        if (!params.success || !change.success) {
          response.status(400).json({ error: 'A valid run folder, semantic group, and question are required.' });
          return;
        }
        try {
          const volume = volumeHandle(request);
          const runPath = await resolveSemanticRunPath(
            request,
            normalizeVolumePath(params.data.root),
            params.data.runId
          );
          const droppedPath = `${runPath}/groups/${params.data.groupId}/${BUSINESS_QUESTIONS_DROPPED_FILE}`;
          const updated = withDropped(await volume.read(droppedPath).catch(() => null), {
            ...change.data,
            by: signedInUser(request) || 'unknown user',
            now: new Date(),
          });
          await volume.upload(droppedPath, `${JSON.stringify(updated, null, 2)}\n`, { overwrite: true });
          response.json({ dropped: updated });
        } catch (error) {
          response.status(403).json({
            error: 'The question was not saved. Saving needs write access to the semantic workflow output Volume.',
            detail: error instanceof Error ? error.message : String(error),
          });
        }
      });

      // Create (or update) the group's development Genie Agent: the Datasource Genie Agent Job puts the Metric View
      // and the answerable business questions in it, and grants the signed-in user Can manage.
      app.post('/api/semantic-runs/:runId/groups/:groupId/genie-agent', async (request, response) => {
        const body = (request.body ?? {}) as { root?: string };
        const params = semanticGroupParams.safeParse({ root: body.root, ...request.params });
        if (!params.success) {
          response.status(400).json({ error: 'A valid run folder and semantic group are required.' });
          return;
        }
        try {
          const runPath = await resolveSemanticRunPath(
            request,
            normalizeVolumePath(params.data.root),
            params.data.runId
          );
          const started = await startJob('semantic_genie_agent', {
            group_path: `${runPath}/groups/${params.data.groupId}`,
            requested_by: signedInUser(request),
          });
          if (!started.runId) {
            response.status(502).json({ error: 'The Genie Agent Job did not start.', detail: started.error });
            return;
          }
          response.json({ runUrl: workspaceRunUrl(process.env.DATABRICKS_JOB_SEMANTIC_GENIE_AGENT, started.runId) });
        } catch (error) {
          response.status(404).json({
            error: 'The semantic group was not found.',
            detail: error instanceof Error ? error.message : String(error),
          });
        }
      });

      // Change one table of the group's mapping, as the signed-in user; the table and columns must exist.
      app.post('/api/semantic-runs/:runId/groups/:groupId/mapping', async (request, response) => {
        const body = (request.body ?? {}) as { root?: string; edit?: unknown };
        const params = semanticGroupParams.safeParse({ root: body.root, ...request.params });
        const edit = mappingEditSchema.safeParse(body.edit);
        if (!params.success || !edit.success) {
          response.status(400).json({
            error: edit.success
              ? 'A valid run folder and semantic group are required.'
              : 'The mapping change is incomplete.',
            detail: edit.success ? undefined : edit.error.issues.map((issue) => issue.message).join(' '),
          });
          return;
        }
        let tableColumns: string[];
        try {
          tableColumns = await appkit.asUser(request).run(async () => {
            const client = getExecutionContext().client.toLegacyWorkspaceClient();
            const table = await client.tables.get({ full_name: edit.data.target_table });
            return (table.columns ?? []).flatMap((column) => (column.name ? [column.name] : []));
          });
        } catch (error) {
          response.status(400).json({
            error: `The Databricks table ${edit.data.target_table} was not found, or you cannot read it.`,
            detail: error instanceof Error ? error.message : String(error),
          });
          return;
        }
        const lacking = missingColumns(edit.data, tableColumns);
        if (lacking.length) {
          response.status(400).json({
            error: `${edit.data.target_table} has no column ${lacking.join(', ')}.`,
            detail: `Its columns: ${tableColumns.join(', ')}.`,
          });
          return;
        }
        try {
          const volume = volumeHandle(request);
          const runPath = await resolveSemanticRunPath(
            request,
            normalizeVolumePath(params.data.root),
            params.data.runId
          );
          const groupFolder = `${runPath}/groups/${params.data.groupId}`;
          const current = parseYaml(await volume.read(`${groupFolder}/${MAPPING_FILE_NAME}`)) as GroupMapping;
          let applied: ReturnType<typeof applyMappingEdit>;
          try {
            applied = applyMappingEdit(current, edit.data);
          } catch (error) {
            if (!(error instanceof MappingConflictError)) throw error;
            response.status(409).json({ error: error.message });
            return;
          }
          const { mapping, before, after } = applied;
          if (before && isDeepStrictEqual(before, after)) {
            response.status(400).json({
              error: 'Nothing changed: the mapping already reads these columns. Pick a different column, then save.',
            });
            return;
          }
          const changes = parseMappingChanges(
            await volume.read(`${groupFolder}/${MAPPING_CHANGES_FILE}`).catch(() => null)
          );
          changes.changes.push({
            id: randomUUID(),
            datasource: edit.data.datasource,
            table: edit.data.table,
            before,
            after,
            note: edit.data.note,
            ...(edit.data.item_id ? { item_id: edit.data.item_id } : {}),
            changed_by: signedInUser(request) || 'unknown user',
            changed_at: new Date().toISOString().replace(/\.\d{3}Z$/, '+00:00'),
          });
          await volume.upload(`${groupFolder}/${MAPPING_FILE_NAME}`, stringifyYaml(mapping), { overwrite: true });
          await volume.upload(`${groupFolder}/${MAPPING_CHANGES_FILE}`, `${JSON.stringify(changes, null, 2)}\n`, {
            overwrite: true,
          });
          response.json({ mapping, mappingChanges: changes.changes });
        } catch (error) {
          response.status(403).json({
            error:
              'The mapping change was not saved. Saving needs write access to the semantic workflow output Volume.',
            detail: error instanceof Error ? error.message : String(error),
          });
        }
      });

      // Build one group's Metric View again from its mapping: import, evaluation, repair, and number check.
      app.post('/api/semantic-runs/:runId/groups/:groupId/rebuild', async (request, response) => {
        const body = (request.body ?? {}) as { root?: string };
        const params = semanticGroupParams.safeParse({ root: body.root, ...request.params });
        if (!params.success) {
          response.status(400).json({ error: 'A valid run folder and semantic group are required.' });
          return;
        }
        let jobParameters: { workflow_run_id: string; semantic_groups_index_path: string; group_selector: string };
        try {
          const runPath = await resolveSemanticRunPath(
            request,
            normalizeVolumePath(params.data.root),
            params.data.runId
          );
          const indexPath = `${runPath}/_internal/semantic-groups-index.json`;
          const index = JSON.parse(await volumeHandle(request).read(indexPath)) as {
            workflow_run_id?: string;
            groups?: SemanticRunGroup[];
          };
          const position = (index.groups ?? []).findIndex((group) => group.group_id === params.data.groupId);
          if (position < 0) throw new Error('Semantic group was not found in this run.');
          // The selector the migration Job gives each group: its position and name.
          jobParameters = {
            workflow_run_id: String(index.workflow_run_id ?? params.data.runId),
            semantic_groups_index_path: indexPath,
            group_selector: `${position}|${index.groups?.[position]?.display_name ?? params.data.groupId}`,
          };
        } catch (error) {
          response.status(404).json({ error: error instanceof Error ? error.message : 'Semantic group not found.' });
          return;
        }
        const group = await startJob('semantic_group', jobParameters);
        if (!group.runId) {
          response.status(502).json({ error: 'The semantic group Job could not be started.', detail: group.error });
          return;
        }
        response.status(202).json({
          runId: group.runId,
          runUrl: workspaceRunUrl(process.env.DATABRICKS_JOB_SEMANTIC_GROUP, group.runId),
        });
      });

      // Approve and build groups of a proposal approved before (left out then, brought back, or made in step 2 since):
      // one migration Job run, which applies the step 2 answers (groups, then tables) and builds exactly these groups.
      // It records the approval beside the first one, with who and when.
      const buildGroupsLater = async (
        request: Request,
        runPath: string,
        groups: Array<{ key: string; name: string }>
      ) => {
        const runFolder = runPath.split('/').pop() ?? '';
        let runId: number | undefined;
        let error: string | undefined;
        try {
          const result = await appkit.jobs('semantic_migration').runNow({
            job_parameters: {
              proposal_run_id: runFolder,
              approved_by: signedInUser(request),
              build_groups: groups.map((group) => group.key).join(','),
            },
          });
          if (result.ok && result.data.run_id) runId = result.data.run_id;
          else error = 'The migration Job did not start.';
        } catch (cause) {
          error = cause instanceof Error ? cause.message : String(cause);
        }
        const runUrl = runId ? workspaceRunUrl(process.env.DATABRICKS_JOB_SEMANTIC_MIGRATION, runId) : null;
        return groups.map((group) => ({ groupId: group.key, displayName: group.name, runId, runUrl, error }));
      };

      // Step 2 after a first approval: build the groups brought back and settled, without a new Propose run.
      app.post('/api/semantic-runs/:runId/build-groups', async (request, response) => {
        const body = (request.body ?? {}) as { root?: string };
        const parsed = z
          .object({ runId: z.string().regex(/^\d+$/), root: absoluteVolumePathSchema })
          .safeParse({ ...request.params, root: body.root });
        if (!parsed.success) {
          response.status(400).json({ error: 'A valid run is required.' });
          return;
        }
        let runPath: string;
        try {
          runPath = await resolveSemanticRunPath(request, normalizeVolumePath(parsed.data.root), parsed.data.runId);
        } catch (error) {
          response.status(404).json({ error: error instanceof Error ? error.message : 'The run was not found.' });
          return;
        }
        const current = await loadTableChoices(request, runPath);
        if (!current.approved) {
          response.status(409).json({ error: 'This proposal is not approved yet: approve it in step 2.' });
          return;
        }
        if (current.view.open) {
          response.status(409).json({
            error: `Answer ${current.view.open} table ${current.view.open === 1 ? 'question' : 'questions'} first.`,
          });
          return;
        }
        const groups = current.view.groups
          .filter((group) => !group.built && group.datasources.some((item) => item.state === 'ready'))
          .map((group) => ({ key: group.groupId, name: group.displayName }));
        if (!groups.length) {
          response.status(409).json({ error: 'No group to build: bring a group back first.' });
          return;
        }
        const started = await buildGroupsLater(request, runPath, groups);
        if (!started[0]?.runId) {
          response.status(502).json({ error: 'The migration Job could not be started.', detail: started[0]?.error });
          return;
        }
        response.status(202).json({ started });
      });

      // Step 3, a group left out in step 2 and not built: bring its datasources back and build it.
      app.post('/api/semantic-runs/:runId/groups/:groupId/build-left-out', async (request, response) => {
        const body = (request.body ?? {}) as { root?: string };
        const params = semanticGroupParams.safeParse({ root: body.root, ...request.params });
        if (!params.success) {
          response.status(400).json({ error: 'A valid run folder and semantic group are required.' });
          return;
        }
        const volume = volumeHandle(request);
        let runPath: string;
        let target: { key: string; name: string };
        try {
          runPath = await resolveSemanticRunPath(request, normalizeVolumePath(params.data.root), params.data.runId);
          const current = await loadTableChoices(request, runPath);
          const key = current.keyOf.get(params.data.groupId) ?? params.data.groupId;
          const group = current.view.groups.find((item) => item.groupId === key);
          if (!group) throw new Error('Semantic group was not found in this run.');
          if (!current.approved || group.built) {
            response.status(409).json({
              error: current.approved
                ? 'This group is built already. Use Rebuild this group instead.'
                : 'This proposal is not approved yet: bring the group back in step 2.',
            });
            return;
          }
          const ids = group.datasources.filter((item) => item.state === 'left_out').map((item) => item.datasourceId);
          const decisions = withGroupChoice(
            current.decisions,
            ids,
            { reset: true },
            signedInUser(request) || 'unknown user',
            new Date().toISOString()
          );
          // Its tables must be settled to build it: a close call or a missing table is answered in step 2.
          const after = buildTableChoices({ ...current.inputs, decisions }).groups.find((item) => item.groupId === key);
          if (!after || after.open) {
            response.status(409).json({
              error: `${group.displayName} has ${after?.open ?? 0} table ${after?.open === 1 ? 'question' : 'questions'} to answer first: bring it back in step 2, check its tables, and build it there.`,
            });
            return;
          }
          await volume.upload(`${runPath}/${TABLE_DECISIONS_FILE}`, JSON.stringify(decisions, null, 2), {
            overwrite: true,
          });
          target = { key, name: group.displayName };
        } catch (error) {
          response.status(404).json({ error: error instanceof Error ? error.message : 'Semantic group not found.' });
          return;
        }
        const [started] = await buildGroupsLater(request, runPath, [target]);
        if (!started?.runId) {
          response.status(502).json({ error: 'The migration Job could not be started.', detail: started?.error });
          return;
        }
        response.status(202).json({ runId: started.runId, runUrl: started.runUrl });
      });

      // Build one group's reports again from its saved files, with the deployed report code: for a report an older
      // workflow version wrote. The report refresh Job reads files and writes reports only (no SQL, no Genie Code).
      app.post('/api/semantic-runs/:runId/groups/:groupId/refresh-report', async (request, response) => {
        const body = (request.body ?? {}) as { root?: string };
        const params = semanticGroupParams.safeParse({ root: body.root, ...request.params });
        if (!params.success) {
          response.status(400).json({ error: 'A valid run folder and semantic group are required.' });
          return;
        }
        let groupPath: string;
        try {
          const runPath = await resolveSemanticRunPath(
            request,
            normalizeVolumePath(params.data.root),
            params.data.runId
          );
          groupPath = `${runPath}/groups/${params.data.groupId}`;
        } catch (error) {
          response.status(404).json({ error: error instanceof Error ? error.message : 'Semantic group not found.' });
          return;
        }
        const refresh = await startJob('semantic_report_refresh', { group_path: groupPath });
        if (!refresh.runId) {
          response.status(502).json({ error: 'The report refresh Job could not be started.', detail: refresh.error });
          return;
        }
        response.status(202).json({
          runId: refresh.runId,
          runUrl: workspaceRunUrl(process.env.DATABRICKS_JOB_SEMANTIC_REPORT_REFRESH, refresh.runId),
        });
      });

      // Apply the group's decisions: the repair Job edits the Metric View as decided, deploys it, and checks numbers.
      app.post('/api/semantic-runs/:runId/groups/:groupId/recheck', async (request, response) => {
        const body = (request.body ?? {}) as { root?: string };
        const params = semanticGroupParams.safeParse({ root: body.root, ...request.params });
        if (!params.success) {
          response.status(400).json({ error: 'A valid run folder and semantic group are required.' });
          return;
        }
        let groupPath: string;
        try {
          const runPath = await resolveSemanticRunPath(
            request,
            normalizeVolumePath(params.data.root),
            params.data.runId
          );
          groupPath = `${runPath}/groups/${params.data.groupId}`;
          const decisions = parseDecisions(
            await volumeHandle(request)
              .read(`${groupPath}/${DECISIONS_FILE}`)
              .catch(() => null)
          );
          if (!hasWorkForRepair(decisions)) {
            response.status(409).json({
              error:
                'No decision changes the Metric View yet. Pick an option that edits it, or asks Genie Code to build or fix it.',
            });
            return;
          }
        } catch (error) {
          response.status(404).json({ error: error instanceof Error ? error.message : 'Semantic group not found.' });
          return;
        }
        const repair = await startJob('semantic_repair', {
          group_path: groupPath,
          mode: 'decisions',
          requested_by: signedInUser(request),
        });
        if (!repair.runId) {
          response.status(502).json({ error: 'The semantic repair Job could not be started.', detail: repair.error });
          return;
        }
        const runUrl = workspaceRunUrl(process.env.DATABRICKS_JOB_SEMANTIC_REPAIR, repair.runId);
        // The group's repair history lists the run from now on; its last step adds the outcome.
        try {
          const volume = volumeHandle(request);
          const historyPath = `${groupPath}/${REPAIR_HISTORY_FILE}`;
          const history = withStartedRun(await volume.read(historyPath).catch(() => null), {
            groupPath,
            runId: String(repair.runId),
            runUrl,
            requestedBy: signedInUser(request),
            now: new Date(),
          });
          await volume.upload(historyPath, `${JSON.stringify(history, null, 2)}\n`, { overwrite: true });
        } catch (error) {
          console.warn('The repair history was not updated:', error);
        }
        response.status(202).json({ runId: repair.runId, runUrl });
      });

      // Step 2: the groups, each datasource's tables, what needs a person, and their answers (server/table-choices.ts).
      const loadTableChoices = async (request: Request, runPath: string) => {
        const volume = volumeHandle(request);
        const readJson = async <T>(artifactPath: string): Promise<T | null> =>
          volume
            .read(artifactPath)
            .then((content) => JSON.parse(content) as T)
            .catch(() => null);
        type IndexGroup = {
          group_id: string;
          step2_key?: string;
          display_name?: string;
          group_manifest_path?: string;
          status?: string;
        };
        const [groupsIndex, manifest, check, decisionsText, approval, proposedFile] = await Promise.all([
          readJson<{
            groups?: IndexGroup[];
            table_matches?: TableMatch[];
            unplaced_datasources?: UnplacedMember[];
          }>(`${runPath}/_internal/semantic-groups-index.json`),
          readJson<{ status?: string }>(`${runPath}/manifest.json`),
          readJson<{ listed_schemas?: string[]; listed_tables?: string[] }>(
            `${runPath}/_internal/table-mapping-check.json`
          ),
          volume.read(`${runPath}/${TABLE_DECISIONS_FILE}`).catch(() => null),
          readJson<{ approved_by?: string }>(`${runPath}/reports/grouping-approval.json`),
          readJson<ProposedGrouping>(`${runPath}/_internal/semantic-groups-proposed.json`),
        ]);
        // Column detail comes with the summary; runs proposed before that read it from the full evidence.
        const summaryMatches = groupsIndex?.table_matches ?? [];
        const needsDetail = summaryMatches.some((match) => !match.column_names?.length);
        const evidence = needsDetail
          ? await readJson<MatchEvidence>(`${runPath}/_internal/table-matching/matches.json`)
          : null;
        const matches = withColumnDetail(summaryMatches, evidence);
        const indexGroups = groupsIndex?.groups ?? [];
        const keyOf = new Map(indexGroups.map((group) => [group.group_id, group.step2_key ?? group.group_id]));
        // Propose's grouping as it saved it; runs proposed before it was saved read their groups from the index
        // (a run's groups change only once it is approved, and then Propose's grouping is saved first).
        const proposed = proposedFile
          ? proposedGroups(proposedFile, new Map(matches.map((match) => [match.datasource_id, match.datasource_name])))
          : {
              groups: await Promise.all(
                indexGroups.map(async (group): Promise<ProposedGroup> => {
                  const groupManifest = group.group_manifest_path
                    ? await readJson<{
                        datasources?: GroupMember[];
                        supporting_datasources?: GroupMember[];
                        left_out_datasources?: Array<GroupMember & { role?: string }>;
                        grouping_confidence?: number;
                        grouping_rationale?: string;
                      }>(group.group_manifest_path)
                    : null;
                  // Datasources the migration set aside (left out in step 2) still belong to their group.
                  const setAside = groupManifest?.left_out_datasources ?? [];
                  return {
                    groupId: keyOf.get(group.group_id) ?? group.group_id,
                    displayName: group.display_name ?? group.group_id,
                    datasources: [
                      ...(groupManifest?.datasources ?? []),
                      ...setAside.filter((member) => member.role !== 'supporting_datasources'),
                    ],
                    supporting: [
                      ...(groupManifest?.supporting_datasources ?? []),
                      ...setAside.filter((member) => member.role === 'supporting_datasources'),
                    ],
                    confidence: groupManifest?.grouping_confidence ?? null,
                    rationale: groupManifest?.grouping_rationale ?? null,
                  };
                })
              ),
              unplaced: groupsIndex?.unplaced_datasources ?? [],
            };
        const searchedSchemas = Array.from(
          new Set([
            ...(check?.listed_schemas ?? []),
            ...(check?.listed_tables ?? []).map((table) => table.split('.').slice(0, 2).join('.')),
          ])
        );
        const decisions = parseTableDecisions(decisionsText);
        // After the first approval the groups built are locked; the others stay open in step 2, to be built later.
        const approved = Boolean(approval);
        const builtGroupIds = new Set(
          approved
            ? indexGroups
                .filter((group) => !NOT_BUILT_STATUSES.has(group.status ?? ''))
                .map((group) => keyOf.get(group.group_id) ?? group.group_id)
            : []
        );
        const inputs = {
          groups: proposed.groups,
          unplaced: proposed.unplaced,
          matches,
          searchedSchemas,
          builtGroupIds,
        };
        const view = buildTableChoices({ ...inputs, decisions });
        return {
          // Older runs found no tables: step 2 shows them as before.
          available: matches.length > 0,
          approved,
          editable: approved
            ? view.groups.some((group) => !group.built) || view.unplaced.length > 0
            : manifest?.status === 'GROUPING_REVIEW_REQUIRED',
          matches,
          decisions,
          inputs,
          keyOf,
          view,
        };
      };

      app.get('/api/semantic-runs/:runId/tables', async (request, response) => {
        const parsed = z
          .object({ runId: z.string().regex(/^\d+$/), root: absoluteVolumePathSchema })
          .safeParse({ ...request.params, root: request.query.root });
        if (!parsed.success) {
          response.status(400).json({ error: 'A valid run is required.' });
          return;
        }
        try {
          const runPath = await resolveSemanticRunPath(
            request,
            normalizeVolumePath(parsed.data.root),
            parsed.data.runId
          );
          const { available, approved, editable, view } = await loadTableChoices(request, runPath);
          response.json({ available, approved, editable, ...view });
        } catch (error) {
          response.status(404).json({ error: error instanceof Error ? error.message : 'The run was not found.' });
        }
      });

      app.post('/api/semantic-runs/:runId/tables', async (request, response) => {
        const body = (request.body ?? {}) as Record<string, unknown>;
        const params = z
          .object({ runId: z.string().regex(/^\d+$/), root: absoluteVolumePathSchema })
          .safeParse({ ...request.params, root: body.root });
        const choice = tableChoiceSchema.safeParse(body);
        if (!params.success || !choice.success) {
          response.status(400).json({
            error: choice.success ? 'A valid run is required.' : (choice.error.issues[0]?.message ?? 'Invalid answer.'),
          });
          return;
        }
        let runPath: string;
        try {
          runPath = await resolveSemanticRunPath(request, normalizeVolumePath(params.data.root), params.data.runId);
        } catch (error) {
          response.status(404).json({ error: error instanceof Error ? error.message : 'The run was not found.' });
          return;
        }
        const current = await loadTableChoices(request, runPath);
        if (!current.editable) {
          response
            .status(409)
            .json({ error: 'This proposal is no longer awaiting approval, so its tables cannot change.' });
          return;
        }
        const answer = choice.data;
        const view = current.view;
        const answeredGroup = view.groups.find((group) =>
          answer.groupId
            ? group.groupId === answer.groupId
            : group.datasources.some((item) => item.datasourceId === answer.datasourceId)
        );
        if (answeredGroup?.built) {
          response.status(409).json({
            error: `${answeredGroup.displayName} is built already. Change it in step 3, then rebuild it.`,
          });
          return;
        }
        const waiting = [...view.unplaced, ...view.notMigrated].some(
          (item) => item.datasourceId === answer.datasourceId
        );
        if (
          answer.groupId
            ? !answeredGroup?.datasources.length
            : !answeredGroup &&
              !waiting &&
              !current.matches.some((match) => match.datasource_id === answer.datasourceId)
        ) {
          response.status(404).json({ error: 'That datasource or group is not in this proposal.' });
          return;
        }
        if (answer.datasourceId && answer.tables && !answeredGroup) {
          response.status(409).json({ error: 'Put this datasource in a group first, then choose its tables.' });
          return;
        }
        // A group name is used once: it names the group's folder and its Metric View.
        const newName = answer.rename ?? answer.newGroup;
        if (
          newName &&
          view.groups.some(
            (group) => group.groupId !== answer.groupId && group.displayName.toLowerCase() === newName.toLowerCase()
          )
        ) {
          response.status(409).json({ error: `Another group is named ${newName}. Choose another name.` });
          return;
        }
        if (answer.moveTo) {
          const target = view.groups.find((group) => group.groupId === answer.moveTo);
          if (!target || target.built) {
            response.status(409).json({
              error: target
                ? `${target.displayName} is built already: datasources cannot join it. Make a new group instead.`
                : 'That group is not in this proposal.',
            });
            return;
          }
          if (target === answeredGroup) {
            response.status(409).json({ error: `It is in ${target.displayName} already.` });
            return;
          }
        }
        if (answer.resetPlacement) {
          // Undo sends the datasource back to the group Propose gave it, which must not be built.
          const home = current.inputs.groups.find((group) =>
            [...group.datasources, ...group.supporting].some((member) => member.datasource_id === answer.datasourceId)
          );
          if (!current.decisions.placements?.[answer.datasourceId ?? '']) {
            response.status(409).json({ error: 'This datasource was not moved.' });
            return;
          }
          if (home && current.inputs.builtGroupIds.has(home.groupId)) {
            response.status(409).json({ error: `${home.displayName} is built already, so the move cannot be undone.` });
            return;
          }
        }
        // Each chosen table must exist and be readable by the person choosing it; Metric Views are never sources.
        for (const table of answer.tables ?? []) {
          try {
            const tableType = await appkit.asUser(request).run(async () => {
              const client = getExecutionContext().client.toLegacyWorkspaceClient();
              return (await client.tables.get({ full_name: table })).table_type;
            });
            if (String(tableType) === 'METRIC_VIEW') {
              response.status(400).json({ error: `${table} is a Metric View. Choose the table that holds the data.` });
              return;
            }
          } catch (error) {
            response.status(400).json({
              error: `The Databricks table ${table} was not found, or you cannot read it.`,
              detail: error instanceof Error ? error.message : String(error),
            });
            return;
          }
        }
        const decidedBy = signedInUser(request) || 'unknown user';
        const decidedAt = new Date().toISOString();
        const datasourceId = answer.datasourceId ?? '';
        const decisions = answer.rename
          ? withRename(
              current.decisions,
              answer.groupId ?? '',
              answer.rename,
              answeredGroup?.proposedName ?? null,
              decidedBy,
              decidedAt
            )
          : answer.groupId
            ? withGroupChoice(
                current.decisions,
                answeredGroup?.datasources.map((item) => item.datasourceId) ?? [],
                answer,
                decidedBy,
                decidedAt
              )
            : answer.moveTo
              ? withPlacement(current.decisions, datasourceId, answer.moveTo, decidedBy, decidedAt)
              : answer.newGroup
                ? withNewGroup(
                    current.decisions,
                    datasourceId,
                    answer.newGroup,
                    `new-${randomUUID().slice(0, 8)}`,
                    decidedBy,
                    decidedAt
                  )
                : answer.resetPlacement
                  ? withoutPlacement(current.decisions, datasourceId)
                  : withTableChoice(current.decisions, answer, decidedBy, decidedAt);
        await volumeHandle(request).upload(`${runPath}/${TABLE_DECISIONS_FILE}`, JSON.stringify(decisions, null, 2), {
          overwrite: true,
        });
        const saved = await loadTableChoices(request, runPath);
        response.json({
          available: saved.available,
          approved: saved.approved,
          editable: saved.editable,
          ...saved.view,
        });
      });

      app.post('/api/semantic-runs/:runId/migrate', async (request, response) => {
        const parsed = z
          .object({ runId: z.string().regex(/^\d+$/), root: absoluteVolumePathSchema.optional() })
          .safeParse({ ...request.params, root: (request.body as { root?: string } | undefined)?.root });
        if (!parsed.success) {
          response.status(400).json({ error: 'A valid proposal run is required.' });
          return;
        }
        const root = normalizeVolumePath(parsed.data.root ?? process.env.DATASOURCE_SEMANTIC_OUTPUT_PATH ?? '');
        type RunManifest = { status?: string; created_at?: string; input?: { input_volume_path?: string } };
        const volume = volumeHandle(request);
        const readManifest = (runPath: string) =>
          volume
            .read(`${runPath}/manifest.json`)
            .then((content) => JSON.parse(content) as RunManifest)
            .catch(() => null);
        let runPath: string;
        try {
          runPath = await resolveSemanticRunPath(request, root, parsed.data.runId);
        } catch (error) {
          response.status(404).json({ error: error instanceof Error ? error.message : 'Proposal run not found.' });
          return;
        }
        // Same rules as the migration Job's resolver, checked up front so the user gets an immediate answer.
        const manifest = await readManifest(runPath);
        if (manifest?.status !== 'GROUPING_REVIEW_REQUIRED') {
          response.status(409).json({
            error: `This proposal is not awaiting approval (status ${manifest?.status ?? 'unknown'}). It has already been sent to migration or has not finished proposing.`,
          });
          return;
        }
        const otherRuns = (await volume.list(`${root}/runs`))
          .map((entry) => normalizeVolumePath(entry.path ?? ''))
          .filter((entryPath) => entryPath && entryPath !== runPath);
        for (const otherPath of otherRuns) {
          const other = await readManifest(otherPath);
          if (
            other?.status === 'GROUPING_REVIEW_REQUIRED' &&
            other.input?.input_volume_path === manifest.input?.input_volume_path &&
            (other.created_at ?? '') > (manifest.created_at ?? '')
          ) {
            response.status(409).json({
              error: `A newer proposal for the same input exists (${otherPath.split('/').pop()}). Approve that run instead.`,
            });
            return;
          }
        }
        // Every datasource of a group needs tables, or to be left out, before its group is built.
        const tableChoices = await loadTableChoices(request, runPath);
        if (tableChoices.available && !tableChoices.view.settled) {
          response.status(409).json({
            error: `Answer ${tableChoices.view.open} table ${tableChoices.view.open === 1 ? 'question' : 'questions'} in step 2 before approving.`,
          });
          return;
        }
        const runFolder = runPath.split('/').pop() ?? parsed.data.runId;
        // Leave approved_by empty when no signed-in user is forwarded; the Job then records who started the run.
        const approvedBy = request.header('x-forwarded-email') || request.header('x-forwarded-user') || '';
        const jobResult = await appkit.jobs('semantic_migration').runNow({
          job_parameters: { proposal_run_id: runFolder, approved_by: approvedBy },
        });
        if (!jobResult.ok || !jobResult.data.run_id) {
          response.status(502).json({ error: 'Semantic migration Job submission failed.' });
          return;
        }
        response.status(202).json({
          runId: jobResult.data.run_id,
          proposalRunFolder: runFolder,
          runUrl: workspaceRunUrl(process.env.DATABRICKS_JOB_SEMANTIC_MIGRATION, jobResult.data.run_id),
        });
      });

      app.get('/api/semantic-migrations/:migrationRunId', async (request, response) => {
        const parsed = z.object({ migrationRunId: z.coerce.number().int().positive() }).safeParse(request.params);
        if (!parsed.success) {
          response.status(400).json({ error: 'A valid migration run ID is required.' });
          return;
        }
        const run = await appkit.jobs('semantic_migration').getRun(parsed.data.migrationRunId);
        if (!run.ok) {
          response.status(502).json({ error: 'Could not read the migration run.' });
          return;
        }
        const approveTask = run.data.tasks?.find((task) => task.task_key === 'approve_semantic_groups');
        const approveLifeCycle = String(approveTask?.state?.life_cycle_state ?? 'PENDING');
        const approveResult = String(approveTask?.state?.result_state ?? '');
        let approval: 'pending' | 'approved' | 'rejected' = 'pending';
        let approvalError: string | null = null;
        if (approveResult === 'SUCCESS') approval = 'approved';
        else if (approveResult && approveLifeCycle === 'TERMINATED') approval = 'rejected';
        else if (['INTERNAL_ERROR', 'SKIPPED'].includes(approveLifeCycle)) approval = 'rejected';
        if (approval === 'rejected' && approveTask?.run_id) {
          const output = await appkit.jobs('semantic_migration').getRunOutput(approveTask.run_id);
          approvalError = output.ok
            ? (output.data.error ?? approveTask.state?.state_message ?? null)
            : (approveTask.state?.state_message ?? null);
        }
        response.json({
          runId: parsed.data.migrationRunId,
          lifeCycleState: String(run.data.state?.life_cycle_state ?? ''),
          resultState: String(run.data.state?.result_state ?? ''),
          approval,
          approvalError,
          runUrl: workspaceRunUrl(process.env.DATABRICKS_JOB_SEMANTIC_MIGRATION, parsed.data.migrationRunId),
        });
      });

      app.get('/api/uploads/:fileName/content', async (request, response) => {
        const fileName = request.params.fileName;
        const extension = path.extname(fileName).toLowerCase();
        if (path.basename(fileName) !== fileName || !previewExtensions.has(extension)) {
          response.status(400).json({ error: 'Only uploaded mapping evidence can be previewed.' });
          return;
        }
        try {
          const migrationName = requestMigrationName(request.query.migration);
          if (!migrationName) throw new Error('Invalid migration name.');
          const files = await listMigrationInputs(request, activeVolumeRoot, migrationName);
          const record = files.find((item) => item.name === fileName);
          if (!record) throw new Error('Mapping evidence was not found.');
          const content = await volumeHandle(request).read(record.volumePath);
          response.json({ name: fileName, content });
        } catch {
          response.status(404).json({ error: 'Mapping evidence was not found.' });
        }
      });

      app.get('/api/databricks/targets', async (request, response) => {
        try {
          const catalog = namespaceSchema.parse(request.query.catalog ?? defaultTargetCatalog);
          const schema = namespaceSchema.parse(request.query.schema ?? defaultTargetSchema);
          const tables = await appkit.asUser(request).run(async () => {
            const client = getExecutionContext().client.toLegacyWorkspaceClient();
            const values = [];
            for await (const table of client.tables.list({
              catalog_name: catalog,
              schema_name: schema,
              max_results: 0,
              omit_properties: true,
              omit_username: true,
            })) {
              if (!table.full_name) continue;
              values.push({
                fullName: table.full_name,
                name: table.name ?? table.full_name,
                tableType: table.table_type ?? 'UNKNOWN',
                comment: table.comment,
                columns: (table.columns ?? []).flatMap((column) =>
                  column.name ? [{ name: column.name, type: column.type_text ?? String(column.type_name ?? '') }] : []
                ),
              });
            }
            return values.sort((left, right) => left.name.localeCompare(right.name));
          });
          response.json({
            catalog,
            schema,
            identity: 'signed-in Databricks user',
            tables,
          });
        } catch (error) {
          response.status(502).json({
            error: 'Unity Catalog targets are unavailable.',
            detail: error instanceof Error ? error.message : 'Unknown Databricks error',
          });
        }
      });

      app.get('/api/databricks/catalogs', async (request, response) => {
        try {
          const catalogs = await appkit.asUser(request).run(async () => {
            const client = getExecutionContext().client.toLegacyWorkspaceClient();
            const values: Array<{ name: string; comment?: string }> = [];
            for await (const catalog of client.catalogs.list({ max_results: 0, include_browse: false })) {
              if (catalog.name) values.push({ name: catalog.name, comment: catalog.comment });
            }
            return values.sort((left, right) => left.name.localeCompare(right.name));
          });
          response.json({ defaultCatalog: defaultTargetCatalog, catalogs });
        } catch (error) {
          response.status(502).json({
            error: 'Unity Catalog catalogs are unavailable.',
            detail: error instanceof Error ? error.message : 'Unknown Databricks error',
          });
        }
      });

      app.get('/api/databricks/schemas', async (request, response) => {
        try {
          const catalog = namespaceSchema.parse(request.query.catalog);
          const schemas = await appkit.asUser(request).run(async () => {
            const client = getExecutionContext().client.toLegacyWorkspaceClient();
            const values: Array<{ name: string; fullName: string; comment?: string }> = [];
            for await (const schema of client.schemas.list({ catalog_name: catalog, max_results: 0 })) {
              if (schema.name && schema.full_name) {
                values.push({ name: schema.name, fullName: schema.full_name, comment: schema.comment });
              }
            }
            return values.sort((left, right) => left.name.localeCompare(right.name));
          });
          response.json({
            catalog,
            defaultSchema: catalog === defaultTargetCatalog ? defaultTargetSchema : '',
            schemas,
          });
        } catch (error) {
          response.status(502).json({
            error: 'Unity Catalog schemas are unavailable.',
            detail: error instanceof Error ? error.message : 'Unknown Databricks error',
          });
        }
      });

      app.get('/api/databricks/volumes', async (request, response) => {
        try {
          const catalog = namespaceSchema.parse(request.query.catalog);
          const schema = namespaceSchema.parse(request.query.schema);
          const volumes = await appkit.asUser(request).run(async () => {
            const client = getExecutionContext().client.toLegacyWorkspaceClient();
            const values: Array<{ name: string; fullName: string; comment?: string }> = [];
            for await (const volume of client.volumes.list({
              catalog_name: catalog,
              schema_name: schema,
              max_results: 0,
            })) {
              if (volume.name && volume.full_name) {
                values.push({ name: volume.name, fullName: volume.full_name, comment: volume.comment });
              }
            }
            return values.sort((left, right) => left.name.localeCompare(right.name));
          });
          response.json({ catalog, schema, volumes });
        } catch (error) {
          response.status(502).json({
            error: 'Unity Catalog volumes are unavailable.',
            detail: error instanceof Error ? error.message : 'Unknown Databricks error',
          });
        }
      });

      app.post('/api/uploads', async (request, response) => {
        const encodedName = request.header('x-file-name');
        const fileName = encodedName ? decodeURIComponent(encodedName) : '';
        const extension = path.extname(fileName).toLowerCase();
        const storageFileName = `${path
          .basename(fileName, extension)
          .replace(/[^A-Za-z0-9 _.-]/g, '')
          .replace(/\s+/g, ' ')
          .trim()}${extension}`;
        const volumeName = request.header('x-volume-name') ?? '';
        const selectedVolume = /^([A-Za-z_][\w-]*)\.([A-Za-z_][\w-]*)\.([A-Za-z_][\w-]*)$/.test(volumeName)
          ? `/Volumes/${volumeName.split('.').join('/')}`
          : '';
        if (
          !fileName ||
          !path.basename(storageFileName, extension) ||
          !uploadExtensions.has(extension) ||
          path.basename(fileName) !== fileName
        ) {
          response.status(400).json({ error: 'Choose a supported Tableau file or table list.' });
          return;
        }
        const chunks: Buffer[] = [];
        let size = 0;
        for await (const chunk of request as AsyncIterable<Uint8Array>) {
          const buffer = Buffer.from(chunk);
          size += buffer.length;
          if (size > 100 * 1024 * 1024) {
            response.status(413).json({ error: 'Files must be 100 MB or smaller for local testing.' });
            return;
          }
          chunks.push(buffer);
        }
        const contents = Buffer.concat(chunks);
        const migrationName = requestMigrationName(request.header('x-migration-name'));
        if (!migrationName) {
          response.status(400).json({ error: 'Enter a migration name using letters or numbers.' });
          return;
        }
        // The workflow reads the datasources inside workbooks, so workbooks go with datasources.
        const inputDirectory = ['.tds', '.tdsx', '.twb', '.twbx'].includes(extension) ? 'datasources' : 'mappings';
        if (!selectedVolume) {
          response.status(400).json({ error: 'Choose a writable Unity Catalog Volume before uploading.' });
          return;
        }
        const volume = volumeHandle(request);
        const volumePath = `${migrationRoot(selectedVolume, migrationName)}/${inputDirectory}/${storageFileName}`;
        await volume.upload(volumePath, contents, { overwrite: true });
        response.status(201).json({
          name: storageFileName,
          originalName: fileName,
          sizeBytes: contents.length,
          checksum: createHash('sha256').update(contents).digest('hex'),
          status: 'uploaded',
          storage: 'unity_catalog_volume',
          volumePath,
        });
      });

      app.post('/api/uploads/process', async (request, response) => {
        const parsedRequest = z
          .object({
            volume: z.string().optional().default(''),
            migrationName: z.string().optional().default(''),
            inputMethod: z.enum(['upload', 'volume']).optional().default('upload'),
            datasourcePath: z.string().optional().default(''),
            mappingPath: z.string().optional().default(''),
          })
          .safeParse(request.body);
        if (!parsedRequest.success) {
          response.status(400).json({ error: parsedRequest.error.issues[0]?.message ?? 'Invalid migration inputs.' });
          return;
        }
        const selectedVolume = parsedRequest.data.volume
          ? volumePathFromName(parsedRequest.data.volume)
          : activeVolumeRoot || volumeRootFromPath(parsedRequest.data.datasourcePath);
        const migrationName = requestMigrationName(parsedRequest.data.migrationName);
        if (!migrationName) {
          response.status(400).json({ error: 'Enter a migration name using letters or numbers.' });
          return;
        }
        if (parsedRequest.data.inputMethod === 'upload') {
          const files = await listMigrationInputs(request, selectedVolume, migrationName);
          if (!files.some((file) => file.kind === 'Tableau datasource')) {
            response.status(400).json({ error: 'Upload at least one .tds, .tdsx, .twb, or .twbx file.' });
            return;
          }
          if (!files.some((file) => file.kind === 'Mapping evidence' && MAPPING_FILE.test(file.name))) {
            response.status(400).json({ error: 'Upload a table list as a .txt, .csv, .yaml, .yml, or .json file.' });
            return;
          }
        }
        // The migration name names the run folder, so people find their run by it.
        let jobParameters:
          | { input_volume_path: string; migration_name: string }
          | { datasources_path: string; mappings_path: string; migration_name: string } = {
          input_volume_path: migrationRoot(selectedVolume, migrationName),
          migration_name: migrationName,
        };
        if (parsedRequest.data.inputMethod === 'volume') {
          // Existing files stay where they are: the workflow reads the datasource folder and the mapping directly.
          const paths = z
            .object({ datasourcePath: absoluteVolumePathSchema, mappingPath: absoluteVolumePathSchema })
            .safeParse(parsedRequest.data);
          if (!paths.success) {
            response.status(400).json({ error: paths.error.issues[0]?.message ?? 'Enter valid Volume input paths.' });
            return;
          }
          jobParameters = {
            datasources_path: normalizeVolumePath(paths.data.datasourcePath),
            mappings_path: normalizeVolumePath(paths.data.mappingPath),
            migration_name: migrationName,
          };
        }
        const jobResult = await appkit.jobs('semantic_proposal').runNow({ job_parameters: jobParameters });
        if (!jobResult.ok || !jobResult.data.run_id) {
          response.status(502).json({ error: 'Semantic grouping Job submission failed.' });
          return;
        }
        response.status(202).json({
          status: 'running',
          message: `Semantic grouping job run ${jobResult.data.run_id} submitted.`,
          runId: jobResult.data.run_id,
          runUrl: workspaceRunUrl(process.env.DATABRICKS_JOB_SEMANTIC_PROPOSAL, jobResult.data.run_id),
        });
      });
    });
  },
});
