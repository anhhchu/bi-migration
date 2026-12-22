import { useEffect, useMemo, useRef, useState } from 'react';
import { DocsDialog, type AppDocument } from './DocsDialog';
import { ItemDecision, RecheckBar, type ColumnChoice, type DecisionContext } from './ActionDecisions';
import { ItemBatch } from './ActionBatch';
import { batchItems } from '@/lib/batches';
import {
  MappingEditor,
  RebuildGroupButton,
  type MappingChange,
  type MappingContext,
  type MappingEdit,
  type MappingRequest,
  type TableMapping,
} from './MappingEditor';
import {
  changesForItem,
  mappingChangeFor,
  skippedMappingText,
  type ColumnRead,
  type MappingFix,
  type SkippedMappingRow,
} from './lib/mapping';
import { type BucketRef, type MeasureBucket } from './MeasureDetails';
import { TableChoicesPanel, type StartedBuild, type TableChoiceInput, type TableChoicesView } from './TableChoices';
import { isOutdatedReport, missingReportParts } from './lib/report-version';
import { SqlBlock } from './SqlBlock';
import { BusinessQuestionsPanel } from './BusinessQuestions';
import {
  MeasuresTab,
  NumbersBar,
  StageCards,
  Step3Tabs,
  TablesTab,
  type Step3Tab,
  type TableFact,
} from './Step3Review';
import { nameKey, type ParityOutcome } from '@/lib/measures';
import {
  questionsWaitingOn,
  withQuestionDropped,
  type BusinessQuestion,
  type BusinessQuestions,
} from '@/lib/business-questions';
import type { GenieAgent } from '@/lib/genie-agent';
import {
  latestByItem,
  listedOnReview,
  withSavedDecisions,
  type Decision,
  type DecisionInput,
  type DecisionOption,
  type DecisionsDocument,
} from '@/lib/decisions';
import { HomePage } from './HomePage';
import { APP_VERSION } from './lib/release';
import { ThemeToggle } from './ThemeToggle';
import { statusLabel, statusTone } from '@/lib/status';
import { catalogExplorerUrl, catalogExplorerVolumeUrl, volumeNameFromPath } from '@/lib/catalog-links';
import { isProcessingRuns, type ProcessingRun, processingRunKey, withProcessingRun } from '@/lib/processing-runs';
import { runLabel } from '@/lib/run-label';
import { isOneOf, isString, readPersistedValue, usePersistentState, writePersistedValue } from '@/lib/persistent-state';
import {
  Alert,
  AlertDescription,
  AlertTitle,
  Badge,
  Button,
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyTitle,
  Skeleton,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from '@databricks/appkit-ui/react';
import {
  AlertCircle,
  CheckCircle2,
  CircleHelp,
  ExternalLink,
  FileText,
  FileUp,
  FolderSearch,
  Play,
  UserRound,
  Wrench,
} from 'lucide-react';

type UploadResponse = {
  migrationName: string;
  migrationRoot?: string | null;
  storage: string;
  uploadDestination: { fullName: string; path: string } | null;
  files: Array<{ name: string; sizeBytes: number; status: string; kind: string; volumePath?: string }>;
};

type SemanticRunGroup = {
  group_id: string;
  display_name: string;
  group_path: string;
  report_path?: string;
  candidate_metric_view_fqn?: string;
  status: string;
  readiness?: string | null;
  gateStatus?: string | null;
  gateHeadline?: string | null;
  migrationStatus?: string | null;
  // From the group's report: open items to decide, and how many business questions are answerable.
  toDecide?: number | null;
  questions?: { answerable: number; total: number } | null;
};

const MIGRATION_RUNNING_STATUSES = new Set(['MIGRATION_RUNNING', 'MIGRATION_SUBMITTED']);

/** Status shown for one group: its gate result once evaluated, otherwise where it is in the workflow. */
function groupDisplayStatus(group: SemanticRunGroup, runStatus: string | undefined): string {
  // Every datasource was left out in step 2, or the group waits for a later Approve and build: not built yet.
  if (group.status === 'LEFT_OUT' || group.status === 'NOT_BUILT') return group.status;
  if (group.gateStatus || group.readiness) return group.gateStatus ?? group.readiness ?? group.status;
  if (runStatus && MIGRATION_RUNNING_STATUSES.has(runStatus)) return 'MIGRATION_IN_PROGRESS';
  if (runStatus && !PENDING_APPROVAL_STATUSES.has(runStatus)) return 'NO_RESULT';
  return group.status;
}

type SemanticRun = {
  runId: string;
  approval?: {
    approvedBy?: string | null;
    approvedAt?: string | null;
    migrationRunId?: string | null;
    migrationRunUrl?: string | null;
    // Every migration run of this proposal, oldest first: the first approval, then each later build.
    runs?: Array<{
      approvedBy: string | null;
      approvedAt: string | null;
      groups: string[];
      migrationRunId: string | null;
      migrationRunUrl: string | null;
    }>;
  } | null;
  manifestStatus?: string | null;
  supersededBy?: string | null;
  runFolder: string;
  // The migration the run is for (the Upload page's name, or its input folder's name).
  migrationName?: string | null;
  runPath: string;
  createdAt?: string | null;
  inputVolumePath?: string | null;
  status: string;
  headline: string;
  totals: Record<string, number>;
  groups: SemanticRunGroup[];
  mappingSkipped?: SkippedMappingRow[];
  reportPath: string;
};

type SemanticRunsResponse = {
  root: string;
  // The output Volume this App was installed with.
  defaultRoot?: string;
  runs: SemanticRun[];
  error?: string;
  detail?: string;
};

type GateStage = {
  key: string;
  label: string;
  status: 'PASS' | 'WARN' | 'FAIL' | 'NOT_RUN';
  summary: string;
  next_step?: string | null;
  // What the stage asks, for the (i) beside its name (newer reports).
  help?: string;
  measures?: Array<{ name: string; additivity: string; basis: string; expression: string }>;
  tables?: Array<{ table: string; grain?: string | null }>;
  // The measures behind the stage's numbers, by bucket of the review's measure_breakdown.
  details?: BucketRef[];
};

type ActionItem = {
  title: string;
  detail: string;
  what_to_do: string;
  // What the person answers (newer reports); each option says what it does.
  question?: string;
  blocking: boolean;
  expression?: string | null;
  names?: string[];
  // Stable across runs, so a person's decision finds the item again.
  id?: string;
  kind?: string;
  // Where the field stands, said before the question in a table of items (report version 8).
  situation?: string;
  // What a person can decide; an option with an operation edits the Metric View. Older reports hold labels only.
  options?: DecisionOption[];
  // The person's decision when it is not settled yet (an edit waiting for Repair and recheck).
  decision?: Decision | null;
  // For a Metric View edit: the current expression and the one to replace it with.
  suggested_edit?: { current: string; suggested: string } | null;
  // For an item about the column a BI column reads: where to change it in the table mapping.
  mapping_fix?: MappingFix | null;
  // Settled by a person's decision: shown under its group with the decision, to change or undo.
  settled?: boolean;
  // SQL behind the item (the Metric View expression, the reference from the BI formula), laid out by the report.
  sql?: Array<{ label: string; sql: string }>;
};

/** One run of the repair Job on a group: Repair and recheck, or the automatic repair after a build. */
type RepairRun = {
  attempt_dir: string;
  job_run_id: string;
  job_url?: string | null;
  // When it finished; a run the App started that has no result yet has only started_at.
  finished_at?: string;
  started_at?: string;
  mode: 'decisions' | 'automatic';
  requested_by?: string | null;
  rolled_back?: boolean;
  status?: string;
  summary?: string;
};

/** The repair runs on a group, newest first, one line each with a link to its Job run. */
function RepairHistory({ runs }: { runs: RepairRun[] }) {
  if (!runs.length) return null;
  return (
    <details className="repair-history">
      <summary>Repair and recheck history · {runs.length}</summary>
      <ol>
        {runs.map((run) => (
          <li key={run.attempt_dir} className={run.rolled_back ? 'repair-history__undone' : undefined}>
            <span className="repair-history__when">
              {(run.finished_at ?? run.started_at ?? '').slice(0, 16).replace('T', ' ')} UTC ·{' '}
              {run.mode === 'decisions'
                ? `Repair and recheck${run.requested_by ? ` by ${run.requested_by}` : ''}`
                : 'Automatic repair after a build'}
            </span>
            <span>
              {run.summary ??
                (run.status === 'STARTED'
                  ? 'No result recorded yet: the run is still going, or it stopped before finishing.'
                  : '')}
            </span>
            {run.job_url ? (
              <a href={run.job_url} target="_blank" rel="noreferrer">
                View Job run <ExternalLink aria-hidden="true" />
              </a>
            ) : null}
          </li>
        ))}
      </ol>
    </details>
  );
}

type ActionGroups = {
  groups: Array<{
    category: string;
    label: string;
    owner: string;
    why_human: string;
    blocking: boolean;
    items: ActionItem[];
  }>;
  // Every group's label, owner, and why, in order (newer reports): a group whose items are all decided is shown too.
  categories?: Array<{ category: string; label: string; owner: string; why_human: string }>;
  automatic: Array<{ title: string; detail: string; names?: string[] }>;
  dashboard_only?: Array<{ title: string; detail: string; names?: string[] }>;
  // Genie Code's note on the last Repair and recheck that asked it (newer reports).
  genie_note?: string | null;
  // Items settled by people's decisions (newer reports keep the whole item).
  decided?: Array<
    Partial<ActionItem> & {
      id: string;
      // None for a decision whose item the latest run no longer reports (an applied edit, work done outside).
      category?: string | null;
      title: string;
      names?: string[];
      detail: string;
      decision: Decision;
    }
  >;
  blocking_count: number;
  review_count: number;
};

/** Mapping changes saved for an action item, waiting for a rebuild, with the button that starts it. */
function MappingChangeNote({
  lines,
  rebuild,
}: {
  lines: string[];
  rebuild?: () => Promise<{ runUrl?: string | null }>;
}) {
  return (
    <div className="action-mapping-fix">
      <small>Saved in Table mapping: {lines.join('; ')}. Rebuild this group to apply it.</small>
      {rebuild ? <RebuildGroupButton rebuild={rebuild} /> : null}
    </div>
  );
}

function ActionGroupsView({
  actionGroups,
  decisionContext,
  onOpenMapping,
  mappingChange,
  mappingChanges = [],
  reportGeneratedAt,
  onRebuild,
  repairHistory = [],
  showRecheck = true,
  questionsNeeding,
  columnChoices,
}: {
  actionGroups: ActionGroups;
  // The columns of the tables chosen in step 2, for an answer that names the column holding a field.
  columnChoices?: ColumnChoice[];
  // False when Repair and recheck sits in the page's action bar instead.
  showRecheck?: boolean;
  // How many waiting business questions need each left-out field, by name key.
  questionsNeeding?: Map<string, number>;
  // Every run of the repair Job on this group, newest first: shown under Repair and recheck.
  repairHistory?: RepairRun[];
  decisionContext?: DecisionContext;
  // Opens Table mapping for an item, on the table or column it is about (null: the list of tables).
  onOpenMapping?: (fix: MappingFix | null, item: { id?: string; title: string; question?: string }) => void;
  // Mapping changes saved for items since the report was built, and the rebuild that applies them.
  mappingChanges?: MappingChange[];
  reportGeneratedAt?: string;
  onRebuild?: () => Promise<{ runUrl?: string | null }>;
  // The column a person chose for it in the mapping, when a rebuild has not applied it yet.
  mappingChange?: (fix: MappingFix) => string | null;
}) {
  // Decisions saved since the report was built count at once; the report refresh Job catches the files up. Decided
  // items stay under their group, with their decision.
  const view = withSavedDecisions<ActionItem, ActionGroups>(actionGroups, decisionContext?.decisions);
  const latest = latestByItem(decisionContext?.decisions);
  const review = view.groups.filter((group) => group.category !== 'sign_off');
  const nameCount = (items: Array<{ names?: string[] }>) =>
    items.reduce((total, item) => total + (item.names?.length ?? 1), 0);
  const reviewItems = review.flatMap((group) => group.items);
  const settledCount = nameCount(reviewItems.filter((item) => item.settled));
  // Human review counts its own items; Certify for production is counted under Sign-off.
  const openReview = reviewItems.filter((item) => !item.settled);
  const blockingCount = openReview.filter((item) => item.blocking).length;
  const reviewCount = openReview.length - blockingCount;

  // A business question waits for this field: the reports need it.
  const neededTag = (item: { names?: string[]; title: string; settled?: boolean }) => {
    const waiting = (item.names ?? [item.title]).reduce(
      (total, name) => total + (questionsNeeding?.get(nameKey(name)) ?? 0),
      0
    );
    return waiting && !item.settled ? (
      <span className="action-item__needed">
        {waiting} business question{waiting === 1 ? '' : 's'} need{waiting === 1 ? 's' : ''} it
      </span>
    ) : null;
  };
  // Table mapping changes saved for this item since the report was built; else a change to the column it is about.
  const mappingNote = (item: ActionItem) => {
    if (item.settled) return null;
    const saved = changesForItem(mappingChanges, item.id, reportGeneratedAt);
    const column = item.mapping_fix ? mappingChange?.(item.mapping_fix) : null;
    const lines = saved.length
      ? saved
      : column && item.mapping_fix
        ? [`${item.mapping_fix.column} reads ${column}`]
        : [];
    return lines.length ? <MappingChangeNote lines={lines} rebuild={onRebuild} /> : null;
  };
  const itemView = (item: ActionItem) => (
    <li key={item.id ?? item.title} className={item.settled ? 'action-item--settled' : undefined}>
      <div className="action-group__title">
        <span>{item.title}</span>
        {item.blocking && !item.settled ? <StatusBadge status="BLOCKING" /> : null}
      </div>
      {(item.names?.length ?? 0) > 1 ? (
        <div className="action-names">
          {item.names?.map((name) => (
            <span key={name}>{name}</span>
          ))}
        </div>
      ) : null}
      {neededTag(item)}
      <p>{item.detail}</p>
      {item.settled ? null : item.suggested_edit ? (
        <div className="action-edit">
          <SqlBlock label="Current expression" sql={item.suggested_edit.current || '—'} />
          <SqlBlock label="Suggested expression" sql={item.suggested_edit.suggested} />
        </div>
      ) : item.expression ? (
        <SqlBlock sql={item.expression} />
      ) : null}
      {item.settled
        ? null
        : item.sql?.map((block) => <SqlBlock key={block.label} label={block.label} sql={block.sql} />)}
      {item.settled ? null : item.question ? (
        <small className="action-question">{item.question}</small>
      ) : (
        <small>What to do: {item.what_to_do}</small>
      )}
      {mappingNote(item)}
      {/* Items from a report written before decisions existed have no id and plain-text options. */}
      {decisionContext && item.id ? (
        <ItemDecision
          item={item}
          latest={latest.get(item.id) ?? item.decision ?? undefined}
          context={decisionContext}
          onMap={onOpenMapping ? () => onOpenMapping(item.mapping_fix ?? null, item) : undefined}
          columns={columnChoices}
        />
      ) : item.options?.length ? (
        <ol className="action-options">
          {(item.options as Array<DecisionOption | string>).map((option) => {
            const label = typeof option === 'string' ? option : option.label;
            return <li key={label}>{label}</li>;
          })}
        </ol>
      ) : null}
    </li>
  );
  const groupView = (group: (typeof view.groups)[number]) => {
    const open = group.items.filter((item) => !item.settled);
    const decided = group.items.filter((item) => item.settled);
    return (
      <section key={group.category} className={group.blocking ? 'action-group action-group--blocking' : 'action-group'}>
        <header>
          <h4>
            {group.label}
            <span className="action-group__count">{nameCount(open)}</span>
            {decided.length ? <span className="action-group__decided">{nameCount(decided)} decided</span> : null}
          </h4>
          <span className="action-group__owner">{group.owner}</span>
        </header>
        <p className="action-group__why">
          <strong>Who:</strong> {group.owner}. <strong>Why a person is needed:</strong> {group.why_human}
        </p>
        <ul>
          {/* Items that ask the same question share one table, with one answer for all; the rest stand alone. */}
          {batchItems([...open, ...decided]).map((entry) =>
            !Array.isArray(entry) ? (
              itemView(entry)
            ) : decisionContext ? (
              <ItemBatch
                key={`batch-${entry[0].id}`}
                items={entry}
                latest={(item) => latest.get(item.id ?? '') ?? (item as ActionItem).decision ?? undefined}
                context={decisionContext}
                onMap={
                  onOpenMapping ? (item) => onOpenMapping((item as ActionItem).mapping_fix ?? null, item) : undefined
                }
                columns={columnChoices}
                extra={(item) => (
                  <>
                    {neededTag(item)}
                    {mappingNote(item as ActionItem)}
                  </>
                )}
              />
            ) : (
              entry.map(itemView)
            )
          )}
        </ul>
      </section>
    );
  };

  return (
    <div className="action-groups">
      <section className="human-review">
        <header className="human-review__header">
          <h4>Human review</h4>
          <span>
            {blockingCount} blocking · {reviewCount} to review
            {settledCount ? ` · ${settledCount} decided` : ''}
          </span>
        </header>
        {review.length ? review.map(groupView) : <p className="action-groups__summary">Nothing needs a person.</p>}
        {view.decided.length ? (
          <section className="action-group action-group--changes">
            <header>
              <h4>
                Changes made by decisions
                <span className="action-group__count">{nameCount(view.decided)}</span>
              </h4>
            </header>
            <p className="action-group__why">
              Changes your decisions made to the Metric View. Undo one to put it back on the next Repair and recheck.
            </p>
            <ul>
              {view.decided.map((entry) => (
                <li key={entry.id}>
                  <div className="action-group__title">
                    <span>{(entry.names ?? [entry.title]).join(', ')}</span>
                  </div>
                  {entry.category === null ? <p>{entry.detail}</p> : null}
                  {decisionContext ? (
                    <ItemDecision
                      item={{ id: entry.id, kind: entry.decision.kind, title: entry.title, names: entry.names }}
                      latest={latest.get(entry.id) ?? entry.decision}
                      context={decisionContext}
                    />
                  ) : (
                    <small>
                      {entry.decision.label} ({entry.decision.decided_by}, {entry.decision.decided_at.slice(0, 10)})
                    </small>
                  )}
                </li>
              ))}
            </ul>
          </section>
        ) : null}
        {decisionContext && showRecheck ? (
          <RecheckBar
            context={decisionContext}
            listed={listedOnReview(actionGroups)}
            genieNote={actionGroups.genie_note}
          />
        ) : null}
        <RepairHistory runs={repairHistory} />
      </section>
      {actionGroups.dashboard_only?.length ? (
        <details className="action-automatic">
          <summary>
            Dashboard only · {nameCount(actionGroups.dashboard_only)} (a Metric View can&apos;t hold these; rebuild them
            in the dashboard)
          </summary>
          <ul>
            {actionGroups.dashboard_only.map((item) => (
              <li key={item.detail}>
                <strong>{item.title}</strong>: {item.detail}
                {(item.names?.length ?? 0) > 1 ? (
                  <div className="action-names">
                    {item.names?.map((name) => (
                      <span key={name}>{name}</span>
                    ))}
                  </div>
                ) : null}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
      {actionGroups.automatic.length ? (
        <details className="action-automatic">
          <summary>Handled automatically · {actionGroups.automatic.length} (no action needed)</summary>
          <ul>
            {actionGroups.automatic.map((item) => (
              <li key={item.detail}>
                <strong>{item.title}</strong>: {item.detail}
                {(item.names?.length ?? 0) > 1 ? (
                  <div className="action-names">
                    {item.names?.map((name) => (
                      <span key={name}>{name}</span>
                    ))}
                  </div>
                ) : null}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
    </div>
  );
}

type ReleaseGate = { status: string; headline: string; next_step?: string | null; stages: GateStage[] };

/** A report an older workflow version wrote: says what is missing and rebuilds it once, on request. */
function OutdatedReportNotice({
  missing,
  rebuild,
}: {
  missing: string[];
  rebuild: () => Promise<{ runUrl?: string | null }>;
}) {
  const [state, setState] = useState<{ running?: boolean; runUrl?: string | null; error?: string } | null>(null);
  const start = async () => {
    setState({ running: true });
    try {
      setState(await rebuild());
    } catch (error) {
      setState({ error: error instanceof Error ? error.message : 'The report rebuild did not start.' });
    }
  };
  return (
    <div className="outdated-report" role="status">
      <p>
        <strong>This report is from an older version of the workflow.</strong>{' '}
        {missing.length ? `Rebuild it to add ${missing.join('; ')}. ` : ''}Rebuilding only rewrites the report (no Genie
        Code); reload the page when it finishes.
      </p>
      <div className="outdated-report__actions">
        <Button
          type="button"
          size="sm"
          onClick={() => void start()}
          disabled={state?.running || Boolean(state?.runUrl)}
        >
          {state?.running ? 'Starting…' : state?.runUrl ? 'Rebuild started' : 'Rebuild report'}
        </Button>
        {state?.runUrl ? (
          <a href={state.runUrl} target="_blank" rel="noreferrer">
            View Job run <ExternalLink aria-hidden="true" />
          </a>
        ) : null}
        {state?.error ? <span className="action-decision__error">{state.error}</span> : null}
      </div>
    </div>
  );
}

type SemanticGroupReview = {
  group: SemanticRunGroup;
  // People's decisions on the action items (groups/<group>/decisions.json).
  decisions?: DecisionsDocument;
  // The group's development Genie Agent, once created.
  genieAgent?: GenieAgent | null;
  // The group's table mapping, its recorded changes, and the BI tables of its datasources.
  mapping?: { table_mappings?: TableMapping[] } | null;
  mappingChanges?: MappingChange[];
  sourceTables?: Array<{ datasource: string; table: string; columns?: Array<{ name: string; datatype: string }> }>;
  sourceSummary?: {
    grouping_rationale?: string;
    datasource_count?: number;
    target_tables?: string[];
    datasources?: Array<{ datasource_name?: string; source_path?: string; extract_origin?: { label?: string } | null }>;
    supporting_datasources?: Array<{
      datasource_name?: string;
      source_path?: string;
      extract_origin?: { label?: string } | null;
    }>;
  } | null;
  migrationReview?: {
    // The report shape the workflow wrote (lib/report-version.ts); older reports lack newer parts.
    report_version?: number;
    // When the report was built: mapping changes saved since wait for a rebuild.
    generated_at?: string;
    status?: string;
    // Every source measure by what happened to it, so each count opens into its measures.
    measure_breakdown?: MeasureBucket[];
    // Which Databricks column each BI column reads, as Genie Code built the Metric View.
    column_reads?: ColumnRead[];
    readiness?: string;
    headline?: string;
    gate?: ReleaseGate;
    action_groups?: ActionGroups;
    // Every run of the repair Job on this group, newest first (newer reports).
    repair_history?: RepairRun[];
    // The questions the BI reports answer, with whether each runs on the Metric View (report version 6).
    business_questions?: BusinessQuestions | null;
    // The BI tool the group came from (tableau, powerbi).
    source_system?: string;
    // The latest number check: what it compared for each measure.
    parity?: { summary?: Record<string, unknown> | null; outcomes?: ParityOutcome[] } | null;
    // Each table the Metric View reads: rows, key, versions, the BI fields each column gives (report version 7).
    tables?: TableFact[];
    candidate?: { metric_view_fqn?: string };
    coverage?: {
      semantic_coverage_percent?: number | null;
      dimensions_created?: number;
      measures_created?: number;
      business_items_not_translated?: number;
    };
    recommended_actions?: Array<{
      priority?: string;
      title?: string;
      description?: string;
      items?: string[];
      details?: Array<{ name: string; expression: string }>;
      how_to_fix?: string;
    }>;
  } | null;
  repairReview?: {
    status?: string;
    readiness?: string;
    headline?: string;
    attempt?: number;
    rolled_back?: boolean;
    decision_reasons?: string[];
    coverage_gates?: Array<{
      key?: string;
      metric?: string;
      label?: string;
      definition?: string;
      status?: 'PASS' | 'FAIL' | 'NOT_RUN';
      before?: number;
      after?: number;
      before_formula?: string;
      after_formula?: string;
      threshold?: number;
      passed?: boolean;
      gap_count?: number;
      // The measures behind the gate's numbers, by bucket of measure_breakdown.
      details?: BucketRef[];
    }>;
    measure_breakdown?: MeasureBucket[];
    blocking_findings?: Array<{
      source_name?: string;
      status?: string;
      recommended_action?: string;
      failure_details?: Array<{ code?: string; meaning?: string; action?: string }>;
      target?: { expr?: string } | null;
      query_detail?: { status?: string; reason?: string };
    }>;
  } | null;
  reports?: {
    migrationReviewHtml?: string | null;
    repairReviewHtml?: string | null;
  };
  artifacts: Record<string, string>;
  error?: string;
};

function parseCsv(content: string) {
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = '';
  let quoted = false;
  for (let index = 0; index < content.length; index += 1) {
    const character = content[index];
    if (character === '"' && quoted && content[index + 1] === '"') {
      cell += '"';
      index += 1;
    } else if (character === '"') {
      quoted = !quoted;
    } else if (character === ',' && !quoted) {
      row.push(cell);
      cell = '';
    } else if ((character === '\n' || character === '\r') && !quoted) {
      if (character === '\r' && content[index + 1] === '\n') index += 1;
      row.push(cell);
      if (row.some((value) => value.length > 0)) rows.push(row);
      row = [];
      cell = '';
    } else {
      cell += character;
    }
  }
  row.push(cell);
  if (row.some((value) => value.length > 0)) rows.push(row);
  return rows;
}

const PENDING_APPROVAL_STATUSES = new Set(['GROUPING_REVIEW_REQUIRED', 'AWAITING_APPROVAL']);

let workspaceUrlRequest: Promise<string | null> | null = null;

/** Workspace address for deep links, fetched once per page load. */
function useWorkspaceUrl() {
  const [workspaceUrl, setWorkspaceUrl] = useState<string | null>(null);
  useEffect(() => {
    workspaceUrlRequest ??= fetch('/api/session')
      .then((response) => response.json() as Promise<{ workspaceUrl?: string | null }>)
      .then((payload) => payload.workspaceUrl ?? null)
      .catch(() => null);
    void workspaceUrlRequest.then(setWorkspaceUrl);
  }, []);
  return workspaceUrl;
}

/** A Metric View name with a Catalog Explorer link once the view exists. */
function MetricViewName({ fullName, exists = true }: { fullName?: string | null; exists?: boolean }) {
  const workspaceUrl = useWorkspaceUrl();
  const href = exists ? catalogExplorerUrl(workspaceUrl, fullName) : null;
  return (
    <div className="metric-view-name">
      <code>{fullName ?? 'Not created'}</code>
      {href ? (
        <a className="job-run-link" href={href} target="_blank" rel="noreferrer">
          Open in Catalog Explorer <ExternalLink aria-hidden="true" />
        </a>
      ) : null}
    </div>
  );
}

export default function App() {
  const [view, setView] = useState<'home' | 'upload' | 'semantic' | 'runs'>(() => {
    const requestedView = new URLSearchParams(window.location.search).get('view');
    return requestedView === 'upload' || requestedView === 'semantic' || requestedView === 'runs'
      ? requestedView
      : 'home';
  });
  const [semanticRunStatus, setSemanticRunStatus] = useState<string | null>(null);
  // Which run the run browser should select when a step is opened (nonce re-applies the same request).
  const [runFocus, setRunFocus] = useState<RunFocus>({ nonce: 0 });
  // The step a user opened decides what is shown; run status only marks steps as done.
  const [semanticStepView, setSemanticStepView] = useState<2 | 3>(2);
  const semanticStep = view === 'upload' ? 1 : semanticStepView;
  const selectedRunApproved = Boolean(semanticRunStatus && !PENDING_APPROVAL_STATUSES.has(semanticRunStatus));
  // Approving moves the user forward once; they can still go back to step 2.
  const [seenRunStatus, setSeenRunStatus] = useState<string | null>(null);
  if (semanticRunStatus !== seenRunStatus) {
    setSeenRunStatus(semanticRunStatus);
    if (semanticRunStatus === 'MIGRATION_SUBMITTED') setSemanticStepView(3);
  }
  const pageIntro =
    view === 'runs'
      ? {
          title: 'Previous semantic migrations',
          description: 'Reopen any run, select a semantic group, and review migration and repair evidence.',
        }
      : semanticStep === 1
        ? {
            title: 'Propose semantic groups',
            description:
              'Provide Tableau datasources and a table list. The workflow groups them into semantic domains and finds their Databricks tables for your review; nothing is created yet.',
          }
        : semanticStep === 2
          ? {
              title: 'Approve and migrate',
              description:
                'Check each proposed group, then approve. Approval starts one candidate Metric View build per group.',
            }
          : {
              title: 'Review Metric Views',
              description: 'Inspect each candidate Metric View, its evaluation gates, and automatic repair results.',
            };
  const [sessionUser, setSessionUser] = useState<{ displayName: string; userName: string } | null>(null);
  const [openDocument, setOpenDocument] = useState<AppDocument | null>(null);

  useEffect(() => {
    void fetch('/api/session')
      .then((response) => response.json() as Promise<{ displayName: string; userName: string }>)
      .then(setSessionUser)
      .catch(() => setSessionUser({ displayName: 'Signed-in Databricks user', userName: '' }));
  }, []);

  return (
    <TooltipProvider>
      <div className="app-shell">
        <header className="app-header">
          <div className="app-header__inner">
            <div>
              <p className="app-kicker">BI migration control plane</p>
              <h1 className="app-title">Migration review</h1>
            </div>
            <div className="header-actions">
              <button type="button" className="header-doc-link" onClick={() => setOpenDocument('installation-guide')}>
                Installation guide
              </button>
              <button type="button" className="header-doc-link" onClick={() => setOpenDocument('mapping-guide')}>
                Mapping guide
              </button>
              <button type="button" className="header-doc-link" onClick={() => setOpenDocument('release-notes')}>
                Release notes · v{APP_VERSION}
              </button>
              <div className="header-user" title={sessionUser?.userName || sessionUser?.displayName}>
                <UserRound className="size-4" aria-hidden="true" />
                <span>{sessionUser?.displayName || 'Loading user…'}</span>
              </div>
              <ThemeToggle />
            </div>
          </div>
        </header>

        <nav className="app-primary-nav" aria-label="Application sections">
          <div className="app-primary-nav__inner">
            <button
              type="button"
              className={view === 'home' ? 'app-primary-tab app-primary-tab--active' : 'app-primary-tab'}
              onClick={() => setView('home')}
            >
              Home
            </button>
            <button
              type="button"
              className={
                view !== 'runs' && view !== 'home' ? 'app-primary-tab app-primary-tab--active' : 'app-primary-tab'
              }
              onClick={() => setView('upload')}
            >
              Migration
            </button>
            <button
              type="button"
              className={view === 'runs' ? 'app-primary-tab app-primary-tab--active' : 'app-primary-tab'}
              onClick={() => setView('runs')}
            >
              Previous runs
            </button>
          </div>
        </nav>

        <div className={view === 'runs' ? 'app-body app-body--wide' : 'app-body'}>
          {view !== 'runs' && view !== 'home' ? (
            <aside className="workflow-sidebar">
              <p className="workflow-sidebar__label">Migration workflow</p>
              <nav aria-label="Semantic model migration steps">
                {[
                  { step: 1, title: 'Propose semantic groups', job: 'Propose semantic groups Job' },
                  { step: 2, title: 'Approve and migrate', job: 'Migrate approved semantic groups Job' },
                  { step: 3, title: 'Review Metric Views', job: 'Semantic group and repair Jobs' },
                ].map(({ step, title, job }) => (
                  <button
                    key={step}
                    className={[
                      'workflow-step',
                      semanticStep === step ? 'workflow-step--active' : '',
                      step === 2 && selectedRunApproved && semanticStep !== 2 ? 'workflow-step--done' : '',
                    ]
                      .filter(Boolean)
                      .join(' ')}
                    type="button"
                    aria-current={semanticStep === step ? 'step' : undefined}
                    onClick={() => {
                      if (step === 2) setRunFocus({ preferPending: true, nonce: Date.now() });
                      if (step !== 1) setSemanticStepView(step as 2 | 3);
                      setView(step === 1 ? 'upload' : 'semantic');
                    }}
                  >
                    <span>{step === 2 && selectedRunApproved && semanticStep !== 2 ? '✓' : step}</span>
                    <span className="workflow-step__text">
                      {title}
                      <small>{job}</small>
                    </span>
                  </button>
                ))}
              </nav>
            </aside>
          ) : null}

          <main className="review-main">
            {view === 'home' ? (
              <HomePage
                onStart={(option) => {
                  if (option === 'runs') {
                    setView('runs');
                    return;
                  }
                  setView('upload');
                }}
              />
            ) : (
              <section className="page-intro">
                {view !== 'runs' ? <p className="page-intro__step">Step {semanticStep} of 3</p> : null}
                <h2>{pageIntro.title}</h2>
                <p>{pageIntro.description}</p>
              </section>
            )}

            {view === 'upload' ? (
              <UploadPanel
                onOpenMappingGuide={() => setOpenDocument('mapping-guide')}
                onBrowseRuns={(proposalRunId) => {
                  setRunFocus({ runId: proposalRunId, preferPending: true, nonce: Date.now() });
                  setSemanticStepView(2);
                  setView('semantic');
                }}
              />
            ) : null}
            {view === 'runs' || view === 'semantic' ? (
              <SemanticRunBrowser
                sessionUser={sessionUser}
                focus={view === 'semantic' ? runFocus : undefined}
                stage={view === 'semantic' ? semanticStepView : 3}
                onSelectedRunStatusChange={view === 'semantic' ? setSemanticRunStatus : undefined}
              />
            ) : null}
          </main>
        </div>
        <DocsDialog document={openDocument} onClose={() => setOpenDocument(null)} />
      </div>
    </TooltipProvider>
  );
}

// Any text, CSV, YAML, or JSON file is read as a table list; several are read together.
const isTableMappingFile = (name: string) => /\.(txt|csv|ya?ml|json)$/i.test(name);

/** The short table list example shown next to both ways of giving the inputs. */
function TableListExample({ onOpenGuide }: { onOpenGuide: () => void }) {
  return (
    <div className="table-list-example">
      <p>
        <strong>Add a file that lists the Databricks tables to use</strong>, for example{' '}
        <code>databricks-tables.txt</code>:
      </p>
      <pre>{`# 1. Where to search: Databricks schemas or tables
main.sales

# 2. Optional: the tables a Tableau datasource reads
Superstore: main.sales.orders, main.sales.customers

# 3. Optional: renamed columns, source column: Databricks column
NetAmountUSD: main.sales.orders.net_amount_usd`}</pre>
      <small>
        Only part 1 is needed. Lines starting with # are headings and are not read; any other wording works. A source
        column is the remote field name: the original column name coming from the underlying database or data source,
        not a name Tableau or custom SQL shows.{' '}
        <button type="button" className="table-list-example__guide" onClick={onOpenGuide}>
          More examples
        </button>
      </small>
    </div>
  );
}

function UploadPanel({
  onBrowseRuns,
  onOpenMappingGuide,
}: {
  onBrowseRuns: (proposalRunId?: string) => void;
  onOpenMappingGuide: () => void;
}) {
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [uploads, setUploads] = useState<UploadResponse | null>(null);
  const [selectedFiles, setSelectedFiles] = useState<File[]>([]);
  const [busy, setBusy] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [selectedVolume, setSelectedVolume] = useState('');
  // This page's own migration; the App server keeps none, so other people's choices never change it.
  const [migrationName, setMigrationName] = usePersistentState('migration-name', '', isString);
  const [draftMigrationName, setDraftMigrationName] = useState(migrationName);
  const [processingRuns, setProcessingRuns] = usePersistentState<Record<string, ProcessingRun>>(
    'processing-runs',
    {},
    isProcessingRuns
  );
  const [inputMethod, setInputMethod] = usePersistentState(
    'input-method',
    'upload',
    isOneOf(['upload', 'volume'] as const)
  );
  const [datasourcePath, setDatasourcePath] = usePersistentState('datasource-path', '', isString);
  const [mappingPath, setMappingPath] = usePersistentState('mapping-path', '', isString);
  const [inspectedInput, setInspectedInput] = useState<{ datasourceCount: number; mappingFiles: string[] } | null>(
    null
  );
  const [mappingPreview, setMappingPreview] = useState<{ name: string; content: string } | null>(null);
  const previewRows = useMemo(
    () => (mappingPreview?.name.toLowerCase().endsWith('.csv') ? parseCsv(mappingPreview.content) : []),
    [mappingPreview]
  );

  const workspaceUrl = useWorkspaceUrl();
  const allFiles = uploads?.files ?? [];
  const uploadVolumeUrl = catalogExplorerVolumeUrl(workspaceUrl, uploads?.uploadDestination?.fullName);
  const datasourceVolumeUrl = catalogExplorerVolumeUrl(workspaceUrl, volumeNameFromPath(datasourcePath));
  const mappingVolumeUrl = catalogExplorerVolumeUrl(workspaceUrl, volumeNameFromPath(mappingPath));
  const datasourceCount = allFiles.filter((file) => file.kind === 'Tableau datasource').length;
  const hasTableMapping = allFiles.some((file) => isTableMappingFile(file.name));
  const runKey =
    inputMethod === 'upload'
      ? processingRunKey('upload', selectedVolume, migrationName)
      : processingRunKey('volume', datasourcePath, mappingPath);
  const currentRun = processingRuns[runKey] ?? null;
  // The server names the upload Volume (the one the App was installed with); the page follows it.
  const uploadsQuery = new URLSearchParams({ migration: migrationName }).toString();
  const latestUploadsQuery = useRef(uploadsQuery);
  useEffect(() => {
    latestUploadsQuery.current = uploadsQuery;
  }, [uploadsQuery]);
  const readyToProcess = inputMethod === 'volume' ? inspectedInput !== null : datasourceCount > 0 && hasTableMapping;

  const loadUploads = async () => {
    const query = uploadsQuery;
    const response = await fetch(`/api/uploads?${query}`);
    if (!response.ok) return;
    const payload = (await response.json()) as UploadResponse;
    // Drop a reply for a migration this page has since switched away from.
    if (query !== latestUploadsQuery.current) return;
    setUploads({ ...payload, files: payload.files ?? [] });
    setSelectedVolume(payload.uploadDestination?.fullName ?? '');
    if (!migrationName && payload.migrationName) {
      // A first visit starts with the App's default migration name.
      setMigrationName(payload.migrationName);
      setDraftMigrationName((current) => current || payload.migrationName);
    }
  };

  /** Check and tidy the typed name, then switch this page to it. Returns the name, or null if it is not valid. */
  const applyMigrationName = async (): Promise<string | null> => {
    if (draftMigrationName === migrationName) return migrationName;
    if (!draftMigrationName.trim()) {
      setUploadError('Enter a migration name.');
      return null;
    }
    const response = await fetch('/api/migration-context', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ name: draftMigrationName }),
    });
    const payload = (await response.json()) as { name?: string; error?: string };
    if (!response.ok || !payload.name) {
      setUploadError(payload.error ?? 'Could not set migration name.');
      return null;
    }
    setMigrationName(payload.name);
    setDraftMigrationName(payload.name);
    return payload.name;
  };

  const inspectVolumeInputs = async () => {
    setBusy(true);
    setUploadError(null);
    setInspectedInput(null);
    try {
      const response = await fetch('/api/volume-inputs/inspect', {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ datasourcePath, mappingPath }),
      });
      const payload = (await response.json()) as { datasourceCount?: number; mappingFiles?: string[]; error?: string };
      if (!response.ok || !payload.datasourceCount)
        throw new Error(payload.error ?? 'Could not inspect Volume inputs.');
      setInspectedInput({ datasourceCount: payload.datasourceCount, mappingFiles: payload.mappingFiles ?? [] });
    } catch (error) {
      setUploadError(error instanceof Error ? error.message : 'Could not inspect Volume inputs.');
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    // Re-validate restored Volume paths so a returning user can start without re-entering them.
    if (inputMethod === 'volume' && datasourcePath && mappingPath) void inspectVolumeInputs();
  }, []);

  useEffect(() => {
    void loadUploads();
    const timer = window.setInterval(() => void loadUploads(), 3000);
    return () => window.clearInterval(timer);
  }, [uploadsQuery]);

  useEffect(() => {
    // Follow this page's own run until it finishes.
    if (!currentRun || currentRun.status !== 'running') return;
    const { runId } = currentRun;
    let cancelled = false;
    const checkRun = async () => {
      const response = await fetch(`/api/processing-runs/${runId}`).catch(() => null);
      if (!response?.ok || cancelled) return;
      const { status, message, runUrl } = (await response.json()) as Partial<ProcessingRun>;
      if (cancelled || !status || !message) return;
      setProcessingRuns((runs) =>
        runs[runKey]?.runId === runId
          ? withProcessingRun(runs, runKey, { runId, status, message, runUrl: runUrl ?? runs[runKey].runUrl })
          : runs
      );
    };
    void checkRun();
    const timer = window.setInterval(() => void checkRun(), 5000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [runKey, currentRun?.runId, currentRun?.status]);

  const uploadFiles = async () => {
    setBusy(true);
    setUploadError(null);
    try {
      const name = await applyMigrationName();
      if (!name) return;
      for (const file of selectedFiles) {
        const response = await fetch('/api/uploads', {
          method: 'POST',
          headers: {
            'x-file-name': encodeURIComponent(file.name),
            'x-volume-name': selectedVolume,
            'x-migration-name': name,
            'content-type': 'application/octet-stream',
          },
          body: file,
        });
        const payload = (await response.json()) as { error?: string };
        if (!response.ok) throw new Error(payload.error ?? `Could not upload ${file.name}.`);
      }
      setSelectedFiles([]);
      if (fileInputRef.current) fileInputRef.current.value = '';
      await loadUploads();
    } catch (error) {
      setUploadError(error instanceof Error ? error.message : 'Upload failed.');
    } finally {
      setBusy(false);
    }
  };

  const previewMapping = async (fileName: string) => {
    setUploadError(null);
    const query = new URLSearchParams({ migration: migrationName });
    const response = await fetch(`/api/uploads/${encodeURIComponent(fileName)}/content?${query.toString()}`);
    const payload = (await response.json()) as { name?: string; content?: string; error?: string };
    if (!response.ok || !payload.name || payload.content === undefined) {
      setUploadError(payload.error ?? 'Could not open mapping evidence.');
      return;
    }
    setMappingPreview({ name: payload.name, content: payload.content });
  };

  const processUploads = async () => {
    setBusy(true);
    setUploadError(null);
    try {
      const name = inputMethod === 'upload' ? await applyMigrationName() : migrationName;
      if (name === null) return;
      const key = inputMethod === 'upload' ? processingRunKey('upload', selectedVolume, name) : runKey;
      const response = await fetch('/api/uploads/process', {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({
          volume: selectedVolume,
          migrationName: name,
          inputMethod,
          datasourcePath,
          mappingPath,
        }),
      });
      const responseText = await response.text();
      let payload: { error?: string; detail?: string; runId?: number; runUrl?: string | null; message?: string } = {};
      try {
        payload = JSON.parse(responseText) as typeof payload;
      } catch {
        throw new Error(`Migration request failed with HTTP ${response.status}.`);
      }
      if (!response.ok) {
        throw new Error(
          [payload.error, payload.detail].filter(Boolean).join(' ') || 'Could not start Propose semantic groups.'
        );
      }
      const { runId } = payload;
      if (runId) {
        setProcessingRuns((runs) =>
          withProcessingRun(runs, key, {
            runId,
            runUrl: payload.runUrl ?? null,
            status: 'running',
            message: payload.message ?? `Job run ${runId} submitted.`,
          })
        );
      }
    } catch (error) {
      setUploadError(error instanceof Error ? error.message : 'Processing failed.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card className="upload-card">
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <FileUp className="size-5" />
          Start a migration
        </CardTitle>
      </CardHeader>
      <CardContent className="upload-content">
        <div className="migration-start-grid">
          <label>
            Input method
            <select
              value={inputMethod}
              onChange={(event) => {
                setInputMethod(event.target.value as 'upload' | 'volume');
                setInspectedInput(null);
              }}
            >
              <option value="upload">Upload files</option>
              <option value="volume">Use existing Volume files</option>
            </select>
            <small>Existing Volume files stay in place; the workflow reads them through Unity Catalog.</small>
          </label>
        </div>
        {inputMethod === 'upload' ? (
          <div className="upload-destination">
            <label>
              Migration name
              <span className="upload-destination__name">
                <input
                  value={draftMigrationName}
                  onChange={(event) => setDraftMigrationName(event.target.value)}
                  onBlur={() => {
                    if (draftMigrationName.trim() && draftMigrationName !== migrationName) void applyMigrationName();
                  }}
                  placeholder="my-migration"
                />
              </span>
            </label>
            <div className="upload-destination__path">
              <span>Uploads go to</span>
              <code>
                {selectedVolume
                  ? `/Volumes/${selectedVolume.split('.').join('/')}/${draftMigrationName || 'migration-name'}/`
                  : 'Loading authorized Volume…'}
              </code>
              {uploadVolumeUrl ? (
                <a className="job-run-link volume-link" href={uploadVolumeUrl} target="_blank" rel="noreferrer">
                  Open Volume in Catalog Explorer <ExternalLink aria-hidden="true" />
                </a>
              ) : null}
            </div>
          </div>
        ) : null}
        {inputMethod === 'upload' ? (
          <div className="upload-dropzone">
            <label htmlFor="tableau-files">Choose datasources and a table list</label>
            <p>
              TDS, TDSX, TWB, or TWBX files plus a table list: a .txt, .csv, .yaml, or .json file that names the
              Databricks schemas or tables to use.
            </p>
            <TableListExample onOpenGuide={onOpenMappingGuide} />
            <div className="upload-limits">
              <span>File size limits</span>
              <ul>
                <li>Upload here: up to 100 MB per file.</li>
                <li>
                  Larger files: upload them in Catalog Explorer (up to 5 GB per file) to <code>datasources/</code> in
                  the folder above.
                </li>
                <li>
                  Prefer TDSX or TWBX: they include the extract, which number checks against Tableau need. TDS and TWB
                  files contain no data.
                </li>
              </ul>
            </div>
            <input
              ref={fileInputRef}
              id="tableau-files"
              hidden
              type="file"
              accept=".tds,.tdsx,.twb,.twbx,.txt,.csv,.yaml,.yml,.json"
              multiple
              onChange={(event) => {
                const addedFiles = Array.from(event.target.files ?? []);
                setSelectedFiles((current) => {
                  const filesByIdentity = new Map(
                    current.map((file) => [`${file.name}:${file.size}:${file.lastModified}`, file])
                  );
                  for (const file of addedFiles) {
                    filesByIdentity.set(`${file.name}:${file.size}:${file.lastModified}`, file);
                  }
                  return Array.from(filesByIdentity.values());
                });
                event.target.value = '';
              }}
            />
            <div className="upload-dropzone__actions">
              <Button variant="outline" onClick={() => fileInputRef.current?.click()} disabled={busy}>
                Choose files
              </Button>
              {selectedFiles.length > 0 ? (
                <Button onClick={() => void uploadFiles()} disabled={busy || !selectedVolume}>
                  {busy
                    ? 'Uploading…'
                    : `Upload ${selectedFiles.length} ${selectedFiles.length === 1 ? 'file' : 'files'}`}
                </Button>
              ) : null}
            </div>
            {selectedFiles.length > 0 && !selectedVolume ? (
              <p className="upload-action-hint">Waiting for the authorized Volume before uploading.</p>
            ) : null}
          </div>
        ) : (
          <div className="volume-input-card">
            <div className="volume-input-card__heading">
              <FolderSearch className="size-5" aria-hidden="true" />
              <div>
                <h3>Use existing Unity Catalog files</h3>
                <p>
                  Point to your Tableau files and your table list wherever they are in Unity Catalog. Nothing is copied.
                </p>
              </div>
            </div>
            <div className="volume-input-card__field">
              <label>
                Datasource folder
                <input
                  value={datasourcePath}
                  onChange={(event) => {
                    setDatasourcePath(event.target.value);
                    setInspectedInput(null);
                  }}
                  placeholder="/Volumes/catalog/schema/volume/tableau"
                />
              </label>
              <small>.tds, .tdsx, .twb, and .twbx files in this folder and its subfolders are read.</small>
              {datasourceVolumeUrl ? (
                <a className="job-run-link volume-link" href={datasourceVolumeUrl} target="_blank" rel="noreferrer">
                  Open Volume in Catalog Explorer <ExternalLink aria-hidden="true" />
                </a>
              ) : null}
            </div>
            <div className="volume-input-card__field">
              <label>
                Table list file or folder
                <input
                  value={mappingPath}
                  onChange={(event) => {
                    setMappingPath(event.target.value);
                    setInspectedInput(null);
                  }}
                  placeholder="/Volumes/catalog/schema/volume/docs/databricks-tables.txt"
                />
              </label>
              <small>A .txt, .csv, .yaml, or .json file. For a folder, every such file in it is read.</small>
              <TableListExample onOpenGuide={onOpenMappingGuide} />
              {mappingVolumeUrl && mappingVolumeUrl !== datasourceVolumeUrl ? (
                <a className="job-run-link volume-link" href={mappingVolumeUrl} target="_blank" rel="noreferrer">
                  Open Volume in Catalog Explorer <ExternalLink aria-hidden="true" />
                </a>
              ) : null}
            </div>
            <div className="volume-input-card__action">
              <Button
                variant="outline"
                onClick={() => void inspectVolumeInputs()}
                disabled={busy || !datasourcePath.trim() || !mappingPath.trim()}
              >
                Inspect paths
              </Button>
              {inspectedInput ? (
                <span>
                  Ready: {inspectedInput.datasourceCount} Tableau{' '}
                  {inspectedInput.datasourceCount === 1 ? 'file' : 'files'} and{' '}
                  {inspectedInput.mappingFiles.length === 1
                    ? inspectedInput.mappingFiles[0]
                    : `${inspectedInput.mappingFiles.length} table list files`}
                </span>
              ) : (
                <span>No files are copied.</span>
              )}
            </div>
          </div>
        )}
        {uploadError ? (
          <Alert variant="destructive">
            <AlertCircle className="size-4" />
            <AlertTitle>Action failed</AlertTitle>
            <AlertDescription>{uploadError}</AlertDescription>
          </Alert>
        ) : null}
        {inputMethod === 'upload' ? (
          <>
            <div className="upload-status">
              <div>
                <h3>Files in this migration</h3>
              </div>
              <Badge variant="outline">
                {allFiles.length} uploaded
                {selectedFiles.length > 0 ? ` · ${selectedFiles.length} selected` : ''}
              </Badge>
            </div>
            <div className="upload-file-list">
              {selectedFiles.map((file) => (
                <div className="upload-file upload-file--pending" key={`pending-${file.name}-${file.lastModified}`}>
                  <span>
                    <strong>{file.name}</strong>
                    <small>Pending upload</small>
                  </span>
                  <span>{(file.size / 1024).toFixed(1)} KB</span>
                </div>
              ))}
              {allFiles.length === 0 && selectedFiles.length === 0 ? (
                <p className="upload-file-list__empty">No files uploaded for this migration yet.</p>
              ) : null}
              {allFiles.map((file) => (
                <div className="upload-file" key={file.name}>
                  <span>
                    {file.kind === 'Mapping evidence' ? (
                      <button
                        className="upload-file__preview"
                        type="button"
                        onClick={() => void previewMapping(file.name)}
                      >
                        {file.name}
                      </button>
                    ) : (
                      <strong>{file.name}</strong>
                    )}
                    <small>{file.kind}</small>
                    {file.kind === 'Mapping evidence' && !isTableMappingFile(file.name) ? (
                      <small className="upload-file__warning">
                        Not used: a table list must be a .txt, .csv, .yaml, or .json file.
                      </small>
                    ) : null}
                    {file.volumePath ? (
                      <small className="upload-volume-path" title={file.volumePath}>
                        {file.volumePath}
                      </small>
                    ) : null}
                  </span>
                  <span>{(file.sizeBytes / 1024).toFixed(1)} KB</span>
                </div>
              ))}
            </div>
            <Dialog open={mappingPreview !== null} onOpenChange={(open) => !open && setMappingPreview(null)}>
              <DialogContent className="mapping-preview-dialog">
                <DialogHeader>
                  <DialogTitle>{mappingPreview?.name ?? 'Mapping evidence'}</DialogTitle>
                  <DialogDescription>Uploaded mapping evidence</DialogDescription>
                </DialogHeader>
                {previewRows.length > 0 ? (
                  <div className="mapping-preview-table">
                    <Table>
                      <TableHeader>
                        <TableRow>
                          {previewRows[0].map((heading) => (
                            <TableHead key={heading}>{heading}</TableHead>
                          ))}
                        </TableRow>
                      </TableHeader>
                      <TableBody>
                        {previewRows.slice(1).map((row) => (
                          <TableRow key={row.join('\u0000')}>
                            {previewRows[0].map((heading, columnIndex) => (
                              <TableCell key={heading}>{row[columnIndex] ?? ''}</TableCell>
                            ))}
                          </TableRow>
                        ))}
                      </TableBody>
                    </Table>
                  </div>
                ) : (
                  <pre>{mappingPreview?.content}</pre>
                )}
                <DialogFooter>
                  <Button variant="outline" onClick={() => setMappingPreview(null)}>
                    Close
                  </Button>
                </DialogFooter>
              </DialogContent>
            </Dialog>
          </>
        ) : null}
        {inputMethod === 'upload' ? (
          <ul className="readiness-checklist" aria-label="Ready to propose semantic groups">
            <li className={datasourceCount > 0 ? 'readiness-checklist__done' : undefined}>
              {datasourceCount > 0 ? <CheckCircle2 aria-hidden="true" /> : <AlertCircle aria-hidden="true" />}
              {datasourceCount > 0
                ? `${datasourceCount} Tableau ${datasourceCount === 1 ? 'file' : 'files'} (.tds, .tdsx, .twb, .twbx)`
                : 'Upload at least one .tds, .tdsx, .twb, or .twbx file'}
            </li>
            <li className={hasTableMapping ? 'readiness-checklist__done' : undefined}>
              {hasTableMapping ? <CheckCircle2 aria-hidden="true" /> : <AlertCircle aria-hidden="true" />}
              {hasTableMapping
                ? 'Table list file'
                : 'Upload a table list (.txt, .csv, .yaml, or .json) that names the Databricks schemas or tables to use'}
            </li>
          </ul>
        ) : null}
        <div className="upload-actions">
          <Button
            onClick={() => void processUploads()}
            disabled={busy || !readyToProcess || currentRun?.status === 'running'}
          >
            Propose semantic groups
          </Button>
          <span>
            {!currentRun
              ? 'Starts the Propose semantic groups Job. You review the proposed groups in step 2; nothing is created yet.'
              : currentRun.message}
            {currentRun?.runUrl ? (
              <>
                {' '}
                <a className="job-run-link" href={currentRun.runUrl} target="_blank" rel="noreferrer">
                  View Job run
                  <ExternalLink aria-hidden="true" />
                </a>
              </>
            ) : null}
          </span>
          {currentRun?.status === 'complete' ? (
            <Button onClick={() => onBrowseRuns(String(currentRun.runId))}>Review semantic run</Button>
          ) : null}
        </div>
      </CardContent>
    </Card>
  );
}

type RunFocus = { runId?: string; preferPending?: boolean; nonce: number };

function SemanticRunBrowser({
  sessionUser,
  focus,
  stage = 3,
  onSelectedRunStatusChange,
}: {
  sessionUser: { displayName: string; userName: string } | null;
  focus?: RunFocus;
  stage?: 2 | 3;
  onSelectedRunStatusChange?: (status: string | null) => void;
}) {
  const [root, setRoot] = useState('');
  const [runs, setRuns] = useState<SemanticRun[]>([]);
  const [selectedRunId, setSelectedRunId] = usePersistentState<string | null>(
    'semantic-run-id',
    null,
    (value): value is string | null => value === null || isString(value)
  );
  const [selectedGroupId, setSelectedGroupId] = useState<string | null>(null);
  const [groupReview, setGroupReview] = useState<SemanticGroupReview | null>(null);
  // Step 2: each datasource's tables and the questions only a person can answer.
  const [tableChoices, setTableChoices] = useState<(TableChoicesView & { runId: string }) | null>(null);
  const [savingChoice, setSavingChoice] = useState(false);
  const [loadingChoices, setLoadingChoices] = useState(false);
  const [choiceError, setChoiceError] = useState<string | null>(null);
  const [loadingRuns, setLoadingRuns] = useState(true);
  const [loadingGroup, setLoadingGroup] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [migrationRun, setMigrationRun] = useState<{
    proposalRunId: string;
    runId: number;
    runUrl?: string | null;
    approval?: 'pending' | 'approved' | 'rejected';
    approvalError?: string | null;
    lifeCycleState?: string;
    resultState?: string;
  } | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const loadRuns = async (requestedRoot?: string, options: { quiet?: boolean } = {}) => {
    if (!options.quiet) setLoadingRuns(true);
    setActionError(null);
    try {
      const query = requestedRoot ? `?root=${encodeURIComponent(requestedRoot)}` : '';
      const response = await fetch(`/api/semantic-runs${query}`);
      const payload = (await response.json()) as SemanticRunsResponse;
      if (!response.ok) throw new Error([payload.error, payload.detail].filter(Boolean).join(' '));
      setRoot(payload.root);
      // Remember only a folder the user chose over the installed default, so a reinstall with
      // another output Volume takes effect instead of being masked by an old remembered folder.
      writePersistedValue(
        'semantic-output-root-override',
        payload.root !== (payload.defaultRoot ?? '') ? payload.root : ''
      );
      setRuns(payload.runs ?? []);
      setSelectedRunId((current) =>
        current && payload.runs.some((run) => run.runId === current) ? current : (payload.runs[0]?.runId ?? null)
      );
    } catch (error) {
      if (requestedRoot) setRoot(requestedRoot);
      setActionError(error instanceof Error ? error.message : 'Could not load semantic workflow runs.');
      setRuns([]);
    } finally {
      setLoadingRuns(false);
    }
  };

  useEffect(() => {
    void loadRuns(readPersistedValue('semantic-output-root-override', '', isString) || undefined);
  }, []);

  // Apply a navigation request: the just-proposed run, else the newest run awaiting approval.
  const appliedFocusNonce = useRef<number | null>(null);
  useEffect(() => {
    if (!focus || runs.length === 0 || (!focus.runId && !focus.preferPending)) return;
    if (appliedFocusNonce.current === focus.nonce) return;
    appliedFocusNonce.current = focus.nonce;
    const requested = focus.runId ? runs.find((run) => run.runId === focus.runId) : undefined;
    const pending = runs.find((run) => !run.supersededBy && PENDING_APPROVAL_STATUSES.has(run.status));
    const target = requested ?? (focus.preferPending ? pending : undefined);
    if (target) setSelectedRunId(target.runId);
  }, [focus?.nonce, runs]);

  const selectedRun = useMemo(() => runs.find((run) => run.runId === selectedRunId) ?? null, [runs, selectedRunId]);
  // Changes when the selected group's result lands, so its detail panel reloads during migration.
  const selectedGroupResult =
    selectedRun?.groups.find((group) => group.group_id === selectedGroupId)?.gateStatus ?? null;

  // While a run is migrating, refresh so each group's badge flips as its result lands.
  const selectedRunMigrating = Boolean(selectedRun && MIGRATION_RUNNING_STATUSES.has(selectedRun.status));
  useEffect(() => {
    if (!selectedRunMigrating || !root) return;
    const timer = window.setInterval(() => void loadRuns(root, { quiet: true }), 30000);
    return () => window.clearInterval(timer);
  }, [selectedRunMigrating, root]);

  useEffect(() => {
    const submitted =
      migrationRun && migrationRun.proposalRunId === selectedRun?.runId && migrationRun.approval !== 'rejected';
    onSelectedRunStatusChange?.(submitted ? 'MIGRATION_SUBMITTED' : (selectedRun?.status ?? null));
  }, [selectedRun?.status, selectedRun?.runId, migrationRun]);

  useEffect(() => {
    const groups = selectedRun?.groups ?? [];
    setSelectedGroupId((current) =>
      current && groups.some((group) => group.group_id === current) ? current : (groups[0]?.group_id ?? null)
    );
  }, [selectedRun]);

  useEffect(() => {
    if (!selectedRunId || !selectedGroupId || !root) {
      setGroupReview(null);
      return;
    }
    // Wait until the group selection belongs to the selected run (avoids a stale run/group pair).
    if (!selectedRun?.groups.some((group) => group.group_id === selectedGroupId)) return;
    const loadGroup = async () => {
      setLoadingGroup(true);
      setActionError(null);
      try {
        const response = await fetch(
          `/api/semantic-runs/${selectedRunId}/groups/${selectedGroupId}?root=${encodeURIComponent(root)}`
        );
        const payload = (await response.json()) as SemanticGroupReview;
        if (!response.ok) throw new Error(payload.error ?? 'Could not load semantic group review.');
        setGroupReview(payload);
      } catch (error) {
        setGroupReview(null);
        setActionError(error instanceof Error ? error.message : 'Could not load semantic group review.');
      } finally {
        setLoadingGroup(false);
      }
    };
    void loadGroup();
  }, [root, selectedRunId, selectedGroupId, selectedGroupResult]);

  // Decisions on the selected group's action items, saved as the signed-in user. Several at once (one answer for a
  // table of items) go in one request: one write and one report refresh.
  const saveDecisions = async (decisions: DecisionInput[]) => {
    const response = await fetch(`/api/semantic-runs/${selectedRunId}/groups/${selectedGroupId}/decisions`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ root, decisions }),
    });
    const payload = (await response.json()) as {
      decisions?: DecisionsDocument;
      error?: string;
      detail?: string;
    };
    if (!response.ok || !payload.decisions) {
      throw new Error([payload.error, payload.detail].filter(Boolean).join(' ') || 'The decision was not saved.');
    }
    const saved = payload.decisions;
    setGroupReview((current) => (current ? { ...current, decisions: saved } : current));
  };
  const decisionContext: DecisionContext | undefined =
    groupReview && selectedRunId && selectedGroupId && root
      ? {
          decisions: groupReview.decisions ?? { schema_version: '1.0', decisions: [] },
          save: (decision) => saveDecisions([decision]),
          saveMany: (decisions) => saveDecisions(decisions),
          recheck: async () => {
            const response = await fetch(`/api/semantic-runs/${selectedRunId}/groups/${selectedGroupId}/recheck`, {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ root }),
            });
            const payload = (await response.json()) as { runUrl?: string | null; error?: string; detail?: string };
            if (!response.ok) {
              throw new Error(
                [payload.error, payload.detail].filter(Boolean).join(' ') || 'Repair and recheck did not start.'
              );
            }
            return { runUrl: payload.runUrl };
          },
        }
      : undefined;

  // A person drops a business question (or keeps one dropped before), saved as the signed-in user; no Job runs.
  const dropQuestion =
    selectedRunId && selectedGroupId && root
      ? async (question: BusinessQuestion, dropped: boolean) => {
          const response = await fetch(
            `/api/semantic-runs/${selectedRunId}/groups/${selectedGroupId}/business-questions`,
            {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ root, id: question.id, question: question.question, dropped }),
            }
          );
          const payload = (await response.json()) as {
            dropped?: { dropped: Array<{ id: string; by?: string; at?: string }> };
            error?: string;
            detail?: string;
          };
          if (!response.ok || !payload.dropped) {
            throw new Error([payload.error, payload.detail].filter(Boolean).join(' ') || 'The question was not saved.');
          }
          const entry = payload.dropped.dropped.find((item) => item.id === question.id);
          setGroupReview((current) => {
            const part = current?.migrationReview?.business_questions;
            if (!current?.migrationReview || !part) return current;
            return {
              ...current,
              migrationReview: {
                ...current.migrationReview,
                business_questions: withQuestionDropped(
                  part,
                  question.id,
                  entry ? { by: entry.by, at: entry.at } : null
                ),
              },
            };
          });
        }
      : undefined;

  // Create or update the group's development Genie Agent (a Job run); the link appears when it finishes.
  const createGenieAgent =
    selectedRunId && selectedGroupId && root
      ? async () => {
          const response = await fetch(`/api/semantic-runs/${selectedRunId}/groups/${selectedGroupId}/genie-agent`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ root }),
          });
          const payload = (await response.json()) as { runUrl?: string | null; error?: string; detail?: string };
          if (!response.ok) {
            throw new Error([payload.error, payload.detail].filter(Boolean).join(' ') || 'The Job did not start.');
          }
          return { runUrl: payload.runUrl };
        }
      : undefined;

  // A report an older workflow version wrote: the report refresh Job rewrites it from the saved files.
  const rebuildReport =
    selectedRunId && selectedGroupId && root
      ? async () => {
          const response = await fetch(`/api/semantic-runs/${selectedRunId}/groups/${selectedGroupId}/refresh-report`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ root }),
          });
          const payload = (await response.json()) as { runUrl?: string | null; error?: string; detail?: string };
          if (!response.ok) {
            throw new Error(
              [payload.error, payload.detail].filter(Boolean).join(' ') || 'The report rebuild did not start.'
            );
          }
          return { runUrl: payload.runUrl };
        }
      : undefined;

  // The group's table mapping: changes are saved as the signed-in user; a rebuild runs the group Job.
  const mappingContext: MappingContext | undefined =
    groupReview && selectedRunId && selectedGroupId && root
      ? {
          mapping: groupReview.mapping ?? null,
          changes: groupReview.mappingChanges ?? [],
          sourceTables: groupReview.sourceTables ?? [],
          columnReads: groupReview.migrationReview?.column_reads ?? [],
          save: async (edit: MappingEdit) => {
            const response = await fetch(`/api/semantic-runs/${selectedRunId}/groups/${selectedGroupId}/mapping`, {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ root, edit }),
            });
            const payload = (await response.json()) as {
              mapping?: { table_mappings?: TableMapping[] };
              mappingChanges?: MappingChange[];
              error?: string;
              detail?: string;
            };
            if (!response.ok || !payload.mapping) {
              throw new Error(
                [payload.error, payload.detail].filter(Boolean).join(' ') || 'The mapping change was not saved.'
              );
            }
            const { mapping, mappingChanges } = payload;
            setGroupReview((current) => (current ? { ...current, mapping, mappingChanges } : current));
          },
          rebuild: async () => {
            const response = await fetch(`/api/semantic-runs/${selectedRunId}/groups/${selectedGroupId}/rebuild`, {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ root }),
            });
            const payload = (await response.json()) as { runUrl?: string | null; error?: string; detail?: string };
            if (!response.ok) {
              throw new Error(
                [payload.error, payload.detail].filter(Boolean).join(' ') || 'The rebuild did not start.'
              );
            }
            return { runUrl: payload.runUrl };
          },
        }
      : undefined;

  useEffect(() => {
    if (stage !== 2 || !selectedRunId || !root) return;
    let cancelled = false;
    setChoiceError(null);
    setLoadingChoices(true);
    fetch(`/api/semantic-runs/${selectedRunId}/tables?root=${encodeURIComponent(root)}`)
      .then(async (response) => (response.ok ? ((await response.json()) as TableChoicesView) : null))
      .then((view) => {
        if (!cancelled) setTableChoices(view ? { ...view, runId: selectedRunId } : null);
      })
      .catch(() => {
        if (!cancelled) setTableChoices(null);
      })
      .finally(() => {
        if (!cancelled) setLoadingChoices(false);
      });
    return () => {
      cancelled = true;
    };
  }, [stage, selectedRunId, root]);

  // Step 2 and the run list again: a build started after the first approval locks its groups once its run
  // records the approval, and the approval card lists the run.
  const refreshTableChoices = async () => {
    if (!selectedRunId || !root) return;
    const refreshed = await fetch(`/api/semantic-runs/${selectedRunId}/tables?root=${encodeURIComponent(root)}`).catch(
      () => null
    );
    if (refreshed?.ok) setTableChoices({ ...((await refreshed.json()) as TableChoicesView), runId: selectedRunId });
    void loadRuns(root, { quiet: true });
  };

  const chooseTables = async (input: TableChoiceInput): Promise<boolean> => {
    if (!selectedRunId) return false;
    setSavingChoice(true);
    setChoiceError(null);
    try {
      const response = await fetch(`/api/semantic-runs/${selectedRunId}/tables`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ ...input, root }),
      });
      const payload = (await response.json()) as TableChoicesView & { error?: string; detail?: string };
      if (!response.ok) throw new Error(payload.error ?? 'The answer was not saved.');
      setTableChoices({ ...payload, runId: selectedRunId });
      return true;
    } catch (error) {
      setChoiceError(error instanceof Error ? error.message : 'The answer was not saved.');
      return false;
    } finally {
      setSavingChoice(false);
    }
  };

  const startMigration = async () => {
    if (!selectedRunId || submitting) return;
    setSubmitting(true);
    setActionError(null);
    try {
      const response = await fetch(`/api/semantic-runs/${selectedRunId}/migrate`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ root }),
      });
      const payload = (await response.json()) as { runId?: number; runUrl?: string | null; error?: string };
      if (!response.ok || !payload.runId) throw new Error(payload.error ?? 'Could not start semantic migration.');
      setMigrationRun({
        proposalRunId: selectedRunId,
        runId: payload.runId,
        runUrl: payload.runUrl,
        approval: 'pending',
      });
    } catch (error) {
      setActionError(error instanceof Error ? error.message : 'Could not start semantic migration.');
    } finally {
      setSubmitting(false);
    }
  };

  const migrationRunId = migrationRun?.runId;
  const migrationFinished = migrationRun?.lifeCycleState === 'TERMINATED' || migrationRun?.approval === 'rejected';
  useEffect(() => {
    if (!migrationRunId || migrationFinished) return;
    let cancelled = false;
    const check = async () => {
      const response = await fetch(`/api/semantic-migrations/${migrationRunId}`);
      if (!response.ok || cancelled) return;
      const status = (await response.json()) as {
        approval: 'pending' | 'approved' | 'rejected';
        approvalError: string | null;
        lifeCycleState: string;
        resultState: string;
      };
      setMigrationRun((current) => {
        if (!current || current.runId !== migrationRunId) return current;
        if (current.approval !== 'approved' && status.approval === 'approved') void loadRuns(root);
        return { ...current, ...status };
      });
    };
    void check();
    const timer = window.setInterval(() => void check(), 10000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [migrationRunId, migrationFinished]);

  const migrationForSelectedRun = migrationRun && migrationRun.proposalRunId === selectedRunId ? migrationRun : null;
  const selectedRunStatus = selectedRun?.supersededBy ? 'SUPERSEDED' : selectedRun?.status;
  const awaitingApproval = Boolean(
    selectedRun && !selectedRun.supersededBy && PENDING_APPROVAL_STATUSES.has(selectedRun.status)
  );
  const choices = stage === 2 && tableChoices?.available && tableChoices.runId === selectedRunId ? tableChoices : null;
  const checkingTables = stage === 2 && loadingChoices && !choices;
  // Step 3: a group left out in step 2 is not built; it can be built now.
  const leftOutGroup =
    stage === 3
      ? selectedRun?.groups.find(
          (group) => group.group_id === selectedGroupId && (group.status === 'LEFT_OUT' || group.status === 'NOT_BUILT')
        )
      : undefined;

  return (
    <section className="run-browser" aria-label="Semantic migration runs">
      <Card className="workspace-card run-browser__header">
        <CardContent className="run-browser__controls">
          <div className="run-browser__volume-row">
            <label>
              Workflow output folder
              <input
                value={root}
                onChange={(event) => setRoot(event.target.value)}
                placeholder="/Volumes/catalog/schema/volume/semantic_workflows"
              />
            </label>
            <Button
              variant="outline"
              onClick={() => void loadRuns(root)}
              disabled={loadingRuns || !root.startsWith('/Volumes/')}
            >
              {loadingRuns ? 'Loading…' : 'Load runs'}
            </Button>
          </div>
          <label className="run-browser__run-select">
            Run
            <select
              value={selectedRunId ?? ''}
              onChange={(event) => setSelectedRunId(event.target.value || null)}
              disabled={loadingRuns || runs.length === 0}
            >
              {runs.length === 0 ? <option value="">No retained runs</option> : null}
              {runs.map((run) => (
                <option key={run.runId} value={run.runId}>
                  {runLabel(run)} · {statusLabel(run.supersededBy ? 'SUPERSEDED' : run.status)}
                </option>
              ))}
            </select>
          </label>
        </CardContent>
      </Card>

      {actionError ? (
        <Alert variant="destructive">
          <AlertCircle className="size-4" />
          <AlertTitle>Action failed</AlertTitle>
          <AlertDescription>{actionError}</AlertDescription>
        </Alert>
      ) : null}

      {loadingRuns ? <LoadingState /> : null}
      {!loadingRuns && runs.length === 0 ? (
        <EmptyMessage
          title="No retained runs"
          description="Check the workflow output folder or run semantic grouping first."
        />
      ) : null}
      {!loadingRuns && runs.length > 0 ? (
        <div className="run-browser__workspace">
          <aside className="run-browser__sidebar" aria-label="Selected run">
            {selectedRun ? (
              <Card className="workspace-card run-summary-card">
                <CardHeader>
                  <div className="run-summary-heading">
                    <CardTitle>{selectedRun.migrationName || selectedRun.runFolder}</CardTitle>
                    <StatusBadge status={selectedRunStatus} />
                  </div>
                </CardHeader>
                <CardContent className="run-summary-content">
                  <p>{selectedRun.headline}</p>
                  <dl className="run-summary-list">
                    <div>
                      <dt>Started</dt>
                      <dd>
                        {selectedRun.createdAt ? new Date(selectedRun.createdAt).toLocaleString() : 'Unavailable'}
                      </dd>
                    </div>
                    <div>
                      <dt>Input</dt>
                      <dd>
                        <code>{selectedRun.inputVolumePath ?? 'Unavailable'}</code>
                      </dd>
                    </div>
                    <div>
                      <dt>Run folder</dt>
                      <dd>
                        <code>{selectedRun.runFolder}</code>
                      </dd>
                    </div>
                    <div>
                      <dt>Run ID</dt>
                      <dd>
                        <code>{selectedRun.runId}</code>
                      </dd>
                    </div>
                  </dl>
                  {selectedRun.supersededBy ? (
                    <div className="run-next-step run-next-step--muted">
                      <strong>Superseded</strong>
                      <p>
                        A newer proposal exists for the same input:{' '}
                        <strong>
                          {(() => {
                            const newer = runs.find((run) => run.runFolder === selectedRun.supersededBy);
                            return newer ? runLabel(newer) : selectedRun.supersededBy;
                          })()}
                        </strong>
                        . Review and approve that run instead.
                      </p>
                    </div>
                  ) : null}
                  {selectedRun.approval && !migrationForSelectedRun ? (
                    <div className="run-next-step run-next-step--done">
                      <strong>Approved</strong>
                      <p>
                        By {selectedRun.approval.approvedBy ?? 'unknown'}
                        {selectedRun.approval.approvedAt
                          ? ` on ${new Date(selectedRun.approval.approvedAt).toLocaleString()}`
                          : ''}
                        .
                      </p>
                      {(selectedRun.approval.runs?.length ?? 0) > 1 ? (
                        <ol className="approval-runs">
                          {selectedRun.approval.runs?.map((item, position) => (
                            <li key={item.migrationRunId ?? position}>
                              <span>
                                {item.approvedAt ? new Date(item.approvedAt).toLocaleString() : 'Unknown time'}
                                {' · '}
                                {item.approvedBy ?? 'unknown'}
                                {item.groups.length ? ` · ${item.groups.join(', ')}` : ''}
                              </span>
                              {item.migrationRunUrl ? (
                                <a
                                  className="job-run-link"
                                  href={item.migrationRunUrl}
                                  target="_blank"
                                  rel="noreferrer"
                                >
                                  View Job run <ExternalLink aria-hidden="true" />
                                </a>
                              ) : null}
                            </li>
                          ))}
                        </ol>
                      ) : selectedRun.approval.migrationRunId ? (
                        <small>
                          Migration run {selectedRun.approval.migrationRunId}{' '}
                          {selectedRun.approval.migrationRunUrl ? (
                            <a
                              className="job-run-link"
                              href={selectedRun.approval.migrationRunUrl}
                              target="_blank"
                              rel="noreferrer"
                            >
                              View Job run <ExternalLink aria-hidden="true" />
                            </a>
                          ) : null}
                        </small>
                      ) : null}
                    </div>
                  ) : null}
                  {stage === 3 && awaitingApproval && !migrationForSelectedRun ? (
                    <div className="run-next-step run-next-step--muted">
                      <strong>Not approved yet</strong>
                      <p>Metric Views are built after approval. Open step 2 to review and approve this run.</p>
                    </div>
                  ) : null}
                  {stage === 2 &&
                  awaitingApproval &&
                  (!migrationForSelectedRun || migrationForSelectedRun.approval === 'rejected') ? (
                    checkingTables ? (
                      <div className="run-next-step run-next-step--muted">
                        <strong>Checking the tables…</strong>
                      </div>
                    ) : choices ? (
                      <div className="run-next-step">
                        <strong>Next step: check the tables</strong>
                        <p>
                          {choices.open
                            ? `Answer ${choices.open} ${choices.open === 1 ? 'question' : 'questions'} on the right, then approve there.`
                            : 'Every datasource has its tables. Approve on the right to build the Metric Views.'}
                        </p>
                      </div>
                    ) : (
                      <div className="run-next-step">
                        <strong>Next step: approve</strong>
                        <p>
                          Check each group&apos;s datasources and target tables, then approve. This starts the Migrate
                          approved semantic groups Job for exactly this run.
                        </p>
                        <Button onClick={() => void startMigration()} disabled={submitting}>
                          <Play className="size-4" aria-hidden="true" />
                          {submitting
                            ? 'Starting…'
                            : `Approve and migrate ${selectedRun.groups.length} ${
                                selectedRun.groups.length === 1 ? 'group' : 'groups'
                              }`}
                        </Button>
                        <small>Approval is recorded as {sessionUser?.displayName ?? 'the signed-in user'}.</small>
                      </div>
                    )
                  ) : null}
                  {migrationForSelectedRun ? (
                    <Alert variant={migrationForSelectedRun.approval === 'rejected' ? 'destructive' : 'default'}>
                      {migrationForSelectedRun.approval === 'rejected' ? (
                        <AlertCircle className="size-4" />
                      ) : (
                        <CheckCircle2 className="size-4" />
                      )}
                      <AlertTitle>
                        {migrationForSelectedRun.approval === 'rejected'
                          ? 'Approval rejected'
                          : migrationForSelectedRun.approval === 'approved'
                            ? migrationForSelectedRun.lifeCycleState === 'TERMINATED'
                              ? `Migration finished: ${statusLabel(migrationForSelectedRun.resultState)}`
                              : 'Approved: migrating groups'
                            : 'Checking approval…'}
                      </AlertTitle>
                      <AlertDescription>
                        {migrationForSelectedRun.approvalError ? (
                          <span className="migration-run-error">{migrationForSelectedRun.approvalError}</span>
                        ) : null}
                        <span>
                          Migration run {migrationForSelectedRun.runId}{' '}
                          {migrationForSelectedRun.runUrl ? (
                            <a
                              className="job-run-link"
                              href={migrationForSelectedRun.runUrl}
                              target="_blank"
                              rel="noreferrer"
                            >
                              View Job run <ExternalLink aria-hidden="true" />
                            </a>
                          ) : null}
                        </span>
                      </AlertDescription>
                    </Alert>
                  ) : null}
                </CardContent>
              </Card>
            ) : null}

            {selectedRun?.groups.length && !choices ? (
              <Card className="workspace-card">
                <CardHeader>
                  <CardTitle>Semantic groups · {selectedRun.groups.length}</CardTitle>
                </CardHeader>
                <CardContent className="semantic-run-groups">
                  {selectedRun.groups.map((group) => (
                    <button
                      type="button"
                      key={group.group_id}
                      aria-pressed={group.group_id === selectedGroupId}
                      className={
                        group.group_id === selectedGroupId
                          ? 'semantic-run-group semantic-run-group--selected'
                          : 'semantic-run-group'
                      }
                      onClick={() => setSelectedGroupId(group.group_id)}
                    >
                      <span className="semantic-run-group__title">
                        <strong>{group.display_name}</strong>
                        <StatusBadge status={groupDisplayStatus(group, selectedRun.status)} />
                      </span>
                      <small title={group.candidate_metric_view_fqn ?? undefined}>
                        {(group.toDecide != null || group.questions) &&
                        group.status !== 'LEFT_OUT' &&
                        group.status !== 'NOT_BUILT'
                          ? [
                              // Where the gate stopped (the badge says the status; a group ready for sign-off needs no more).
                              group.gateStatus === 'READY_FOR_SIGN_OFF' ? null : group.gateHeadline?.replace(/\.$/, ''),
                              group.toDecide != null
                                ? group.toDecide
                                  ? `${group.toDecide} to decide`
                                  : 'Nothing to decide'
                                : null,
                              group.questions?.total
                                ? `${group.questions.answerable} of ${group.questions.total} questions`
                                : null,
                            ]
                              .filter(Boolean)
                              .join(' · ')
                          : (group.candidate_metric_view_fqn?.split('.').pop() ?? 'Candidate not created')}
                      </small>
                    </button>
                  ))}
                </CardContent>
              </Card>
            ) : null}
          </aside>

          <div className="run-browser__detail">
            {stage === 2 && selectedRun?.mappingSkipped?.length ? (
              <SkippedMappingRows rows={selectedRun.mappingSkipped} />
            ) : null}
            {choices ? (
              <TableChoicesPanel
                key={selectedRunId ?? ''}
                runKey={selectedRunId ?? ''}
                onRefresh={refreshTableChoices}
                view={choices}
                saving={savingChoice}
                error={choiceError}
                onChoose={chooseTables}
                approving={submitting}
                onApprove={
                  awaitingApproval && (!migrationForSelectedRun || migrationForSelectedRun.approval === 'rejected')
                    ? () => void startMigration()
                    : undefined
                }
                onBuildLater={async () => {
                  const response = await fetch(`/api/semantic-runs/${selectedRunId}/build-groups`, {
                    method: 'POST',
                    headers: { 'content-type': 'application/json' },
                    body: JSON.stringify({ root }),
                  });
                  const payload = (await response.json()) as { started?: StartedBuild[]; error?: string };
                  if (!response.ok)
                    throw new Error(
                      [payload.error, (payload as { detail?: string }).detail].filter(Boolean).join(' ') ||
                        'The build did not start.'
                    );
                  return payload.started ?? [];
                }}
                approverName={sessionUser?.displayName ?? 'the signed-in user'}
              />
            ) : null}
            {leftOutGroup ? (
              <LeftOutGroupCard
                groupName={leftOutGroup.display_name}
                waiting={leftOutGroup.status === 'NOT_BUILT'}
                build={async () => {
                  const response = await fetch(
                    `/api/semantic-runs/${selectedRunId}/groups/${leftOutGroup.group_id}/build-left-out`,
                    {
                      method: 'POST',
                      headers: { 'content-type': 'application/json' },
                      body: JSON.stringify({ root }),
                    }
                  );
                  const payload = (await response.json()) as { runUrl?: string | null; error?: string };
                  if (!response.ok) throw new Error(payload.error ?? 'The build did not start.');
                  return { runUrl: payload.runUrl };
                }}
              />
            ) : null}
            {checkingTables || (!choices && !leftOutGroup && loadingGroup) ? <DetailLoadingState /> : null}
            {!choices && !checkingTables && !leftOutGroup && !loadingGroup && groupReview ? (
              <SemanticGroupReviewPanel
                review={groupReview}
                awaitingApproval={awaitingApproval}
                showResults={stage === 3 && !awaitingApproval}
                inProgress={groupDisplayStatus(groupReview.group, selectedRun?.status) === 'MIGRATION_IN_PROGRESS'}
                decisionContext={stage === 3 && !awaitingApproval ? decisionContext : undefined}
                mappingContext={stage === 3 && !awaitingApproval ? mappingContext : undefined}
                onRebuildReport={stage === 3 && !awaitingApproval ? rebuildReport : undefined}
                onDropQuestion={stage === 3 && !awaitingApproval ? dropQuestion : undefined}
                onCreateGenieAgent={stage === 3 && !awaitingApproval ? createGenieAgent : undefined}
              />
            ) : null}
            {!loadingGroup && !groupReview && selectedRun && selectedRun.groups.length === 0 ? (
              <EmptyMessage title="No groups yet" description="This run has not produced semantic groups." />
            ) : null}
          </div>
        </div>
      ) : null}
    </section>
  );
}

/** Step 3, a group left out in step 2: not built; Build this group brings its datasources back and builds it. */
function LeftOutGroupCard({
  groupName,
  waiting,
  build,
}: {
  groupName: string;
  // Not left out: brought back or made in step 2 after the first approval, and not built yet.
  waiting: boolean;
  build: () => Promise<{ runUrl?: string | null }>;
}) {
  const [state, setState] = useState<{ running?: boolean; runUrl?: string | null; error?: string } | null>(null);
  return (
    <Card className="workspace-card">
      <CardHeader>
        <CardTitle>{waiting ? `${groupName} is not built yet` : `${groupName} was left out`}</CardTitle>
      </CardHeader>
      <CardContent className="semantic-review-section">
        <p>
          {waiting
            ? 'It was changed in step 2 after the first approval, so no Metric View was built yet. Build this group builds it with its datasources and tables as step 2 shows them.'
            : 'Its datasources were left out in step 2, so no Metric View was built. Build this group brings them back with the tables found for them and builds its Metric View.'}{' '}
          To check or change its datasources and tables first, open step 2 and build it there. Other groups are not
          touched; it takes about as long as building one group.
        </p>
        <div className="outdated-report__actions">
          <Button
            onClick={() => {
              setState({ running: true });
              build()
                .then((result) => setState(result))
                .catch((error: unknown) =>
                  setState({ error: error instanceof Error ? error.message : 'The build did not start.' })
                );
            }}
            disabled={state?.running || Boolean(state?.runUrl)}
          >
            <Play className="size-4" aria-hidden="true" />
            {state?.running ? 'Starting…' : state?.runUrl ? 'Build started' : 'Build this group'}
          </Button>
          {state?.runUrl ? (
            <a className="job-run-link" href={state.runUrl} target="_blank" rel="noreferrer">
              View Job run <ExternalLink aria-hidden="true" />
            </a>
          ) : null}
          {state?.error ? <span className="action-decision__error">{state.error}</span> : null}
        </div>
      </CardContent>
    </Card>
  );
}

/** Table mapping files or rows the Propose run could not use: listed, so a missing table is not a surprise. */
function SkippedMappingRows({ rows }: { rows: SkippedMappingRow[] }) {
  const shown = 6;
  const [expanded, setExpanded] = useState(false);
  const visible = expanded ? rows : rows.slice(0, shown);
  return (
    <Alert className="skipped-mapping-rows">
      <AlertCircle className="size-4" />
      <AlertTitle>
        {rows.length === 1 ? '1 table list line was left out' : `${rows.length} table list lines were left out`}
      </AlertTitle>
      <AlertDescription>
        <p>They could not be used. If a datasource is missing its tables, fix these lines and propose again.</p>
        <ul>
          {visible.map((row) => (
            <li key={skippedMappingText(row)}>{skippedMappingText(row)}</li>
          ))}
        </ul>
        {rows.length > shown ? (
          <Button variant="link" size="sm" onClick={() => setExpanded(!expanded)}>
            {expanded ? 'Show fewer' : `Show ${rows.length - shown} more`}
          </Button>
        ) : null}
      </AlertDescription>
    </Alert>
  );
}

function StatusBadge({ status }: { status: string | null | undefined }) {
  return (
    <Badge variant="outline" className={`status-badge status-badge--${statusTone(status)}`}>
      {statusLabel(status)}
    </Badge>
  );
}

function GroupMembership({ summary }: { summary: SemanticGroupReview['sourceSummary'] }) {
  const fileName = (sourcePath?: string) => sourcePath?.split('/').pop() ?? '';
  const rows = [
    ...(summary?.datasources ?? []).map((item) => ({ ...item, role: 'Primary' })),
    ...(summary?.supporting_datasources ?? []).map((item) => ({ ...item, role: 'Supporting' })),
  ];
  if (!rows.length && !summary?.target_tables?.length) return null;
  return (
    <div className="group-membership">
      <h4>Proposed membership</h4>
      {rows.length ? (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Tableau datasource</TableHead>
              <TableHead>File</TableHead>
              <TableHead>Data</TableHead>
              <TableHead>Role</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {rows.map((item) => (
              // One workbook can hold several datasources, so its path alone is not a unique key.
              <TableRow key={`${item.role}-${item.source_path ?? ''}-${item.datasource_name ?? ''}`}>
                <TableCell>{item.datasource_name ?? 'Unnamed datasource'}</TableCell>
                <TableCell>
                  <code>{fileName(item.source_path)}</code>
                </TableCell>
                <TableCell>{item.extract_origin?.label ?? '—'}</TableCell>
                <TableCell>{item.role}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      ) : null}
      {summary?.target_tables?.length ? (
        <div className="group-membership__targets">
          <span>Databricks target tables</span>
          <div className="action-names">
            {summary.target_tables.map((table) => (
              <span key={table}>{table}</span>
            ))}
          </div>
        </div>
      ) : null}
    </div>
  );
}

const SOURCE_NAMES: Record<string, string> = { tableau: 'Tableau', powerbi: 'Power BI' };

function SemanticGroupReviewPanel({
  review,
  awaitingApproval = false,
  showResults = true,
  inProgress = false,
  decisionContext,
  mappingContext,
  onRebuildReport,
  onDropQuestion,
  onCreateGenieAgent,
}: {
  review: SemanticGroupReview;
  awaitingApproval?: boolean;
  showResults?: boolean;
  inProgress?: boolean;
  decisionContext?: DecisionContext;
  mappingContext?: MappingContext;
  // Runs the report refresh Job for this group (a report an older workflow version wrote).
  onRebuildReport?: () => Promise<{ runUrl?: string | null }>;
  // Drops a business question from the count, or keeps one dropped before.
  onDropQuestion?: (question: BusinessQuestion, dropped: boolean) => Promise<void>;
  // Starts the Job that creates or updates the group's development Genie Agent.
  onCreateGenieAgent?: () => Promise<{ runUrl?: string | null }>;
}) {
  const migration = review.migrationReview;
  // An action item's request to open the table mapping on a column.
  // Table mapping in a window over the page, for the item a "Pick it in Table mapping" answer came from.
  const [mappingWindow, setMappingWindow] = useState<{
    request: MappingRequest | null;
    item: { id?: string; title: string; question?: string };
  } | null>(null);
  const openMapping = (fix: MappingFix | null, item: { id?: string; title: string; question?: string }) =>
    setMappingWindow({ request: fix?.table ? { ...fix, nonce: Date.now() } : null, item });
  const [openReport, setOpenReport] = useState<'migration' | 'repair' | null>(null);
  const reportHtml =
    openReport === 'migration' ? review.reports?.migrationReviewHtml : review.reports?.repairReviewHtml;
  const reportTitle = openReport === 'migration' ? 'Semantic migration review' : 'Metric View repair report';
  const source = SOURCE_NAMES[migration?.source_system ?? ''] ?? 'Tableau';
  // Decisions saved since the report was built count at once, as in the review items.
  const actionView = migration?.action_groups
    ? withSavedDecisions<ActionItem, ActionGroups>(migration.action_groups, decisionContext?.decisions)
    : null;
  const openItems = (actionView?.groups ?? [])
    .filter((group) => group.category !== 'sign_off')
    .flatMap((group) => group.items)
    .filter((item) => !item.settled);
  const needsAnswer = new Set(openItems.flatMap((item) => item.names ?? [item.title]).map(nameKey));
  const questions = migration?.business_questions ?? null;
  const questionsNeeding = questionsWaitingOn(questions?.questions);
  // Every column of the tables chosen in step 2: what "I know the column" picks from (full name for Genie Code).
  const columnChoices = (migration?.tables ?? []).flatMap((table) =>
    (table.all_columns ?? table.columns.map((column) => column.column)).map((column) => ({
      value: `${table.table}.${column}`,
      label: `${table.table.split('.').pop()}.${column}`,
    }))
  );
  const waiting =
    questions?.questions.filter((question) => !question.dropped && question.status === 'WAITING').length ?? 0;
  const contract = migration?.gate?.stages.find((stage) => stage.key === 'contract');
  const measureCount = (migration?.measure_breakdown ?? []).reduce((total, group) => total + group.count, 0);
  const tableCount = migration?.tables?.length ?? contract?.tables?.length ?? 0;
  // Certify for production; signing off from the App is decided later (plan section 14).
  const signOff = migration?.action_groups?.groups.find((group) => group.category === 'sign_off')?.items[0];
  // Needs you while it has items; with nothing to decide, the measures.
  const firstTab: Step3Tab = openItems.length ? 'needs' : 'measures';
  // The tab a person chose, per group: another group opens on its own first tab.
  const [tabs, setTabs] = useState<Record<string, Step3Tab>>({});
  const tab = tabs[review.group.group_id] ?? firstTab;
  const setTab = (next: Step3Tab) => setTabs((chosen) => ({ ...chosen, [review.group.group_id]: next }));
  const questionsCount = !questions
    ? null
    : waiting
      ? { count: `! ${waiting} waiting`, tone: 'warning' as const }
      : questions.answerable < questions.total
        ? { count: `${questions.answerable} of ${questions.total}`, tone: 'warning' as const }
        : { count: `✓ ${questions.answerable} of ${questions.total}`, tone: 'success' as const };
  return (
    <div className="semantic-review-stack">
      {showResults && migration ? (
        <Card className="workspace-card step3-card">
          <header className="step3-head">
            <div className="step3-head__title">
              <CardTitle>{review.group.display_name}</CardTitle>
              <MetricViewName
                fullName={migration.candidate?.metric_view_fqn ?? review.group.candidate_metric_view_fqn}
                exists={Boolean(migration.candidate?.metric_view_fqn)}
              />
            </div>
            <div className="step3-head__links">
              {review.genieAgent ? (
                <a className="job-run-link" href={review.genieAgent.url} target="_blank" rel="noreferrer">
                  Open Genie Agent <ExternalLink aria-hidden="true" />
                </a>
              ) : null}
              <Button
                variant="outline"
                size="sm"
                onClick={() => setOpenReport('migration')}
                disabled={!review.reports?.migrationReviewHtml}
              >
                <FileText className="size-4" aria-hidden="true" />
                Full report
              </Button>
              {review.reports?.repairReviewHtml ? (
                <Button variant="outline" size="sm" onClick={() => setOpenReport('repair')}>
                  <Wrench className="size-4" aria-hidden="true" />
                  Repair report
                </Button>
              ) : null}
            </div>
          </header>
          <details className="step3-sources">
            <summary>Datasources in this group · {review.sourceSummary?.datasource_count ?? '—'}</summary>
            <p>{review.sourceSummary?.grouping_rationale ?? 'Grouping rationale is unavailable.'}</p>
            <GroupMembership summary={review.sourceSummary} />
          </details>
          {onRebuildReport && isOutdatedReport(migration) ? (
            <OutdatedReportNotice missing={missingReportParts(migration)} rebuild={onRebuildReport} />
          ) : null}
          {migration.gate ? (
            <section className="step3-gate">
              <div className="step3-gate__head">
                <h3>Release gate</h3>
                <StatusBadge status={migration.gate.status} />
                <span>{migration.gate.next_step ? `Next: ${migration.gate.next_step}` : migration.gate.headline}</span>
              </div>
              <StageCards
                stages={migration.gate.stages}
                onOpenTab={setTab}
                help={(stage) => (stage.help ? <InfoTooltip label={stage.label} content={stage.help} /> : null)}
              />
            </section>
          ) : null}
          <NumbersBar breakdown={migration.measure_breakdown} needsAnswer={needsAnswer} source={source} />
          <Step3Tabs
            tab={tab}
            onChange={setTab}
            tabs={[
              {
                key: 'needs',
                label: 'Needs you',
                count: String(openItems.length),
                tone: openItems.length ? 'warning' : 'success',
              },
              { key: 'measures', label: 'Measures', count: String(measureCount) },
              { key: 'tables', label: 'Tables', count: String(tableCount) },
              ...(questionsCount
                ? [{ key: 'questions' as const, label: 'Business questions', ...questionsCount }]
                : []),
            ]}
          />
          <div className="step3-panel" role="tabpanel">
            {tab === 'needs' ? (
              migration.action_groups ? (
                <ActionGroupsView
                  actionGroups={migration.action_groups}
                  repairHistory={migration.repair_history}
                  decisionContext={decisionContext}
                  onOpenMapping={mappingContext?.mapping ? openMapping : undefined}
                  mappingChange={(fix) => mappingChangeFor(mappingContext?.mapping ?? null, fix)}
                  mappingChanges={mappingContext?.changes}
                  reportGeneratedAt={migration.generated_at}
                  onRebuild={mappingContext?.rebuild}
                  showRecheck={false}
                  questionsNeeding={questionsNeeding}
                  columnChoices={columnChoices}
                />
              ) : (
                <p className="step3-panel__intro">{migration.headline ?? 'No review items were recorded.'}</p>
              )
            ) : null}
            {tab === 'questions' && questions ? (
              <BusinessQuestionsPanel
                part={questions}
                onDrop={onDropQuestion}
                agent={review.genieAgent}
                onCreateAgent={onCreateGenieAgent}
                onOpenNeeds={() => setTab('needs')}
              />
            ) : null}
            {tab === 'measures' ? (
              <MeasuresTab
                key={review.group.group_id}
                breakdown={migration.measure_breakdown}
                contract={contract?.measures}
                outcomes={migration.parity?.outcomes}
                metricView={migration.candidate?.metric_view_fqn}
                needsAnswer={needsAnswer}
                source={source}
                onOpenNeeds={() => setTab('needs')}
              />
            ) : null}
            {tab === 'tables' ? (
              <TablesTab
                key={review.group.group_id}
                tables={migration.tables}
                fallback={contract?.tables}
                source={source}
              />
            ) : null}
          </div>
          {(decisionContext && migration.action_groups) || signOff ? (
            <footer className="step3-actions">
              {decisionContext && migration.action_groups ? (
                <RecheckBar
                  context={decisionContext}
                  listed={listedOnReview(migration.action_groups)}
                  genieNote={migration.action_groups.genie_note}
                />
              ) : null}
              {signOff ? (
                <p className="step3-actions__signoff">
                  <strong>Sign-off:</strong> {signOff.detail}
                </p>
              ) : null}
            </footer>
          ) : null}
        </Card>
      ) : (
        <Card className="workspace-card semantic-group-overview-card">
          <CardHeader>
            <div className="semantic-group-overview-heading">
              <span>Selected semantic group</span>
              <CardTitle>{review.group.display_name}</CardTitle>
            </div>
          </CardHeader>
          <CardContent className="semantic-review-section">
            <p>{review.sourceSummary?.grouping_rationale ?? 'Grouping rationale is unavailable.'}</p>
            <GroupMembership summary={review.sourceSummary} />
            {awaitingApproval ? (
              <p className="approval-hint">
                The candidate Metric View is built and evaluated after you approve this proposal.
              </p>
            ) : null}
            {showResults ? (
              <EmptyMessage
                title={inProgress ? 'Migration in progress' : 'Migration review pending'}
                description={
                  inProgress
                    ? "This group's Metric View is being built and evaluated. Results appear here when it finishes; the page refreshes every 30 seconds."
                    : 'This group has not produced a migration review yet.'
                }
              />
            ) : null}
            <div className="artifact-path">
              <span>Candidate Metric View</span>
              <MetricViewName
                fullName={migration?.candidate?.metric_view_fqn ?? review.group.candidate_metric_view_fqn}
                exists={Boolean(migration?.candidate?.metric_view_fqn)}
              />
            </div>
          </CardContent>
        </Card>
      )}

      {mappingContext?.mapping ? (
        <Dialog open={mappingWindow !== null} onOpenChange={(open) => !open && setMappingWindow(null)}>
          <DialogContent className="mapping-dialog">
            <DialogHeader>
              <DialogTitle>Table mapping · {mappingWindow?.item.title}</DialogTitle>
              <DialogDescription>{mappingWindow?.item.question}</DialogDescription>
            </DialogHeader>
            {mappingWindow ? (
              <MappingEditor
                key={mappingWindow.request?.nonce ?? mappingWindow.item.id ?? mappingWindow.item.title}
                context={mappingContext}
                request={mappingWindow.request}
                variant="dialog"
                forItem={mappingWindow.item}
                onSaved={() => setMappingWindow(null)}
              />
            ) : null}
          </DialogContent>
        </Dialog>
      ) : null}

      <Dialog open={openReport !== null} onOpenChange={(open) => !open && setOpenReport(null)}>
        <DialogContent className="semantic-report-dialog">
          <DialogHeader>
            <DialogTitle>{reportTitle}</DialogTitle>
            <DialogDescription>
              {review.group.display_name} · generated workflow evidence and recommended actions
            </DialogDescription>
          </DialogHeader>
          {reportHtml ? (
            <iframe
              className="semantic-report-frame"
              title={`${reportTitle} for ${review.group.display_name}`}
              srcDoc={reportHtml}
              sandbox=""
            />
          ) : (
            <EmptyMessage title="Report unavailable" description="This workflow run did not produce the HTML report." />
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => setOpenReport(null)}>
              Close
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

function LoadingState() {
  return (
    <div className="loading-grid" aria-label="Loading migration review">
      <div className="summary-band">
        {['assets', 'groups', 'mapped', 'quarantined'].map((key) => (
          <Skeleton key={key} className="h-28" />
        ))}
      </div>
      <div className="grid gap-6 xl:grid-cols-2">
        <Skeleton className="h-[32rem]" />
        <Skeleton className="h-[32rem]" />
      </div>
    </div>
  );
}

function DetailLoadingState() {
  return (
    <Card>
      <CardContent className="space-y-4 pt-6" aria-label="Loading semantic group">
        <Skeleton className="h-8 w-48" />
        <Skeleton className="h-24" />
        <Skeleton className="h-48" />
      </CardContent>
    </Card>
  );
}

function EmptyMessage({ title, description }: { title: string; description: string }) {
  return (
    <Empty>
      <EmptyHeader>
        <EmptyTitle>{title}</EmptyTitle>
        <EmptyDescription>{description}</EmptyDescription>
      </EmptyHeader>
    </Empty>
  );
}

function InfoTooltip({ label, content }: { label: string; content: string }) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <button className="info-tooltip" type="button" aria-label={`Explain ${label}`}>
          <CircleHelp className="size-4" aria-hidden="true" />
        </button>
      </TooltipTrigger>
      <TooltipContent className="tooltip-content">{content}</TooltipContent>
    </Tooltip>
  );
}
