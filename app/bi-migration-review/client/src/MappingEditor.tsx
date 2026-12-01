import { useState } from 'react';
import { Button, Card, CardContent, CardHeader, CardTitle } from '@databricks/appkit-ui/react';
import { ExternalLink, Wrench } from 'lucide-react';

/** One BI table mapped to a Databricks table (groups/<group>/mapping.yaml). */
export type TableMapping = {
  source: { datasource?: string; table?: string } & Record<string, unknown>;
  target: { table?: string; grain?: string; business_keys?: string[] } & Record<string, unknown>;
  columns?: Record<string, string>;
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
};

export type MappingEdit = {
  datasource: string;
  table: string;
  target_table: string;
  grain?: string;
  business_keys?: string[];
  columns?: Record<string, string>;
  note: string;
};

export type MappingContext = {
  mapping: { table_mappings?: TableMapping[] } | null;
  changes: MappingChange[];
  sourceTables: Array<{ datasource: string; table: string }>;
  save: (edit: MappingEdit) => Promise<void>;
  rebuild: () => Promise<{ runUrl?: string | null }>;
};

type Draft = {
  datasource: string;
  table: string;
  targetTable: string;
  grain: string;
  keys: string;
  columns: Array<{ id: number; field: string; column: string }>;
  note: string;
};

const draftFor = (entry: TableMapping | null, datasource: string, table: string): Draft => ({
  datasource,
  table,
  targetTable: entry?.target.table ?? '',
  grain: entry?.target.grain ?? '',
  keys: (entry?.target.business_keys ?? []).join(', '),
  columns: Object.entries(entry?.columns ?? {}).map(([field, column], id) => ({ id, field, column })),
  note: '',
});

const editFrom = (draft: Draft): MappingEdit => ({
  datasource: draft.datasource,
  table: draft.table,
  target_table: draft.targetTable.trim(),
  grain: draft.grain.trim(),
  business_keys: draft.keys
    .split(',')
    .map((key) => key.trim())
    .filter(Boolean),
  columns: Object.fromEntries(
    draft.columns
      .filter((row) => row.field.trim() && row.column.trim())
      .map((row) => [row.field.trim(), row.column.trim()])
  ),
  note: draft.note.trim(),
});

const sameTable = (entry: TableMapping, datasource: string, table: string) =>
  (entry.source.datasource ?? '').toLowerCase() === datasource.toLowerCase() &&
  (entry.source.table ?? '').toLowerCase() === table.toLowerCase();

/** The group's table mapping: change a table, add one, and build the group again from it. */
export function MappingEditor({ context }: { context: MappingContext }) {
  const [draft, setDraft] = useState<Draft | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [rebuild, setRebuild] = useState<{ running?: boolean; runUrl?: string | null; error?: string } | null>(null);
  const entries = context.mapping?.table_mappings ?? [];
  const unmapped = context.sourceTables.filter(
    (source) => !entries.some((entry) => sameTable(entry, source.datasource, source.table))
  );

  const save = async () => {
    if (!draft) return;
    setSaving(true);
    setError(null);
    try {
      await context.save(editFrom(draft));
      setDraft(null);
    } catch (saveError) {
      setError(saveError instanceof Error ? saveError.message : 'The mapping change was not saved.');
    } finally {
      setSaving(false);
    }
  };
  const startRebuild = async () => {
    setRebuild({ running: true });
    try {
      setRebuild(await context.rebuild());
    } catch (rebuildError) {
      setRebuild({ error: rebuildError instanceof Error ? rebuildError.message : 'The rebuild did not start.' });
    }
  };

  return (
    <Card className="workspace-card mapping-editor">
      <CardHeader>
        <CardTitle>Table mapping</CardTitle>
      </CardHeader>
      <CardContent className="semantic-review-section">
        <p className="mapping-editor__hint">
          Which Databricks table holds each BI table&apos;s rows. Changes are saved to this group&apos;s mapping.yaml
          with who and why; <strong>Rebuild this group</strong> then builds its Metric View again from it.
        </p>
        <ul className="mapping-editor__entries">
          {entries.map((entry) => (
            <li key={`${entry.source.datasource}|${entry.source.table}`}>
              <div>
                <strong>
                  {entry.source.datasource} · {entry.source.table}
                </strong>
                <span> → </span>
                <code>{entry.target.table}</code>
              </div>
              <small>
                Grain: {entry.target.grain || 'not recorded'} · Keys:{' '}
                {(entry.target.business_keys ?? []).join(', ') || '—'}
                {entry.columns ? ` · ${Object.keys(entry.columns).length} column mapping(s)` : ''}
              </small>
              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={() => setDraft(draftFor(entry, entry.source.datasource ?? '', entry.source.table ?? ''))}
              >
                Change
              </Button>
            </li>
          ))}
        </ul>
        {unmapped.length ? (
          <div className="mapping-editor__add">
            <span>Not mapped:</span>
            {unmapped.map((source) => (
              <Button
                key={`${source.datasource}|${source.table}`}
                type="button"
                size="sm"
                variant="outline"
                onClick={() => setDraft(draftFor(null, source.datasource, source.table))}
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
              {draft.datasource} · {draft.table}
            </strong>
            <label className="action-decision__input">
              Databricks table (catalog.schema.table)
              <input
                value={draft.targetTable}
                onChange={(event) => setDraft({ ...draft, targetTable: event.target.value })}
              />
            </label>
            <label className="action-decision__input">
              Grain: what one row is
              <input value={draft.grain} onChange={(event) => setDraft({ ...draft, grain: event.target.value })} />
            </label>
            <label className="action-decision__input">
              Business keys (comma-separated columns)
              <input value={draft.keys} onChange={(event) => setDraft({ ...draft, keys: event.target.value })} />
            </label>
            <fieldset>
              <legend>Column mappings (BI field → Databricks column), only where names differ</legend>
              {draft.columns.map((row, position) => (
                <div key={row.id} className="mapping-editor__column">
                  <input
                    aria-label="BI field"
                    value={row.field}
                    onChange={(event) =>
                      setDraft({
                        ...draft,
                        columns: draft.columns.map((item, index) =>
                          index === position ? { ...item, field: event.target.value } : item
                        ),
                      })
                    }
                  />
                  <span>→</span>
                  <input
                    aria-label="Databricks column"
                    value={row.column}
                    onChange={(event) =>
                      setDraft({
                        ...draft,
                        columns: draft.columns.map((item, index) =>
                          index === position ? { ...item, column: event.target.value } : item
                        ),
                      })
                    }
                  />
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    onClick={() =>
                      setDraft({ ...draft, columns: draft.columns.filter((_, index) => index !== position) })
                    }
                  >
                    Remove
                  </Button>
                </div>
              ))}
              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={() =>
                  setDraft({
                    ...draft,
                    columns: [
                      ...draft.columns,
                      { id: Math.max(-1, ...draft.columns.map((row) => row.id)) + 1, field: '', column: '' },
                    ],
                  })
                }
              >
                Add a column mapping
              </Button>
            </fieldset>
            <label className="action-decision__input">
              Why (recorded with the change)
              <input value={draft.note} onChange={(event) => setDraft({ ...draft, note: event.target.value })} />
            </label>
            {error ? <p className="action-decision__error">{error}</p> : null}
            <div className="action-decision__buttons">
              <Button type="submit" size="sm" disabled={!draft.targetTable.trim() || saving}>
                {saving ? 'Checking and saving…' : 'Save mapping change'}
              </Button>
              <Button type="button" size="sm" variant="outline" onClick={() => setDraft(null)}>
                Cancel
              </Button>
            </div>
          </form>
        ) : null}

        {context.changes.length ? (
          <details className="action-automatic">
            <summary>Mapping changes · {context.changes.length}</summary>
            <ul>
              {context.changes.map((change) => (
                <li key={change.id}>
                  <strong>
                    {change.datasource} · {change.table}
                  </strong>
                  : {change.before?.target.table ?? '(not mapped)'} → {change.after.target.table} ({change.changed_by},{' '}
                  {change.changed_at.slice(0, 10)}){change.note ? ` — ${change.note}` : ''}
                </li>
              ))}
            </ul>
          </details>
        ) : null}

        <div className="action-recheck">
          <p>
            Rebuild this group builds its Metric View again from this mapping: the import (one Genie Code call),
            evaluation, repair, and the number check. It replaces the candidate Metric View and takes several minutes.
            Decisions are kept; edits applied before wait for Repair and recheck again.
          </p>
          <Button type="button" size="sm" onClick={() => void startRebuild()} disabled={rebuild?.running}>
            <Wrench className="size-4" aria-hidden="true" />
            {rebuild?.running ? 'Starting…' : 'Rebuild this group'}
          </Button>
          {rebuild?.runUrl ? (
            <a href={rebuild.runUrl} target="_blank" rel="noreferrer">
              View Job run <ExternalLink aria-hidden="true" />
            </a>
          ) : null}
          {rebuild?.error ? <p className="action-decision__error">{rebuild.error}</p> : null}
        </div>
      </CardContent>
    </Card>
  );
}
