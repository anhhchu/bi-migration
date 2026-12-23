/**
 * Step 2 "Check and approve": the groups, each datasource's Databricks tables, the questions only a person can
 * answer, and the approve bar. A datasource can move to another group or its own, and a group can be renamed. The
 * server builds the view (server/table-choices.ts); each answer is saved at once and the view comes back updated.
 * Columns are never mapped here: Genie Code decides them when it builds the Metric View.
 */
import { useEffect, useMemo, useRef, useState } from 'react';
import { Button } from '@databricks/appkit-ui/react';
import { AlertCircle, CheckCircle2, CircleMinus, CircleX, ExternalLink, Play } from 'lucide-react';
import { sqlOrigin } from './lib/custom-sql';
import { usePersistentState } from './lib/persistent-state';
import { shortReason } from './lib/short-reason';
import { useJson } from './lib/use-json';
import { SqlBlock } from './SqlBlock';

export type TableEvidence = {
  table: string;
  how?: string;
  columns?: number;
  found_columns?: string[];
  paired_columns?: Record<string, string>;
  tableau_table?: string;
  custom_sql?: { relation?: string | null; case?: string | null; through_temp_table?: boolean | null };
  table_type?: string | null;
  versioned?: { current_rows?: string } | null;
  key?: string[];
};
export type CustomSql = { relation?: string | null; dialect?: string | null; sql: string; reason?: string };
export type ChoiceState = 'ready' | 'confirm' | 'missing' | 'left_out' | 'unplaced';
export type DatasourceChoice = {
  datasourceId: string;
  name: string;
  file: string;
  outcome: 'given' | 'found' | 'needs_choice' | 'not_found';
  reason: string;
  columnCount: number;
  coveredCount: number;
  columnNames: string[];
  // The name people gave a column in Tableau, by column name, where it differs.
  columnCaptions: Record<string, string>;
  proposed: TableEvidence[];
  candidates: TableEvidence[];
  fromMapping: boolean;
  decision: { tables?: string[]; left_out?: boolean; decided_by?: string; decided_at?: string } | null;
  tables: string[];
  state: ChoiceState;
  moved: boolean;
  proposedGroup: string | null;
  placeReason?: string;
  suggestedGroup?: string;
  customSql: CustomSql[];
  initialSql: string[];
  otherWorkspace: string[];
  sourceTables: string[];
};
export type GroupChoices = {
  groupId: string;
  displayName: string;
  proposedName: string | null;
  isNew: boolean;
  datasources: DatasourceChoice[];
  helperCount: number;
  open: number;
  tableCount: number;
  leftOut: number;
  built: boolean;
  confidence: number | null;
  rationale: string | null;
  toCheck: boolean;
  // Why one Metric View can't serve the group as it is, or null.
  rowsCheck: string | null;
};
export type TableChoicesView = {
  available: boolean;
  // Approved before: the groups left out then stay open, to be built later.
  approved: boolean;
  editable: boolean;
  groups: GroupChoices[];
  unplaced: DatasourceChoice[];
  notMigrated: DatasourceChoice[];
  summary: { ready: number; confirm: number; missing: number; leftOut: number; unplaced: number; toCheck: number };
  done: { builtGroups: number; builtDatasources: number; leftOut: number; toBuild: number };
  open: number;
  settled: boolean;
  buildable: number;
  searchedSchemas: string[];
};
export type StartedBuild = {
  groupId: string;
  displayName: string;
  runId?: number;
  runUrl?: string | null;
  error?: string;
};
export type TableChoiceInput = {
  datasourceId?: string;
  groupId?: string;
  tables?: string[];
  leftOut?: true;
  reset?: true;
  moveTo?: string;
  newGroup?: string;
  resetPlacement?: true;
  rename?: string;
};
/** A group a datasource can move to: not built yet. */
type GroupOption = { groupId: string; displayName: string };

/**
 * A build started after the first approval, until its migration run records the approval (then step 2 shows its
 * groups as built). Kept in the browser, so Approve and build stays disabled across a reload until then.
 */
type PendingBuild = { runId: number; runUrl: string | null; groups: string[]; startedAt: string };
const isPendingBuild = (value: unknown): value is PendingBuild | null =>
  value === null ||
  (typeof value === 'object' &&
    typeof (value as PendingBuild).runId === 'number' &&
    Array.isArray((value as PendingBuild).groups));
// How often step 2 asks whether the run recorded its approval.
const PENDING_CHECK_MS = 10_000;

function JobRunLink({ href }: { href: string | null }) {
  return href ? (
    <a className="job-run-link" href={href} target="_blank" rel="noreferrer">
      View Job run <ExternalLink aria-hidden="true" />
    </a>
  ) : null;
}

const SHOWN_ROWS = 6;
const SHOWN_CHIPS = 3;

/** A table as people read it: schema.table, with the full name on hover. */
const shortName = (table: string) => table.split('.').slice(1).join('.');
const plural = (count: number, one: string, many = `${one}s`) => `${count} ${count === 1 ? one : many}`;

function TableChip({ table, evidence }: { table: string; evidence?: TableEvidence }) {
  const notes = [
    evidence?.versioned?.current_rows ? `versioned · current rows: ${evidence.versioned.current_rows}` : null,
    evidence?.key?.length ? `key: ${evidence.key.join(', ')}` : null,
  ].filter(Boolean);
  const origin = sqlOrigin(evidence);
  return (
    <span className="table-chip" title={[table, origin, ...notes].filter(Boolean).join('\n')}>
      {shortName(table)}
      {notes.length ? <small>{notes.join(' · ')}</small> : null}
    </span>
  );
}

function StatePill({ state }: { state: ChoiceState }) {
  if (state === 'ready')
    return (
      <span className="choice-pill choice-pill--ready">
        <CheckCircle2 aria-hidden="true" /> Ready
      </span>
    );
  if (state === 'confirm')
    return (
      <span className="choice-pill choice-pill--todo">
        <AlertCircle aria-hidden="true" /> Confirm
      </span>
    );
  if (state === 'missing')
    return (
      <span className="choice-pill choice-pill--no">
        <CircleX aria-hidden="true" /> No table
      </span>
    );
  if (state === 'unplaced')
    return (
      <span className="choice-pill choice-pill--todo">
        <AlertCircle aria-hidden="true" /> Not in a group
      </span>
    );
  return <span className="choice-pill">Left out</span>;
}

/** Column names in a sentence, each set apart from the words around it. */
function ColumnNames({
  columns,
  captions = {},
  missing = false,
}: {
  columns: string[];
  captions?: Record<string, string>;
  missing?: boolean;
}) {
  return (
    <>
      {columns.map((column, index) => (
        <span key={column}>
          {index ? ', ' : ''}
          <code className={missing ? 'column-name column-name--missing' : 'column-name'}>{column}</code>
          <ColumnCaption caption={captions[column]} />
        </span>
      ))}
    </>
  );
}

/** The name people gave the column in Tableau, beside its column name, when they gave one. */
function ColumnCaption({ caption }: { caption?: string }) {
  return caption ? <span className="column-caption"> ({caption})</span> : null;
}

/**
 * Which of the datasource's Tableau columns each of its tables has, by name, and which none of them has. Column
 * names only find tables; Genie Code pairs every column when it builds the Metric View.
 */
function ColumnsDetail({ item, evidence }: { item: DatasourceChoice; evidence: Map<string, TableEvidence> }) {
  const found = new Set<string>();
  const unknown: string[] = [];
  for (const table of item.tables) {
    const columns = evidence.get(table)?.found_columns;
    if (columns) columns.forEach((column) => found.add(column));
    else unknown.push(table);
  }
  const missing = item.columnNames.filter((column) => !found.has(column));
  return (
    <div className="columns-detail">
      {item.tables.map((table) => {
        const columns = evidence.get(table)?.found_columns;
        // Renamed columns your table list pairs are shown with the Databricks column they read.
        const paired = evidence.get(table)?.paired_columns ?? {};
        const origin = sqlOrigin(evidence.get(table));
        return (
          <p key={table}>
            <strong title={table}>{shortName(table)}</strong>
            {origin ? ` (${origin})` : ''}{' '}
            {columns ? (
              columns.length ? (
                <>
                  has{' '}
                  {columns.map((column, index) => (
                    <span key={column}>
                      {index ? ', ' : ''}
                      <code className="column-name">{column}</code>
                      <ColumnCaption caption={item.columnCaptions[column]} />
                      {paired[column] ? (
                        <>
                          {' '}
                          (as <code className="column-name">{paired[column]}</code>, from your list)
                        </>
                      ) : null}
                    </span>
                  ))}
                </>
              ) : (
                'has none of its columns by name'
              )
            ) : (
              'was added by you: its columns are paired when the Metric View is built'
            )}
          </p>
        );
      })}
      {/* Runs proposed before step 2 listed every column have only the tables' columns above. */}
      {item.columnNames.length ? (
        missing.length ? (
          <p>
            <strong>No Databricks column with the same name ({missing.length}):</strong>{' '}
            <ColumnNames columns={missing} captions={item.columnCaptions} missing />. Genie Code matches them when it
            builds the Metric View. To choose the column yourself, add a line to your table list, for example{' '}
            <code className="column-name">
              {missing[0]}: {item.tables[0] ?? 'catalog.schema.table'}.&lt;column&gt;
            </code>
            .
          </p>
        ) : (
          <p>
            <strong>Every column was found by name.</strong>
          </p>
        )
      ) : null}
    </div>
  );
}

/**
 * Each custom SQL relation as it reads in Tableau's Custom SQL dialog, read-only, and the Initial SQL that builds the
 * temp tables it reads.
 */
function CustomSqlDetail({ item }: { item: DatasourceChoice }) {
  return (
    <div className="custom-sql-detail">
      {item.customSql.map((sql) => (
        <div key={`${sql.relation ?? ''}\n${sql.sql}`}>
          <SqlBlock sql={sql.sql} label={sql.relation || 'Custom SQL'} />
          {sql.reason ? <p>Its tables could not be read: {sql.reason}.</p> : null}
        </div>
      ))}
      {item.initialSql.map((sql) => (
        <SqlBlock key={sql} sql={sql} label="Initial SQL: builds the temp tables the custom SQL reads" />
      ))}
    </div>
  );
}

const NEW_GROUP = '__new__';

/**
 * "Which group does … belong to?": the groups not built yet, or a new group with a name. The suggested group is
 * preselected when Genie Code meant one; a new group is named after the datasource unless Genie Code named it.
 */
function GroupPlacement({
  item,
  groups,
  saving,
  action,
  onChoose,
  onCancel,
}: {
  item: DatasourceChoice;
  groups: GroupOption[];
  saving: boolean;
  action: string;
  onChoose: (input: TableChoiceInput) => Promise<boolean>;
  onCancel?: () => void;
}) {
  const suggested = groups.find((group) => group.displayName.toLowerCase() === item.suggestedGroup?.toLowerCase());
  const [target, setTarget] = useState(suggested?.groupId ?? '');
  const [name, setName] = useState(item.suggestedGroup && !suggested ? item.suggestedGroup : item.name);
  const creating = target === NEW_GROUP;
  const ready = creating ? name.trim().length >= 3 : Boolean(target);
  return (
    <div className="group-placement">
      <label>
        Group
        <select value={target} disabled={saving} onChange={(event) => setTarget(event.target.value)}>
          <option value="">Choose a group</option>
          {groups.map((group) => (
            <option key={group.groupId} value={group.groupId}>
              {group.displayName}
              {group.groupId === suggested?.groupId ? ' (suggested)' : ''}
            </option>
          ))}
          <option value={NEW_GROUP}>A new group…</option>
        </select>
      </label>
      {creating ? (
        <label>
          Name of the new group
          <input value={name} maxLength={60} disabled={saving} onChange={(event) => setName(event.target.value)} />
        </label>
      ) : null}
      <div className="table-question__actions">
        <Button
          size="sm"
          disabled={saving || !ready}
          onClick={() =>
            void onChoose(
              creating
                ? { datasourceId: item.datasourceId, newGroup: name.trim() }
                : { datasourceId: item.datasourceId, moveTo: target }
            ).then((ok) => ok && onCancel?.())
          }
        >
          {saving ? 'Saving…' : creating ? 'Make the group' : action}
        </Button>
        {onCancel ? (
          <Button size="sm" variant="ghost" onClick={onCancel}>
            Cancel
          </Button>
        ) : null}
      </div>
      <p className="table-question__next">
        Each group becomes one Metric View, named after the group. Its tables are checked next.
      </p>
    </div>
  );
}

/** A datasource the proposal could not place: one question, a group or a new one, or leave it out. */
function UnplacedCard({
  item,
  groups,
  editable,
  saving,
  onChoose,
}: {
  item: DatasourceChoice;
  groups: GroupOption[];
  editable: boolean;
  saving: boolean;
  onChoose: (input: TableChoiceInput) => Promise<boolean>;
}) {
  if (item.state === 'left_out')
    return (
      <div className="choice-row choice-row--left_out">
        <div className="choice-row__line">
          <div className="choice-row__side">
            <strong>{item.name}</strong>
            {item.file ? <small>{item.file}</small> : null}
          </div>
          <span className="choice-pill">Left out</span>
          {editable ? (
            <button
              type="button"
              className="table-question__link"
              disabled={saving}
              onClick={() => void onChoose({ datasourceId: item.datasourceId, reset: true })}
            >
              Undo
            </button>
          ) : null}
        </div>
      </div>
    );
  return (
    <section className="choice-group choice-group--open choice-place">
      <div className="table-question">
        <h4>Which group does {item.name} belong to?</h4>
        <p>
          {[item.file, item.placeReason].filter(Boolean).join(' · ')} Put it in a group to migrate it, or leave it out
          when it only helps the dashboard (a menu or notes).
        </p>
        {editable ? (
          <>
            <GroupPlacement item={item} groups={groups} saving={saving} action="Put it here" onChoose={onChoose} />
            <div className="table-question__actions">
              <Button
                size="sm"
                variant="outline"
                disabled={saving}
                onClick={() => void onChoose({ datasourceId: item.datasourceId, leftOut: true })}
              >
                Leave {item.name} out
              </Button>
            </div>
          </>
        ) : null}
      </div>
    </section>
  );
}

/** Catalog, then schema, then table, as the signed-in user can see them; opens on the table list's schema. */
function TablePicker({
  defaultSchema,
  candidates,
  onPick,
  onCancel,
}: {
  defaultSchema: string | undefined;
  candidates: TableEvidence[];
  onPick: (table: string) => void;
  onCancel: () => void;
}) {
  const [catalog, setCatalog] = useState(defaultSchema?.split('.')[0] ?? '');
  const [schema, setSchema] = useState(defaultSchema?.split('.')[1] ?? '');
  const [table, setTable] = useState('');
  const catalogs = useJson<{ catalogs: Array<{ name: string }> }>('/api/databricks/catalogs');
  const schemas = useJson<{ schemas: Array<{ name: string }> }>(
    catalog ? `/api/databricks/schemas?catalog=${encodeURIComponent(catalog)}` : null
  );
  const tables = useJson<{ tables: Array<{ fullName: string; name: string; tableType: string }> }>(
    catalog && schema
      ? `/api/databricks/targets?catalog=${encodeURIComponent(catalog)}&schema=${encodeURIComponent(schema)}`
      : null
  );
  // The datasource's best-covering tables first, with their column counts; then the rest by name.
  const counts = new Map(candidates.map((item) => [item.table.toLowerCase(), item.columns ?? 0]));
  const choices = (tables.data?.tables ?? [])
    .filter((item) => item.tableType !== 'METRIC_VIEW')
    .sort(
      (left, right) =>
        (counts.get(right.fullName.toLowerCase()) ?? -1) - (counts.get(left.fullName.toLowerCase()) ?? -1) ||
        left.name.localeCompare(right.name)
    );
  return (
    <div className="table-picker">
      <label>
        Catalog
        <select
          value={catalog}
          onChange={(event) => {
            setCatalog(event.target.value);
            setSchema('');
            setTable('');
          }}
        >
          <option value="">Choose a catalog</option>
          {catalog && !catalogs.data?.catalogs.some((item) => item.name === catalog) ? (
            <option value={catalog}>{catalog}</option>
          ) : null}
          {(catalogs.data?.catalogs ?? []).map((item) => (
            <option key={item.name} value={item.name}>
              {item.name}
            </option>
          ))}
        </select>
      </label>
      <label>
        Schema
        <select
          value={schema}
          disabled={!catalog}
          onChange={(event) => {
            setSchema(event.target.value);
            setTable('');
          }}
        >
          <option value="">Choose a schema</option>
          {schema && !schemas.data?.schemas.some((item) => item.name === schema) ? (
            <option value={schema}>{schema}</option>
          ) : null}
          {(schemas.data?.schemas ?? []).map((item) => (
            <option key={item.name} value={item.name}>
              {item.name}
            </option>
          ))}
        </select>
      </label>
      <label>
        Table
        <select value={table} disabled={!schema || tables.loading} onChange={(event) => setTable(event.target.value)}>
          <option value="">{tables.loading ? 'Loading…' : 'Choose a table'}</option>
          {choices.map((item) => {
            const count = counts.get(item.fullName.toLowerCase());
            return (
              <option key={item.fullName} value={item.fullName}>
                {item.name}
                {count !== undefined ? ` · ${plural(count, 'column')} found` : ''}
                {item.tableType === 'VIEW' ? ' (view)' : ''}
              </option>
            );
          })}
        </select>
      </label>
      {catalogs.error || schemas.error || tables.error ? (
        <small className="action-decision__error">{catalogs.error ?? schemas.error ?? tables.error}</small>
      ) : null}
      <div className="table-picker__actions">
        <Button size="sm" disabled={!table} onClick={() => onPick(table)}>
          Add this table
        </Button>
        <Button size="sm" variant="ghost" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </div>
  );
}

/** "Which Databricks tables hold the data of …?": the candidates as a ticked list, Add a table…, Leave it out. */
function TableQuestion({
  item,
  searchedSchemas,
  saving,
  onChoose,
  onClose,
}: {
  item: DatasourceChoice;
  searchedSchemas: string[];
  saving: boolean;
  onChoose: (input: TableChoiceInput) => Promise<boolean>;
  onClose?: () => void;
}) {
  const proposed = new Set(item.proposed.map((table) => table.table));
  const [ticked, setTicked] = useState<string[]>(item.tables);
  const [added, setAdded] = useState<string[]>([]);
  const [picking, setPicking] = useState(false);
  const [showAll, setShowAll] = useState(false);
  const [columnsOf, setColumnsOf] = useState<string | null>(null);
  const options = useMemo(() => {
    const seen = new Set<string>();
    const list: TableEvidence[] = [];
    for (const table of [...item.proposed, ...item.candidates, ...added.map((name) => ({ table: name }))]) {
      if (seen.has(table.table)) continue;
      seen.add(table.table);
      list.push(table);
    }
    return list;
  }, [item.proposed, item.candidates, added]);
  const visible = showAll ? options : options.slice(0, 4);
  const defaultSchema =
    (item.proposed[0]?.table ?? item.candidates[0]?.table)?.split('.').slice(0, 2).join('.') ?? searchedSchemas[0];
  const question =
    item.state === 'missing'
      ? `No listed table has ${item.name}'s columns. Which tables hold its data?`
      : `Which Databricks tables hold the data of ${item.name}?`;
  const toggle = (table: string) =>
    setTicked((current) => (current.includes(table) ? current.filter((name) => name !== table) : [...current, table]));
  return (
    <div className="table-question">
      <h4>{question}</h4>
      {item.state === 'confirm' ? (
        <p>
          Several listed tables have these columns, for example a copy of the Tableau extract, an archive, or a test
          copy. Tick the tables your team maintains as the source of this data.
        </p>
      ) : item.reason && item.state !== 'ready' ? (
        <p>{item.reason}</p>
      ) : null}
      {options.length ? (
        <div className="table-question__choices">
          {visible.map((table) => {
            const share = item.columnCount ? Math.round(((table.columns ?? 0) / item.columnCount) * 100) : 0;
            return (
              <label
                key={table.table}
                className={ticked.includes(table.table) ? 'table-choice table-choice--picked' : 'table-choice'}
              >
                <input type="checkbox" checked={ticked.includes(table.table)} onChange={() => toggle(table.table)} />
                <span className="table-choice__name">
                  <strong title={table.table}>{shortName(table.table)}</strong>
                  {table.columns !== undefined ? (
                    <small>
                      <span className="table-choice__bar" aria-hidden="true">
                        <i style={{ width: `${Math.min(100, share)}%` }} />
                      </span>
                      {table.columns} of {item.columnCount} columns
                      {sqlOrigin(table) ? ` · ${sqlOrigin(table)}` : ''}
                      {table.table_type === 'VIEW' ? ' · a view' : ''}
                      {table.versioned?.current_rows
                        ? ` · versioned (current rows: ${table.versioned.current_rows})`
                        : ''}
                    </small>
                  ) : (
                    <small>Added by you</small>
                  )}
                </span>
                {proposed.has(table.table) ? <span className="table-choice__tag">Suggested</span> : null}
                {table.found_columns?.length ? (
                  <button
                    type="button"
                    className="table-question__link"
                    onClick={(event) => {
                      event.preventDefault();
                      setColumnsOf(columnsOf === table.table ? null : table.table);
                    }}
                  >
                    {columnsOf === table.table ? 'Hide columns' : 'Columns'}
                  </button>
                ) : null}
                {columnsOf === table.table ? (
                  <span className="table-choice__columns">{table.found_columns?.join(', ')}</span>
                ) : null}
              </label>
            );
          })}
          {options.length > visible.length ? (
            <button type="button" className="table-question__link" onClick={() => setShowAll(true)}>
              Show {options.length - visible.length} more
            </button>
          ) : null}
        </div>
      ) : null}
      {picking ? (
        <TablePicker
          defaultSchema={defaultSchema}
          candidates={item.candidates}
          onCancel={() => setPicking(false)}
          onPick={(table) => {
            setAdded((current) => (current.includes(table) ? current : [...current, table]));
            setTicked((current) => (current.includes(table) ? current : [...current, table]));
            setPicking(false);
            setShowAll(true);
          }}
        />
      ) : (
        <button type="button" className="table-question__link" onClick={() => setPicking(true)}>
          Add a table…
        </button>
      )}
      <p className="table-question__next">
        Genie Code builds the Metric View from these tables. It decides the columns, joins, and grain, and the number
        check compares the results with Tableau.
      </p>
      <div className="table-question__actions">
        <Button
          size="sm"
          disabled={saving || !ticked.length}
          onClick={() =>
            void onChoose({ datasourceId: item.datasourceId, tables: ticked }).then((ok) => ok && onClose?.())
          }
        >
          {saving ? 'Saving…' : ticked.length ? `Use ${plural(ticked.length, 'table')}` : 'Tick a table'}
        </Button>
        <Button
          size="sm"
          variant="outline"
          disabled={saving}
          onClick={() =>
            void onChoose({ datasourceId: item.datasourceId, leftOut: true }).then((ok) => ok && onClose?.())
          }
        >
          Leave {item.name} out
        </Button>
        {onClose ? (
          <Button size="sm" variant="ghost" onClick={onClose}>
            Cancel
          </Button>
        ) : null}
      </div>
    </div>
  );
}

function DatasourceRow({
  item,
  editable,
  searchedSchemas,
  saving,
  onChoose,
  otherGroups,
}: {
  item: DatasourceChoice;
  editable: boolean;
  searchedSchemas: string[];
  saving: boolean;
  onChoose: (input: TableChoiceInput) => Promise<boolean>;
  // The groups not built yet that it can move to.
  otherGroups: GroupOption[];
}) {
  const [changing, setChanging] = useState(false);
  const [moving, setMoving] = useState(false);
  const [showColumns, setShowColumns] = useState(false);
  const [showSql, setShowSql] = useState(false);
  const open = editable && (item.state === 'confirm' || item.state === 'missing');
  const evidence = new Map(
    [...item.candidates, ...item.proposed].map((table) => [
      table.table,
      {
        ...table,
        found_columns: table.found_columns ?? item.proposed.find((p) => p.table === table.table)?.found_columns,
      },
    ])
  );
  const chips = item.tables.slice(0, SHOWN_CHIPS);
  const foundCount = new Set(item.tables.flatMap((table) => evidence.get(table)?.found_columns ?? [])).size;
  return (
    <div className={`choice-row choice-row--${item.state}`}>
      <div className="choice-row__line">
        <div className="choice-row__side">
          <strong>{item.name}</strong>
          {item.file ? <small>{item.file}</small> : null}
        </div>
        <span className="choice-row__arrow" aria-hidden="true">
          →
        </span>
        <div className="choice-row__chips">
          {item.state === 'left_out' ? <span className="table-chip table-chip--muted">Not migrated</span> : null}
          {item.state !== 'left_out' && !item.tables.length && item.fromMapping ? (
            <span className="table-chip">From your table mapping</span>
          ) : null}
          {item.state === 'missing' ? (
            <span className="table-chip table-chip--muted">No listed table has its columns</span>
          ) : null}
          {item.state === 'confirm' ? (
            <span className="table-chip table-chip--muted">Several tables look alike</span>
          ) : null}
          {item.state !== 'confirm'
            ? chips.map((table) => <TableChip key={table} table={table} evidence={evidence.get(table)} />)
            : null}
          {item.state !== 'confirm' && item.tables.length > SHOWN_CHIPS ? (
            <span className="table-chip table-chip--muted">+{item.tables.length - SHOWN_CHIPS} more</span>
          ) : null}
        </div>
        <StatePill state={item.state} />
        {item.columnCount && item.tables.length ? (
          <button
            type="button"
            className="table-question__link"
            aria-expanded={showColumns}
            onClick={() => setShowColumns(!showColumns)}
          >
            {foundCount} of {item.columnCount} columns found
          </button>
        ) : null}
        {item.customSql.length ? (
          <button
            type="button"
            className="table-question__link"
            aria-expanded={showSql}
            onClick={() => setShowSql(!showSql)}
          >
            {showSql ? 'Hide the custom SQL' : 'Show the custom SQL'}
          </button>
        ) : null}
        {editable && !changing && !moving ? (
          <span className="choice-row__actions">
            {item.moved ? (
              <>
                <small>{item.proposedGroup ? `Moved here from ${item.proposedGroup}` : 'Placed here by you'}</small>
                <button
                  type="button"
                  className="table-question__link"
                  disabled={saving}
                  onClick={() => void onChoose({ datasourceId: item.datasourceId, resetPlacement: true })}
                >
                  Undo
                </button>
              </>
            ) : null}
            {!open && item.decision ? (
              <>
                <small>Tables changed by you</small>
                <button
                  type="button"
                  className="table-question__link"
                  disabled={saving}
                  onClick={() => void onChoose({ datasourceId: item.datasourceId, reset: true })}
                >
                  Undo
                </button>
              </>
            ) : null}
            {!open && (!item.fromMapping || item.tables.length) ? (
              <button type="button" className="table-question__link" onClick={() => setChanging(true)}>
                Change its tables
              </button>
            ) : null}
            <button type="button" className="table-question__link" onClick={() => setMoving(true)}>
              Move to another group
            </button>
          </span>
        ) : null}
      </div>
      {item.otherWorkspace.length && item.state !== 'left_out' ? (
        <p className="choice-row__note">
          <AlertCircle aria-hidden="true" /> The custom SQL read these tables in another workspace (
          {item.otherWorkspace.join(', ')}). The same name here may hold different data.
        </p>
      ) : null}
      {showColumns ? <ColumnsDetail item={item} evidence={evidence} /> : null}
      {showSql ? <CustomSqlDetail item={item} /> : null}
      {moving ? (
        <div className="table-question">
          <h4>Which group does {item.name} belong to?</h4>
          <GroupPlacement
            item={item}
            groups={otherGroups}
            saving={saving}
            action="Move it"
            onChoose={onChoose}
            onCancel={() => setMoving(false)}
          />
        </div>
      ) : null}
      {(open || changing) && !moving ? (
        <TableQuestion
          item={item}
          searchedSchemas={searchedSchemas}
          saving={saving}
          onChoose={onChoose}
          onClose={changing ? () => setChanging(false) : undefined}
        />
      ) : null}
    </div>
  );
}

/** Rename a group: its name also names its folder and its Metric View. */
function RenameGroup({
  group,
  saving,
  onChoose,
  onClose,
}: {
  group: GroupChoices;
  saving: boolean;
  onChoose: (input: TableChoiceInput) => Promise<boolean>;
  onClose: () => void;
}) {
  const [name, setName] = useState(group.displayName);
  const trimmed = name.trim();
  return (
    <form
      className="group-rename"
      onSubmit={(event) => {
        event.preventDefault();
        if (trimmed.length >= 3 && trimmed !== group.displayName)
          void onChoose({ groupId: group.groupId, rename: trimmed }).then((ok) => ok && onClose());
      }}
    >
      <label>
        Group name
        <input
          value={name}
          maxLength={60}
          autoFocus
          disabled={saving}
          onChange={(event) => setName(event.target.value)}
        />
      </label>
      <Button size="sm" type="submit" disabled={saving || trimmed.length < 3 || trimmed === group.displayName}>
        {saving ? 'Saving…' : 'Rename'}
      </Button>
      <Button size="sm" type="button" variant="ghost" onClick={onClose}>
        Cancel
      </Button>
      <small>The Metric View is named after the group.</small>
    </form>
  );
}

/** How sure Genie Code was that the datasources belong together; orange when a person should check the group. */
function SurePill({ group }: { group: GroupChoices }) {
  if (group.confidence === null) return null;
  const percent = Math.round(group.confidence * 100);
  return group.toCheck ? (
    <span
      className="choice-pill choice-pill--check"
      title={
        group.rowsCheck
          ? "One Metric View can't serve this group as it is: check its datasources"
          : 'Genie Code was less sure of this group: check its datasources'
      }
    >
      <AlertCircle aria-hidden="true" /> {percent}% sure · check
    </span>
  ) : (
    <span className="choice-pill" title="How sure Genie Code was that these datasources belong together">
      {percent}% sure
    </span>
  );
}

/** Genie Code's reason for the group: one short sentence, the whole of it on request. */
function GroupReason({ group }: { group: GroupChoices }) {
  const [open, setOpen] = useState(false);
  const reason = group.rationale ?? '';
  const { short, cut } = shortReason(reason);
  return (
    <p className="choice-group__reason">
      {group.rowsCheck ? (
        <strong className="choice-group__rows-check">
          {group.rowsCheck} (Move to another group){reason ? ' ' : ''}
        </strong>
      ) : group.toCheck ? (
        'Genie Code was less sure of this group: move any datasource that belongs elsewhere (Move to another group). '
      ) : (
        ''
      )}
      {reason ? <>Why together: {open ? reason.trim() : short}</> : null}
      {cut ? (
        <>
          {' '}
          <button type="button" className="table-question__link" onClick={() => setOpen(!open)}>
            {open ? 'Less' : 'More'}
          </button>
        </>
      ) : null}
    </p>
  );
}

function GroupCard({
  group,
  editable,
  searchedSchemas,
  saving,
  onChoose,
  groupOptions,
}: {
  group: GroupChoices;
  editable: boolean;
  searchedSchemas: string[];
  saving: boolean;
  onChoose: (input: TableChoiceInput) => Promise<boolean>;
  groupOptions: GroupOption[];
}) {
  const [expanded, setExpanded] = useState(group.open > 0 || (group.toCheck && !group.built));
  const [showAll, setShowAll] = useState(false);
  const [renaming, setRenaming] = useState(false);
  const renamed = group.proposedName !== null && group.proposedName !== group.displayName;
  const openRows = group.datasources.filter((item) => item.state === 'confirm' || item.state === 'missing');
  const allLeftOut = group.datasources.length > 0 && group.leftOut === group.datasources.length;
  const open = editable && !group.built;
  const otherRows = group.datasources.filter((item) => item.state !== 'confirm' && item.state !== 'missing');
  const shownOther = showAll ? otherRows : otherRows.slice(0, Math.max(0, SHOWN_ROWS - openRows.length));
  return (
    <section
      className={['choice-group', group.open ? 'choice-group--open' : '', group.toCheck ? 'choice-group--check' : '']
        .filter(Boolean)
        .join(' ')}
    >
      <div className="choice-group__bar">
        <button
          type="button"
          className="choice-group__head"
          onClick={() => setExpanded(!expanded)}
          aria-expanded={expanded}
        >
          <span className="choice-group__chev" aria-hidden="true">
            {expanded ? '▾' : '▸'}
          </span>
          <h3>{group.displayName}</h3>
          {group.built ? (
            // Built already (locked): green, apart from Ready (blue: can be built now).
            <span className="choice-pill choice-pill--ok">
              <CheckCircle2 aria-hidden="true" /> Approved · built
            </span>
          ) : allLeftOut ? (
            <span className="choice-pill">Left out · not built</span>
          ) : group.open ? (
            <span className="choice-pill choice-pill--todo">
              <AlertCircle aria-hidden="true" /> {group.open} to answer
            </span>
          ) : (
            <span className="choice-pill choice-pill--ready">
              <CheckCircle2 aria-hidden="true" /> Ready
            </span>
          )}
          <SurePill group={group} />
          <small>
            {plural(group.datasources.length, 'datasource')} · {plural(group.tableCount, 'table')}
            {group.helperCount ? ` · ${plural(group.helperCount, 'display helper')}` : ''}
          </small>
        </button>
        {open ? (
          <span className="choice-group__actions">
            {group.isNew ? <small>New group</small> : null}
            {renamed ? (
              <>
                <small>Renamed from {group.proposedName}</small>
                <button
                  type="button"
                  className="table-question__link"
                  disabled={saving}
                  onClick={() => void onChoose({ groupId: group.groupId, rename: group.proposedName ?? '' })}
                >
                  Undo
                </button>
              </>
            ) : null}
            <button type="button" className="table-question__link" onClick={() => setRenaming(true)}>
              Rename
            </button>
            {group.leftOut ? (
              <button
                type="button"
                className="table-question__link"
                disabled={saving}
                onClick={() => void onChoose({ groupId: group.groupId, reset: true })}
              >
                Bring this group back
              </button>
            ) : null}
            {!allLeftOut ? (
              <button
                type="button"
                className="table-question__link"
                disabled={saving}
                onClick={() => void onChoose({ groupId: group.groupId, leftOut: true })}
              >
                Leave this group out
              </button>
            ) : null}
          </span>
        ) : null}
      </div>
      {renaming && open ? (
        <RenameGroup group={group} saving={saving} onChoose={onChoose} onClose={() => setRenaming(false)} />
      ) : null}
      {expanded ? (
        <div className="choice-group__rows">
          {group.rationale || group.rowsCheck ? <GroupReason group={group} /> : null}
          {[...openRows, ...shownOther].map((item) => (
            <DatasourceRow
              key={item.datasourceId}
              item={item}
              editable={open}
              searchedSchemas={searchedSchemas}
              saving={saving}
              onChoose={onChoose}
              otherGroups={groupOptions.filter((option) => option.groupId !== group.groupId)}
            />
          ))}
          {otherRows.length > shownOther.length ? (
            <button type="button" className="choice-group__more" onClick={() => setShowAll(true)}>
              {plural(otherRows.length - shownOther.length, 'more datasource')} ready
            </button>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}

export function TableChoicesPanel({
  view,
  saving,
  error,
  onChoose,
  approving,
  onApprove,
  onBuildLater,
  onRefresh,
  runKey,
  approverName,
}: {
  view: TableChoicesView;
  saving: boolean;
  error: string | null;
  onChoose: (input: TableChoiceInput) => Promise<boolean>;
  approving: boolean;
  onApprove?: () => void;
  onBuildLater?: () => Promise<StartedBuild[]>;
  // Reads step 2 and the run list again, once a build's run recorded its approval.
  onRefresh?: () => Promise<void>;
  // The proposal: a build waiting for its run is remembered per proposal.
  runKey: string;
  approverName: string;
}) {
  const [showNotMigrated, setShowNotMigrated] = useState(false);
  const [placing, setPlacing] = useState<string | null>(null);
  const [later, setLater] = useState<{ running?: boolean; error?: string; runUrl?: string | null } | null>(null);
  const [pending, setPending] = usePersistentState<PendingBuild | null>(`build-later:${runKey}`, null, isPendingBuild);
  // The last build that started from here, to keep its link after its run recorded the approval.
  const [recent, setRecent] = useState<PendingBuild | null>(null);
  // The latest refresh, without restarting the check on every render.
  const refresh = useRef(onRefresh);
  useEffect(() => {
    refresh.current = onRefresh;
  });
  useEffect(() => {
    if (!pending) return;
    let stopped = false;
    const check = async () => {
      const response = await fetch(`/api/semantic-migrations/${pending.runId}`).catch(() => null);
      if (stopped || !response?.ok) return;
      const run = (await response.json()) as { approval?: string; approvalError?: string | null };
      if (stopped || run.approval === 'pending') return;
      setRecent(pending);
      setPending(null);
      setLater(
        run.approval === 'rejected'
          ? { error: run.approvalError ?? 'The build stopped before it started.', runUrl: pending.runUrl }
          : null
      );
      await refresh.current?.();
    };
    void check();
    const timer = window.setInterval(() => void check(), PENDING_CHECK_MS);
    return () => {
      stopped = true;
      window.clearInterval(timer);
    };
  }, [pending, setPending]);
  const datasourceCount = view.groups.reduce((total, group) => total + group.datasources.length, 0);
  const buildable = view.buildable;
  const leftOutGroups = view.groups.filter(
    (group) => !group.built && group.datasources.length > 0 && group.leftOut === group.datasources.length
  ).length;
  // A datasource moves only to a group not built yet.
  const groupOptions: GroupOption[] = view.groups
    .filter((group) => !group.built)
    .map((group) => ({ groupId: group.groupId, displayName: group.displayName }));
  const { done } = view;
  // After an approval: is there anything left to do here (a group to build, or a datasource to place)?
  const workLeft = done.toBuild > 0 || view.summary.unplaced > 0;
  const builtLine = `${plural(done.builtGroups, 'group is', 'groups are')} approved and built`;
  const lead = view.approved
    ? workLeft
      ? `${builtLine}. The others are not built yet: check their datasources and tables, and build them here.`
      : done.leftOut
        ? `${builtLine}. You left out the other ${plural(done.leftOut, 'datasource')}, so nothing is left to build here. Undo brings one back to build it.`
        : `${builtLine}. Nothing is left to build here: check each Metric View in step 3.`
    : view.open
      ? `We put ${plural(datasourceCount, 'Tableau datasource')} into ${plural(view.groups.length, 'group')} and found their tables. ${plural(view.open, 'question needs', 'questions need')} you; everything else is ready.`
      : `Every datasource has its group and tables. Approve to build ${plural(buildable, 'Metric View')}.`;
  return (
    <div className="table-choices">
      <div className="table-choices__intro">
        <h2>Check the tables</h2>
        <p>{lead} Each group becomes one Metric View.</p>
      </div>
      {view.approved ? (
        <div className="choice-tiles">
          <div className="choice-tile">
            <CheckCircle2 className="choice-tile__ok" aria-hidden="true" />
            <b>{done.builtGroups}</b> {done.builtGroups === 1 ? 'Metric View' : 'Metric Views'} built
          </div>
          <div className="choice-tile">
            <CheckCircle2 className="choice-tile__ok" aria-hidden="true" />
            <b>{done.builtDatasources}</b> {done.builtDatasources === 1 ? 'datasource' : 'datasources'} in them
          </div>
          {done.leftOut ? (
            <div className="choice-tile">
              <CircleMinus className="choice-tile__left-out" aria-hidden="true" />
              <b>{done.leftOut}</b> left out
            </div>
          ) : null}
        </div>
      ) : null}
      {!view.approved || workLeft ? (
        <div className="choice-tiles">
          <div className="choice-tile">
            <CheckCircle2 className="choice-tile__ok" aria-hidden="true" />
            <b>{view.summary.ready}</b> {view.summary.ready === 1 ? 'datasource' : 'datasources'} ready
          </div>
          <div className="choice-tile">
            <AlertCircle className="choice-tile__todo" aria-hidden="true" />
            <b>{view.summary.confirm}</b> {view.summary.confirm === 1 ? 'table' : 'tables'} to confirm
          </div>
          <div className="choice-tile">
            <CircleX className="choice-tile__no" aria-hidden="true" />
            <b>{view.summary.missing}</b> without a table
          </div>
          {view.summary.toCheck ? (
            <div className="choice-tile">
              <AlertCircle className="choice-tile__check" aria-hidden="true" />
              <b>{view.summary.toCheck}</b> {view.summary.toCheck === 1 ? 'group' : 'groups'} to check
            </div>
          ) : null}
          {view.summary.unplaced ? (
            <div className="choice-tile">
              <AlertCircle className="choice-tile__todo" aria-hidden="true" />
              <b>{view.summary.unplaced}</b> without a group
            </div>
          ) : null}
        </div>
      ) : null}
      {error ? <p className="action-decision__error">{error}</p> : null}
      {view.unplaced.map((item) => (
        <UnplacedCard
          key={item.datasourceId}
          item={item}
          groups={groupOptions}
          editable={view.editable}
          saving={saving}
          onChoose={onChoose}
        />
      ))}
      {view.groups.map((group) => (
        <GroupCard
          key={group.groupId}
          group={group}
          editable={view.editable}
          searchedSchemas={view.searchedSchemas}
          saving={saving}
          onChoose={onChoose}
          groupOptions={groupOptions}
        />
      ))}
      {view.notMigrated.length ? (
        <section className="choice-group">
          <button
            type="button"
            className="choice-group__head"
            onClick={() => setShowNotMigrated(!showNotMigrated)}
            aria-expanded={showNotMigrated}
          >
            <span className="choice-group__chev" aria-hidden="true">
              {showNotMigrated ? '▾' : '▸'}
            </span>
            <h3>Not migrated · {view.notMigrated.length}</h3>
            <small>Display helpers (menus, notes) only help a dashboard, so they are not in a group.</small>
          </button>
          {showNotMigrated ? (
            <div className="choice-group__rows">
              {view.notMigrated.map((item) => (
                <div key={item.datasourceId} className="choice-row">
                  <div className="choice-row__line">
                    <div className="choice-row__side">
                      <strong>{item.name}</strong>
                    </div>
                    <small>{item.proposedGroup ? `Helped ${item.proposedGroup}` : 'Not in a group.'}</small>
                    {view.editable && placing !== item.datasourceId ? (
                      <span className="choice-row__actions">
                        <button
                          type="button"
                          className="table-question__link"
                          onClick={() => setPlacing(item.datasourceId)}
                        >
                          Put it in a group
                        </button>
                      </span>
                    ) : null}
                  </div>
                  {placing === item.datasourceId ? (
                    <div className="table-question">
                      <h4>Which group does {item.name} belong to?</h4>
                      <GroupPlacement
                        item={item}
                        groups={groupOptions}
                        saving={saving}
                        action="Put it here"
                        onChoose={onChoose}
                        onCancel={() => setPlacing(null)}
                      />
                    </div>
                  ) : null}
                </div>
              ))}
            </div>
          ) : null}
        </section>
      ) : null}
      {view.approved && view.editable && onBuildLater ? (
        <div className="choice-approve">
          <p>
            <strong>
              {view.open
                ? `Answer ${plural(view.open, 'question')} to build`
                : buildable
                  ? `${plural(buildable, 'group')} to build`
                  : 'Bring a group back to build it'}
            </strong>
            <small>
              {pending ? (
                <span>
                  {pending.groups.join(', ')}: build starting, recording the approval…{' '}
                  <JobRunLink href={pending.runUrl} />
                </span>
              ) : later?.error ? (
                <span>
                  {later.error} <JobRunLink href={later.runUrl ?? null} />
                </span>
              ) : recent ? (
                <span>
                  {recent.groups.join(', ')}: approved and building. <JobRunLink href={recent.runUrl} />
                </span>
              ) : (
                `Recorded as ${approverName}. Each group is built on its own; groups built already are not touched.`
              )}
            </small>
          </p>
          <Button
            onClick={() => {
              setLater({ running: true });
              setRecent(null);
              onBuildLater()
                .then((started) => {
                  const runId = started.find((item) => item.runId)?.runId;
                  setLater(null);
                  if (runId)
                    setPending({
                      runId,
                      runUrl: started.find((item) => item.runUrl)?.runUrl ?? null,
                      groups: started.map((item) => item.displayName),
                      startedAt: new Date().toISOString(),
                    });
                })
                .catch((error: unknown) =>
                  setLater({ error: error instanceof Error ? error.message : 'The build did not start.' })
                );
            }}
            disabled={!view.settled || !buildable || saving || later?.running || Boolean(pending)}
          >
            <Play className="size-4" aria-hidden="true" />
            {later?.running || pending ? 'Starting…' : `Approve and build ${plural(buildable, 'Metric View')}`}
          </Button>
        </div>
      ) : null}
      {!view.approved && view.editable && onApprove ? (
        <div className="choice-approve">
          <div className="choice-approve__steps" aria-hidden="true">
            {view.groups.map((group) => (
              <i key={group.groupId} className={group.open ? undefined : 'done'} />
            ))}
          </div>
          <p>
            <strong>
              {view.open
                ? `Answer ${plural(view.open, 'question')} to approve`
                : `${plural(buildable, 'group')} to build${leftOutGroups ? ` · ${leftOutGroups} left out` : ''}`}
            </strong>
            <small>Approval is recorded as {approverName}. Approving builds one Metric View per group.</small>
          </p>
          <Button onClick={onApprove} disabled={!view.settled || approving || saving}>
            <Play className="size-4" aria-hidden="true" />
            {approving ? 'Starting…' : `Approve and build ${plural(buildable, 'Metric View')}`}
          </Button>
        </div>
      ) : null}
    </div>
  );
}
