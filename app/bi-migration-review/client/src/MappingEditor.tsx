import { useEffect, useState } from 'react';
import { Button, Card, CardContent, CardHeader, CardTitle } from '@databricks/appkit-ui/react';
import { ExternalLink, Wrench } from 'lucide-react';
import {
  columnMappings,
  columnKey,
  columnRows,
  entryForFix,
  mappingDiff,
  matchKeys,
  proposalsFor,
  readColumns,
  splitTableName,
  type ColumnRead,
  type ColumnRow,
  type DatabricksColumn,
  type MappingFix,
  type SourceColumn,
  type UnitConversion,
} from './lib/mapping';

/** One BI table mapped to a Databricks table (groups/<group>/mapping.yaml). */
export type TableMapping = {
  source: { datasource?: string; table?: string } & Record<string, unknown>;
  target: { table?: string; grain?: string; business_keys?: string[] } & Record<string, unknown>;
  columns?: Record<string, string>;
  unit_conversions?: UnitConversion[];
};

export type MappingChange = {
  id: string;
  datasource: string;
  table: string;
  before: TableMapping | null;
  after: TableMapping;
  note: string;
  changed_by: string;
  changed_at: string;
  /** The review item the change answers (newer changes). */
  item_id?: string;
};

export type MappingEdit = {
  datasource: string;
  table: string;
  entry_index?: number;
  original_target?: string;
  target_table: string;
  grain?: string;
  business_keys?: string[];
  columns?: Record<string, string>;
  note: string;
  item_id?: string;
};

export type MappingContext = {
  mapping: { table_mappings?: TableMapping[] } | null;
  changes: MappingChange[];
  /** The BI tables of the group's datasources, with their columns. */
  sourceTables: Array<{ datasource: string; table: string; columns?: SourceColumn[] }>;
  /** Which Databricks column each BI column reads, as Genie Code built the Metric View. */
  columnReads: ColumnRead[];
  save: (edit: MappingEdit) => Promise<void>;
  rebuild: () => Promise<{ runUrl?: string | null }>;
};

type Draft = {
  /** The entry's position in the mapping; null for a BI table the mapping does not have yet. */
  entryIndex: number | null;
  originalTarget?: string;
  datasource: string;
  table: string;
  catalog: string;
  schema: string;
  targetTable: string;
  grain: string;
  keys: string[];
  /** BI column -> Databricks column: the saved column mappings, then the person's picks. */
  choices: Record<string, string>;
  unitConversions: UnitConversion[];
  note: string;
};

type UcTable = { fullName: string; name: string; tableType: string; columns: DatabricksColumn[] };

const draftFor = (
  entry: TableMapping | null,
  entryIndex: number | null,
  datasource: string,
  table: string,
  defaultTarget?: string
): Draft => {
  const target = splitTableName(entry?.target.table ?? defaultTarget);
  return {
    entryIndex,
    originalTarget: entry?.target.table,
    datasource,
    table,
    catalog: target.catalog,
    schema: target.schema,
    targetTable: entry?.target.table ?? '',
    grain: entry?.target.grain ?? '',
    keys: entry?.target.business_keys ?? [],
    choices: { ...(entry?.columns ?? {}) },
    unitConversions: entry?.unit_conversions ?? [],
    note: '',
  };
};

const sameName = (left: string | undefined, right: string | undefined) =>
  (left ?? '').toLowerCase() === (right ?? '').toLowerCase();

const sameTable = (entry: TableMapping, datasource: string, table: string) =>
  sameName(entry.source.table, table) && (!entry.source.datasource || sameName(entry.source.datasource, datasource));

/** A Unity Catalog list, read as the signed-in user; null url reads nothing. */
function useJson<T>(url: string | null) {
  const [state, setState] = useState<{ url: string | null; data: T | null; error: string | null }>({
    url: null,
    data: null,
    error: null,
  });
  useEffect(() => {
    if (!url) return;
    let cancelled = false;
    fetch(url)
      .then(async (response) => {
        const payload = (await response.json()) as T & { error?: string; detail?: string };
        if (!response.ok) {
          throw new Error([payload.error, payload.detail].filter(Boolean).join(' ') || 'Unity Catalog is unavailable.');
        }
        if (!cancelled) setState({ url, data: payload, error: null });
      })
      .catch((error: unknown) => {
        if (!cancelled) setState({ url, data: null, error: error instanceof Error ? error.message : String(error) });
      });
    return () => {
      cancelled = true;
    };
  }, [url]);
  const current = url !== null && state.url === url;
  return { data: current ? state.data : null, error: current ? state.error : null, loading: url !== null && !current };
}

/** An action item's request to open the form on the column it is about; nonce opens it again for the same column. */
export type MappingRequest = MappingFix & { nonce: number };

/** Starts "Rebuild this group" and links its Job run: under Table mapping, and on an item whose mapping changed. */
export function RebuildGroupButton({ rebuild }: { rebuild: () => Promise<{ runUrl?: string | null }> }) {
  const [state, setState] = useState<{ running?: boolean; runUrl?: string | null; error?: string } | null>(null);
  const start = async () => {
    setState({ running: true });
    try {
      setState(await rebuild());
    } catch (rebuildError) {
      setState({ error: rebuildError instanceof Error ? rebuildError.message : 'The rebuild did not start.' });
    }
  };
  return (
    <span className="rebuild-group">
      <Button type="button" size="sm" onClick={() => void start()} disabled={state?.running || Boolean(state?.runUrl)}>
        <Wrench className="size-4" aria-hidden="true" />
        {state?.running ? 'Starting…' : state?.runUrl ? 'Rebuild started' : 'Rebuild this group'}
      </Button>
      {state?.runUrl ? (
        <a href={state.runUrl} target="_blank" rel="noreferrer">
          View Job run <ExternalLink aria-hidden="true" />
        </a>
      ) : null}
      {state?.error ? <span className="action-decision__error">{state.error}</span> : null}
    </span>
  );
}

/**
 * The group's table mapping: change a table, add one, and build the group again from it. As a card on the page, or
 * in a window an action item opens (variant dialog): on the item's table and column when known, else on the list of
 * tables; saving records the item the change answers and closes the window.
 */
export function MappingEditor({
  context,
  request,
  variant = 'card',
  forItem,
  onSaved,
}: {
  context: MappingContext;
  request?: MappingRequest | null;
  variant?: 'card' | 'dialog';
  forItem?: { id?: string; title: string };
  onSaved?: () => void;
}) {
  const [draft, setDraft] = useState<Draft | null>(null);
  // The BI column an action item opened the form on: listed first, highlighted, and scrolled to.
  const [focus, setFocus] = useState<string | null>(null);
  // A Databricks column no BI column reads yet (the extract misses on_time_pct): the person picks the BI column.
  const [unreadColumn, setUnreadColumn] = useState<string | null>(null);
  const [handledRequest, setHandledRequest] = useState<number | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const entries = context.mapping?.table_mappings ?? [];
  const unmapped = context.sourceTables.filter(
    (source) => !entries.some((entry) => sameTable(entry, source.datasource, source.table))
  );

  // Open the entry an action item is about (its BI table read from its Databricks table) on its column.
  if (request && request.nonce !== handledRequest) {
    setHandledRequest(request.nonce);
    const index = entryForFix(entries, request);
    if (index >= 0) {
      const entry = entries[index];
      setError(null);
      setDraft(draftFor(entry, index, entry.source.datasource ?? '', entry.source.table ?? ''));
      setFocus(request.column);
      setUnreadColumn(!request.column && request.target_column ? request.target_column : null);
    }
  }

  const catalogs = useJson<{ catalogs: Array<{ name: string }> }>(draft ? '/api/databricks/catalogs' : null);
  const schemas = useJson<{ schemas: Array<{ name: string }> }>(
    draft?.catalog ? `/api/databricks/schemas?catalog=${encodeURIComponent(draft.catalog)}` : null
  );
  const tables = useJson<{ tables: UcTable[] }>(
    draft?.catalog && draft.schema
      ? `/api/databricks/targets?catalog=${encodeURIComponent(draft.catalog)}&schema=${encodeURIComponent(draft.schema)}`
      : null
  );
  const tableChoices = (tables.data?.tables ?? []).filter((table) => table.tableType !== 'METRIC_VIEW');
  const selected = draft ? tableChoices.find((table) => sameName(table.fullName, draft.targetTable)) : undefined;
  const tableColumns = selected?.columns ?? [];
  // Scroll to the form, and to the column an action item is about once the table's columns are listed.
  const focusKey = focus ? columnKey(focus) : null;
  const formOpen = Boolean(draft);
  const tablesLoaded = Boolean(tables.data);
  const requested = focus !== null;
  useEffect(() => {
    if (variant !== 'card' || !formOpen || !requested) return;
    const form = document.querySelector('.mapping-editor:not(.mapping-editor--dialog) .mapping-editor__form');
    const row = focusKey ? form?.querySelector(`[data-column-key="${focusKey}"]`) : null;
    (row ?? form)?.scrollIntoView({ behavior: 'smooth', block: 'center' });
  }, [variant, formOpen, requested, focusKey, tablesLoaded]);

  // The BI table's columns, from every datasource of the group that has it.
  const sourceColumns: SourceColumn[] = draft
    ? context.sourceTables
        .filter(
          (source) =>
            sameName(source.table, draft.table) && (!draft.datasource || sameName(source.datasource, draft.datasource))
        )
        .flatMap((source) => source.columns ?? [])
        .filter((column, index, all) => all.findIndex((other) => sameName(other.name, column.name)) === index)
    : [];
  // Columns the BI table's other entries read (Orders split into order lines, customers, products).
  const elsewhere: Record<string, string> = {};
  if (draft) {
    entries.forEach((entry, index) => {
      if (index === draft.entryIndex || !sameTable(entry, draft.datasource, draft.table)) return;
      const listed = (tables.data?.tables ?? []).find((table) => sameName(table.fullName, entry.target.table));
      const name = splitTableName(entry.target.table).table || entry.target.table || 'another table';
      for (const key of readColumns(sourceColumns, entry, listed?.columns ?? null)) elsewhere[key] ??= name;
    });
  }
  const proposals = draft
    ? proposalsFor(context.columnReads, draft, selected?.fullName ?? draft.targetTable, draft.originalTarget)
    : {};
  const rows = draft
    ? columnRows(sourceColumns, draft.choices, tableColumns, {
        unitConversions: draft.unitConversions,
        proposals,
        elsewhere,
      })
    : [];
  const keys = draft ? matchKeys(draft.keys, tableColumns) : { kept: [], missing: [] };

  const save = async () => {
    if (!draft || !selected) return;
    setSaving(true);
    setError(null);
    try {
      await context.save({
        datasource: draft.datasource,
        table: draft.table,
        ...(draft.entryIndex !== null ? { entry_index: draft.entryIndex, original_target: draft.originalTarget } : {}),
        target_table: selected.fullName,
        grain: draft.grain.trim(),
        business_keys: keys.kept,
        columns: columnMappings(rows),
        note: draft.note.trim(),
        ...(forItem?.id ? { item_id: forItem.id } : {}),
      });
      close();
      onSaved?.();
    } catch (saveError) {
      setError(saveError instanceof Error ? saveError.message : 'The mapping change was not saved.');
    } finally {
      setSaving(false);
    }
  };
  const open = (next: Draft) => {
    setError(null);
    setFocus(null);
    setDraft(next);
  };
  const close = () => {
    setDraft(null);
    setFocus(null);
    setUnreadColumn(null);
  };
  const choose = (row: ColumnRow, column: string) => {
    if (!draft) return;
    const choices = { ...draft.choices };
    if (column) choices[row.field] = column;
    else delete choices[row.field];
    setDraft({ ...draft, choices });
  };
  const toggleKey = (column: string) => {
    if (!draft) return;
    const has = keys.kept.includes(column);
    setDraft({
      ...draft,
      keys: has ? draft.keys.filter((key) => !sameName(key, column)) : [...draft.keys, column],
    });
  };
  const columnRow = (row: ColumnRow) => (
    <li
      key={row.field}
      data-column-key={columnKey(row.field)}
      className={`mapping-editor__column mapping-editor__column--${row.status}${
        focus && columnKey(focus) === columnKey(row.field) ? ' mapping-editor__column--focus' : ''
      }`}
    >
      <span className="mapping-editor__field">
        {row.field}
        {row.datatype ? <small> {row.datatype}</small> : null}
      </span>
      <span aria-hidden="true">→</span>
      {row.status === 'converted' || row.status === 'computed' ? (
        <span>
          <code>{row.expression}</code>{' '}
          <small>{row.status === 'converted' ? 'converted in the mapping file' : 'computed by Genie Code'}</small>
        </span>
      ) : (
        <select
          aria-label={`Databricks column for ${row.field}`}
          value={row.column}
          onChange={(event) => choose(row, event.target.value)}
        >
          {row.sameName && row.column ? null : (
            <option value="">{row.readFrom ? `Read from ${row.readFrom}` : 'No column chosen'}</option>
          )}
          {tableColumns.map((column) => (
            <option key={column.name} value={column.name}>
              {column.name} · {column.type}
            </option>
          ))}
        </select>
      )}
      {row.status === 'unmatched' ? (
        <small className="mapping-editor__warn">No column with this name here</small>
      ) : row.status === 'proposed' ? (
        <small>Genie Code&apos;s choice</small>
      ) : null}
    </li>
  );
  const order = { unmatched: 0, proposed: 1, mapped: 2, computed: 3, converted: 4 } as Record<
    ColumnRow['status'],
    number
  >;
  const focused = (row: ColumnRow) => Boolean(focus) && columnKey(focus) === columnKey(row.field);
  // The column an action item is about comes first, whatever its state.
  const toCheck = rows
    .filter((row) => row.status in order || focused(row))
    .sort((left, right) => Number(focused(right)) - Number(focused(left)) || order[left.status] - order[right.status]);
  const matching = rows.filter((row) => row.status === 'same-name' && !focused(row));
  const readElsewhere = rows.filter((row) => row.status === 'elsewhere' && !focused(row));
  const unmatchedCount = rows.filter((row) => row.status === 'unmatched').length;
  // What each saved change changed, newest first; a save that changed nothing is not listed.
  const changes = context.changes
    .map((change) => ({ change, lines: mappingDiff(change.before, change.after) }))
    .filter(({ lines }) => lines.length)
    .reverse();
  const proposedCount = rows.filter((row) => row.status === 'proposed').length;

  // In the window, the open form stands alone; without a table to open on, the list of tables is shown to pick one.
  const listTables = !(variant === 'dialog' && draft);
  const body = (
    <>
      {variant === 'card' ? (
        <p className="mapping-editor__hint">
          Which Databricks table and columns each BI table reads. Save a change, then use{' '}
          <strong>Rebuild this group</strong> to build the Metric View from it.
        </p>
      ) : !draft ? (
        <p className="mapping-editor__hint">Pick the table to change, or map one that is not mapped yet.</p>
      ) : null}
      {listTables ? (
        <ul className="mapping-editor__entries">
          {entries.map((entry, index) => (
            <li key={`${entry.source.datasource}|${entry.source.table}|${entry.target.table}`}>
              <div>
                <strong>
                  {entry.source.datasource ? `${entry.source.datasource} · ` : ''}
                  {entry.source.table}
                </strong>
                <span> → </span>
                <code>{entry.target.table}</code>
              </div>
              <small>
                Grain: {entry.target.grain || 'not recorded'} · Keys:{' '}
                {(entry.target.business_keys ?? []).join(', ') || '—'}
                {entry.columns ? ` · ${Object.keys(entry.columns).length} column mapping(s)` : ''}
                {entry.unit_conversions?.length ? ` · ${entry.unit_conversions.length} converted column(s)` : ''}
              </small>
              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={() => open(draftFor(entry, index, entry.source.datasource ?? '', entry.source.table ?? ''))}
              >
                Change
              </Button>
            </li>
          ))}
        </ul>
      ) : null}
      {listTables && unmapped.length ? (
        <div className="mapping-editor__add">
          <span>Not mapped:</span>
          {unmapped.map((source) => (
            <Button
              key={`${source.datasource}|${source.table}`}
              type="button"
              size="sm"
              variant="outline"
              onClick={() => open(draftFor(null, null, source.datasource, source.table, entries[0]?.target.table))}
            >
              Map {source.datasource} · {source.table}
            </Button>
          ))}
        </div>
      ) : null}

      {draft ? (
        <form
          className="action-decision__form mapping-editor__form"
          onSubmit={(event) => {
            event.preventDefault();
            void save();
          }}
        >
          <strong>
            {draft.datasource ? `${draft.datasource} · ` : ''}
            {draft.table}
          </strong>
          <fieldset>
            <legend>Databricks table</legend>
            <div className="mapping-editor__picker">
              <label className="action-decision__input">
                Catalog
                <select
                  value={draft.catalog}
                  onChange={(event) => setDraft({ ...draft, catalog: event.target.value, schema: '', targetTable: '' })}
                >
                  <option value="">Choose a catalog</option>
                  {draft.catalog && !catalogs.data?.catalogs.some((item) => item.name === draft.catalog) ? (
                    <option value={draft.catalog}>{draft.catalog}</option>
                  ) : null}
                  {(catalogs.data?.catalogs ?? []).map((item) => (
                    <option key={item.name} value={item.name}>
                      {item.name}
                    </option>
                  ))}
                </select>
              </label>
              <label className="action-decision__input">
                Schema
                <select
                  value={draft.schema}
                  disabled={!draft.catalog}
                  onChange={(event) => setDraft({ ...draft, schema: event.target.value, targetTable: '' })}
                >
                  <option value="">Choose a schema</option>
                  {draft.schema && !schemas.data?.schemas.some((item) => item.name === draft.schema) ? (
                    <option value={draft.schema}>{draft.schema}</option>
                  ) : null}
                  {(schemas.data?.schemas ?? []).map((item) => (
                    <option key={item.name} value={item.name}>
                      {item.name}
                    </option>
                  ))}
                </select>
              </label>
              <label className="action-decision__input">
                Table
                <select
                  value={selected?.fullName ?? draft.targetTable}
                  disabled={!draft.schema}
                  onChange={(event) => setDraft({ ...draft, targetTable: event.target.value })}
                >
                  <option value="">{tables.loading ? 'Loading tables…' : 'Choose a table'}</option>
                  {draft.targetTable && !selected ? (
                    <option value={draft.targetTable}>
                      {splitTableName(draft.targetTable).table || draft.targetTable}
                    </option>
                  ) : null}
                  {tableChoices.map((table) => (
                    <option key={table.fullName} value={table.fullName}>
                      {table.name}
                      {table.tableType === 'VIEW' ? ' (view)' : ''}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            {[catalogs.error, schemas.error, tables.error].filter(Boolean).map((message) => (
              <p key={message} className="action-decision__error">
                {message}
              </p>
            ))}
            {draft.targetTable && !selected && !tables.loading && !tables.error ? (
              <p className="action-decision__error">
                {draft.targetTable} was not found, or you cannot read it. Choose another table.
              </p>
            ) : null}
            {selected ? (
              <small>
                {selected.fullName} · {tableColumns.length} columns
              </small>
            ) : null}
          </fieldset>

          {selected ? (
            <>
              <label className="action-decision__input">
                Grain: what one row is
                <input value={draft.grain} onChange={(event) => setDraft({ ...draft, grain: event.target.value })} />
              </label>
              <fieldset>
                <legend>Business keys: the columns that identify one row</legend>
                <div className="mapping-editor__keys">
                  {tableColumns.map((column) => (
                    <label key={column.name}>
                      <input
                        type="checkbox"
                        checked={keys.kept.includes(column.name)}
                        onChange={() => toggleKey(column.name)}
                      />
                      {column.name}
                    </label>
                  ))}
                </div>
                {keys.missing.length ? (
                  <small className="mapping-editor__warn">
                    Not columns of this table, so they will not be kept: {keys.missing.join(', ')}
                  </small>
                ) : null}
              </fieldset>
              <fieldset>
                <legend>Columns: which Databricks column each BI column reads</legend>
                {unreadColumn ? (
                  <small className="mapping-editor__warn">
                    No BI column reads {unreadColumn} yet: pick it for the BI column that holds the same values.
                  </small>
                ) : null}
                {rows.length ? (
                  <>
                    <small>
                      {[
                        proposedCount
                          ? `${proposedCount} column${proposedCount === 1 ? '' : 's'} Genie Code paired with a differently named column: check ${proposedCount === 1 ? 'it' : 'them'}.`
                          : '',
                        unmatchedCount
                          ? `${unmatchedCount} of ${rows.length} BI columns have no column here: pick the column each one reads, or leave it if this table does not hold it.`
                          : '',
                      ]
                        .filter(Boolean)
                        .join(' ') || `Every one of the ${rows.length} BI columns has a column.`}
                    </small>
                    {toCheck.length ? <ul className="mapping-editor__columns">{toCheck.map(columnRow)}</ul> : null}
                    {matching.length ? (
                      <details>
                        <summary>
                          {matching.length} column{matching.length === 1 ? '' : 's'} with the same name in Databricks
                        </summary>
                        <ul className="mapping-editor__columns">{matching.map(columnRow)}</ul>
                      </details>
                    ) : null}
                    {readElsewhere.length ? (
                      <details>
                        <summary>
                          {readElsewhere.length} column{readElsewhere.length === 1 ? '' : 's'} read from another table
                          of {draft.table}
                        </summary>
                        <ul className="mapping-editor__columns">{readElsewhere.map(columnRow)}</ul>
                      </details>
                    ) : null}
                  </>
                ) : (
                  <small>The datasource does not list this table&apos;s columns, so there is nothing to pair.</small>
                )}
              </fieldset>
              <label className="action-decision__input">
                Why (recorded with the change)
                <input value={draft.note} onChange={(event) => setDraft({ ...draft, note: event.target.value })} />
              </label>
            </>
          ) : null}
          {error ? <p className="action-decision__error">{error}</p> : null}
          <div className="action-decision__buttons">
            <Button type="submit" size="sm" disabled={!selected || saving}>
              {saving ? 'Checking and saving…' : 'Save mapping change'}
            </Button>
            <Button type="button" size="sm" variant="outline" onClick={close}>
              Cancel
            </Button>
          </div>
        </form>
      ) : null}

      {variant === 'card' && changes.length ? (
        <details className="action-automatic">
          <summary>Mapping changes · {changes.length}</summary>
          <ul>
            {changes.map(({ change, lines }) => (
              <li key={change.id}>
                <strong>
                  {change.datasource ? `${change.datasource} · ` : ''}
                  {change.table} → {splitTableName(change.after.target.table).table || change.after.target.table}
                </strong>{' '}
                <small>
                  {change.changed_by}, {change.changed_at.slice(0, 10)}
                </small>
                <ul>
                  {lines.map((line) => (
                    <li key={line}>{line}</li>
                  ))}
                </ul>
                {change.note ? <small>Why: {change.note}</small> : null}
              </li>
            ))}
          </ul>
        </details>
      ) : null}

      {variant === 'card' ? (
        <div className="action-recheck">
          <p>
            Builds the Metric View again from this mapping (one Genie Code call; several minutes). Decisions are kept:
            run Repair and recheck afterwards to apply their edits again.
          </p>
          <RebuildGroupButton rebuild={context.rebuild} />
        </div>
      ) : null}
    </>
  );
  if (variant === 'dialog') return <div className="mapping-editor mapping-editor--dialog">{body}</div>;
  return (
    <Card className="workspace-card mapping-editor">
      <CardHeader>
        <CardTitle>Table mapping</CardTitle>
      </CardHeader>
      <CardContent className="semantic-review-section">{body}</CardContent>
    </Card>
  );
}
