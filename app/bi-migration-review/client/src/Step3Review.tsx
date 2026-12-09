import { Fragment, useState, type ReactNode } from 'react';
import { Badge, Button } from '@databricks/appkit-ui/react';
import { ChevronDown, ChevronRight, Copy } from 'lucide-react';
import {
  exampleQuery,
  formatValue,
  isLong,
  nameKey,
  numberSegments,
  orderedGroups,
  totalsLabel,
  type ContractMeasure,
  type MeasureGroup,
  type MeasureItem,
  type ParityOutcome,
  type Tone,
} from '@/lib/measures';

export type Step3Tab = 'needs' | 'questions' | 'measures' | 'tables';

export type GateStageView = {
  key: string;
  label: string;
  status: 'PASS' | 'WARN' | 'FAIL' | 'NOT_RUN';
  summary: string;
  next_step?: string | null;
  help?: string;
  measures?: ContractMeasure[];
  tables?: Array<{ table: string; grain?: string | null }>;
};

export type TableFact = {
  table: string;
  row_count?: number | null;
  key: string[];
  versioned: boolean;
  key_evidence?: string;
  columns: Array<{ column: string; fields: string[] }>;
  // Every column of the table (report version 8).
  all_columns?: string[];
};

const STAGE_WORD: Record<GateStageView['status'], string> = {
  PASS: 'Pass',
  WARN: 'Review',
  FAIL: 'Fix',
  NOT_RUN: 'Not run',
};
const STAGE_MARK: Record<GateStageView['status'], string> = { PASS: '✓', WARN: '!', FAIL: '✕', NOT_RUN: '–' };
// The tab that lists what a stage counts.
const STAGE_TAB: Record<string, { tab: Step3Tab; label: string }> = {
  translation: { tab: 'measures', label: 'Show measures' },
  design: { tab: 'measures', label: 'Show measures' },
  parity: { tab: 'measures', label: 'Show measures' },
  contract: { tab: 'tables', label: 'Show tables' },
};

/** The release gate's six stages in a row: status word, one line, the next step, and the tab with what it counts. */
export function StageCards({
  stages,
  onOpenTab,
  help,
}: {
  stages: GateStageView[];
  onOpenTab: (tab: Step3Tab) => void;
  help?: (stage: GateStageView) => ReactNode;
}) {
  return (
    <ol className="stage-cards">
      {stages.map((stage) => {
        const link = STAGE_TAB[stage.key];
        return (
          <li key={stage.key} className={`stage-card stage-card--${stage.status.toLowerCase()}`}>
            <span className="stage-card__name">
              <strong>{stage.label}</strong>
              {help?.(stage)}
            </span>
            <span className="stage-card__status">
              {STAGE_MARK[stage.status]} {STAGE_WORD[stage.status]}
            </span>
            {/* The gate's own next step sits above the cards; each card keeps to what it found. */}
            <p>{stage.summary}</p>
            {link ? (
              <button type="button" className="link-button stage-card__link" onClick={() => onOpenTab(link.tab)}>
                {link.label}
              </button>
            ) : null}
          </li>
        );
      })}
    </ol>
  );
}

/** One number up front: how many measures in the Metric View match, with a bar over every source measure. */
export function NumbersBar({
  breakdown,
  needsAnswer,
  source,
}: {
  breakdown?: MeasureGroup[];
  needsAnswer: Set<string>;
  source: string;
}) {
  const bar = numberSegments(breakdown, needsAnswer);
  if (!bar.total) return null;
  return (
    <section className="numbers-bar" aria-label="Number check">
      <strong>
        {bar.matched} of {bar.inMetricView} measures match {source}
      </strong>
      <div className="numbers-bar__stack" aria-hidden="true">
        {bar.segments.map((segment) => (
          <i
            key={segment.key}
            className={`numbers-bar__segment numbers-bar__segment--${segment.tone}`}
            style={{ width: `${(100 * segment.count) / bar.total}%` }}
          />
        ))}
      </div>
      <div className="numbers-bar__legend">
        {bar.segments.map((segment) => (
          <span key={segment.key} className={`numbers-bar__key numbers-bar__key--${segment.tone}`}>
            {segment.count} {segment.label}
          </span>
        ))}
      </div>
    </section>
  );
}

/** Tab labels carry their count, amber when something there needs the person. */
export function Step3Tabs({
  tab,
  onChange,
  tabs,
}: {
  tab: Step3Tab;
  onChange: (tab: Step3Tab) => void;
  tabs: Array<{ key: Step3Tab; label: string; count?: string; tone?: Tone }>;
}) {
  return (
    <div className="step3-tabs" role="tablist">
      {tabs.map((item) => (
        <button
          key={item.key}
          type="button"
          role="tab"
          aria-selected={tab === item.key}
          className={tab === item.key ? 'step3-tab step3-tab--on' : 'step3-tab'}
          onClick={() => onChange(item.key)}
        >
          {item.label}
          {item.count ? (
            <span className={`step3-tab__count step3-tab__count--${item.tone ?? 'neutral'}`}>{item.count}</span>
          ) : null}
        </button>
      ))}
    </div>
  );
}

/** A formula or SQL: two lines until Show all. */
function Code({ text }: { text?: string }) {
  const [full, setFull] = useState(false);
  if (!text) return null;
  // Folded, laid-out SQL reads better run together: its first two lines are often just brackets.
  const compact = text.replace(/\s+/g, ' ').replace(/\(\s/g, '(').replace(/\s\)/g, ')').trim();
  const long = isLong(compact);
  return (
    <div className="measure-code">
      <code className={long && !full ? 'measure-code__text measure-code__text--clamp' : 'measure-code__text'}>
        {long && !full ? compact : text}
      </code>
      {long ? (
        <button type="button" className="link-button" onClick={() => setFull(!full)}>
          {full ? 'Show less' : 'Show all'}
        </button>
      ) : null}
    </div>
  );
}

function CopyQuery({ sql }: { sql: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="example-query">
      <pre>
        <code>{sql}</code>
      </pre>
      <Button
        type="button"
        size="sm"
        variant="outline"
        className="example-query__copy"
        onClick={() => {
          void navigator.clipboard?.writeText(sql).then(() => setCopied(true));
        }}
      >
        <Copy className="size-3" aria-hidden="true" />
        {copied ? 'Copied' : 'Copy'}
      </Button>
    </div>
  );
}

/** What the number check compared for a measure, the SQL it ran for the source formula, and a query to try. */
function MeasureEvidence({
  item,
  outcome,
  metricView,
  source,
}: {
  item: MeasureItem;
  outcome?: ParityOutcome;
  metricView?: string | null;
  source: string;
}) {
  const checks = (outcome?.checks ?? []).filter((check) => check.values?.length);
  const dimension = (outcome?.checks ?? []).find((check) => check.grouped_by)?.grouped_by;
  return (
    <div className="measure-evidence">
      <div>
        {checks.length ? (
          <>
            <h5>Numbers on the {source} extract</h5>
            <table className="measure-evidence__values">
              <thead>
                <tr>
                  <th />
                  <th>{source}</th>
                  <th>Metric View</th>
                </tr>
              </thead>
              <tbody>
                {checks.map((check) => (
                  <Fragment key={check.grouped_by ?? 'total'}>
                    {check.grouped_by ? (
                      <tr className="measure-evidence__by">
                        <td colSpan={3}>By {check.grouped_by}</td>
                      </tr>
                    ) : null}
                    {(check.values ?? []).slice(0, 6).map((value) => (
                      <tr key={`${check.grouped_by}-${value.group}`}>
                        <td>{check.grouped_by ? value.group : 'Total'}</td>
                        <td>{formatValue(value.reference)}</td>
                        <td>{formatValue(value.candidate)}</td>
                      </tr>
                    ))}
                  </Fragment>
                ))}
              </tbody>
            </table>
          </>
        ) : (
          <p className="measure-evidence__note">{item.detail ?? 'The number check has no values for it.'}</p>
        )}
        {outcome?.reference_sql ? (
          <p className="measure-evidence__note">
            The check ran the {source} formula as <code>{outcome.reference_sql}</code>
          </p>
        ) : null}
      </div>
      {metricView && item.expression ? (
        <div>
          <h5>Example query</h5>
          <CopyQuery sql={exampleQuery(metricView, item.metric_view_name ?? item.name, dimension)} />
        </div>
      ) : null}
    </div>
  );
}

const CHECK_TEXT: Record<string, { text: string; tone: Tone }> = {
  missing: { text: '✕ Missing', tone: 'danger' },
  numbers_different: { text: '✕ Numbers differ', tone: 'danger' },
  query_failed: { text: '✕ Query fails', tone: 'danger' },
  structure_failed: { text: '✕ Fails a check', tone: 'danger' },
  numbers_not_compared: { text: '! Not compared', tone: 'warning' },
  numbers_not_checked: { text: '– Not checked', tone: 'neutral' },
  numbers_match: { text: '✓ Match', tone: 'success' },
};

/** The Measures tab: every source measure, its formula next to the Metric View SQL, and what the check found. */
export function MeasuresTab({
  breakdown,
  contract,
  outcomes,
  metricView,
  needsAnswer,
  source,
  onOpenNeeds,
}: {
  breakdown?: MeasureGroup[];
  contract?: ContractMeasure[];
  outcomes?: ParityOutcome[];
  metricView?: string | null;
  needsAnswer: Set<string>;
  source: string;
  onOpenNeeds: () => void;
}) {
  const groups = orderedGroups(breakdown);
  const [open, setOpen] = useState<Record<string, boolean>>(() =>
    Object.fromEntries(groups.map((group) => [group.key, group.open]))
  );
  const [shown, setShown] = useState<Record<string, number>>({});
  const [expanded, setExpanded] = useState<string | null>(null);
  const [filter, setFilter] = useState('');
  const totals = new Map((contract ?? []).map((measure) => [nameKey(measure.name), measure]));
  const byMeasure = new Map((outcomes ?? []).map((outcome) => [nameKey(outcome.measure), outcome]));
  const datasources = new Set(
    groups.flatMap((group) => group.items.map((item) => item.source_datasource).filter(Boolean))
  );
  if (!groups.length) return <p className="step3-panel__intro">This report lists no measures.</p>;
  const search = nameKey(filter);
  return (
    <div className="measures-tab">
      <p className="step3-panel__intro">
        Every {source} measure in this group: its {source} formula, its SQL in the Metric View, and what the number
        check found. The check runs both on the {source} extract&apos;s data, in total and by up to two dimensions, so
        the numbers should be the same. &quot;Recomputed&quot; means the Metric View works it out again for each
        breakdown, so its subtotals don&apos;t add up to the total.
      </p>
      <input
        className="measures-tab__search"
        type="search"
        placeholder="Find a measure"
        aria-label="Find a measure"
        value={filter}
        onChange={(event) => setFilter(event.target.value)}
      />
      <table className="measures-table">
        <thead>
          <tr>
            <th>Measure</th>
            <th>{source} formula</th>
            <th>Metric View SQL</th>
            <th>Number check</th>
          </tr>
        </thead>
        {groups.map((group) => {
          const items = search ? group.items.filter((item) => nameKey(item.name).includes(search)) : group.items;
          if (search && !items.length) return null;
          const isOpen = search ? true : open[group.key];
          const leftOutNeeding =
            group.key === 'left_out' ? group.items.filter((item) => needsAnswer.has(nameKey(item.name))).length : 0;
          const summary =
            group.key === 'numbers_match'
              ? isOpen
                ? 'nothing to do'
                : 'nothing to do; open to see each'
              : group.key === 'left_out'
                ? [
                    leftOutNeeding ? `${leftOutNeeding} need your answer` : null,
                    group.count - leftOutNeeding ? `${group.count - leftOutNeeding} on purpose` : null,
                  ]
                    .filter(Boolean)
                    .join(', ')
                : null;
          const limit = shown[group.key] ?? 8;
          // Measures that need an answer come first in a group.
          const sorted = [...items].sort(
            (left, right) => Number(needsAnswer.has(nameKey(right.name))) - Number(needsAnswer.has(nameKey(left.name)))
          );
          return (
            <tbody key={group.key} className={isOpen ? 'measures-group' : 'measures-group measures-group--folded'}>
              <tr className="measures-group__head">
                <td colSpan={4}>
                  <button
                    type="button"
                    aria-expanded={isOpen}
                    onClick={() => setOpen({ ...open, [group.key]: !isOpen })}
                  >
                    {isOpen ? (
                      <ChevronDown className="size-4" aria-hidden="true" />
                    ) : (
                      <ChevronRight className="size-4" aria-hidden="true" />
                    )}
                    {group.label} · {search ? items.length : group.count}
                    {summary ? <small>{summary}</small> : null}
                  </button>
                </td>
              </tr>
              {isOpen
                ? sorted.slice(0, search ? sorted.length : limit).map((item) => {
                    const total = totalsLabel(
                      totals.get(nameKey(item.metric_view_name ?? item.name)) ?? totals.get(nameKey(item.name))
                    );
                    const outcome = byMeasure.get(nameKey(item.name)) ?? byMeasure.get(nameKey(item.metric_view_name));
                    const needs = needsAnswer.has(nameKey(item.name));
                    const check =
                      group.key === 'left_out'
                        ? { text: needs ? '– Left out' : '– On purpose', tone: 'neutral' as Tone }
                        : (CHECK_TEXT[group.key] ?? { text: group.label, tone: 'neutral' as Tone });
                    const key = `${group.key}:${item.name}`;
                    const canExpand = Boolean(outcome?.checks?.length || (metricView && item.expression));
                    return (
                      <Fragment key={key}>
                        <tr className={expanded === key ? 'measures-row measures-row--open' : 'measures-row'}>
                          <td>
                            {canExpand ? (
                              <button
                                type="button"
                                className="measures-row__toggle"
                                aria-expanded={expanded === key}
                                onClick={() => setExpanded(expanded === key ? null : key)}
                              >
                                <strong>{item.name}</strong>
                                {expanded === key ? (
                                  <ChevronDown className="size-3" aria-hidden="true" />
                                ) : (
                                  <ChevronRight className="size-3" aria-hidden="true" />
                                )}
                              </button>
                            ) : (
                              <strong>{item.name}</strong>
                            )}
                            {item.metric_view_name ? <small>as {item.metric_view_name}</small> : null}
                            {total ? (
                              <small className={total.confirm ? 'measures-row__confirm' : undefined}>
                                {total.confirm ? '! ' : ''}
                                {total.text}
                              </small>
                            ) : null}
                          </td>
                          <td>
                            {item.source_formula ? (
                              <Code text={item.source_formula} />
                            ) : (
                              <span className="measures-row__none">—</span>
                            )}
                            {item.source_datasource && datasources.size > 1 ? (
                              <small>{item.source_datasource}</small>
                            ) : null}
                          </td>
                          <td>
                            {item.expression ? (
                              <Code text={item.expression} />
                            ) : (
                              <span className="measures-row__none">
                                {group.key === 'left_out' ? '—' : 'Not in the Metric View'}
                              </span>
                            )}
                          </td>
                          <td>
                            <Badge variant="outline" className={`status-badge status-badge--${check.tone}`}>
                              {check.text}
                            </Badge>
                            {needs ? (
                              <button type="button" className="link-button measures-row__needs" onClick={onOpenNeeds}>
                                Needs your answer
                              </button>
                            ) : item.detail && group.key !== 'numbers_match' ? (
                              <small className="measures-row__detail">{item.detail}</small>
                            ) : null}
                          </td>
                        </tr>
                        {expanded === key ? (
                          <tr className="measures-row__evidence">
                            <td colSpan={4}>
                              <MeasureEvidence item={item} outcome={outcome} metricView={metricView} source={source} />
                            </td>
                          </tr>
                        ) : null}
                      </Fragment>
                    );
                  })
                : null}
              {isOpen && !search && sorted.length > limit ? (
                <tr>
                  <td colSpan={4}>
                    <button
                      type="button"
                      className="link-button"
                      onClick={() => setShown({ ...shown, [group.key]: sorted.length })}
                    >
                      Show {sorted.length - limit} more
                    </button>
                  </td>
                </tr>
              ) : null}
            </tbody>
          );
        })}
      </table>
    </div>
  );
}

/** The Tables tab: what the Metric View reads, as facts; nothing here is a question. */
export function TablesTab({
  tables,
  fallback,
  source,
}: {
  tables?: TableFact[];
  // An older report has only the Contract stage's tables and their grain.
  fallback?: Array<{ table: string; grain?: string | null }>;
  source: string;
}) {
  const [open, setOpen] = useState<string | null>(null);
  if (!tables?.length) {
    return fallback?.length ? (
      <div className="tables-tab">
        <p className="step3-panel__intro">
          The tables this Metric View reads. Rebuild the report to see rows, keys, and fields.
        </p>
        <ul className="tables-tab__plain">
          {fallback.map((table) => (
            <li key={table.table}>
              <code>{table.table}</code>: {table.grain ?? 'grain not worked out'}
            </li>
          ))}
        </ul>
      </div>
    ) : (
      <p className="step3-panel__intro">This report lists no tables.</p>
    );
  }
  const schemas = [...new Set(tables.map((table) => table.table.split('.').slice(0, -1).join('.')))];
  const versioned = tables.filter((table) => table.versioned).length;
  return (
    <div className="tables-tab">
      <p className="step3-panel__intro">
        {tables.length} table{tables.length === 1 ? '' : 's'}
        {schemas.length === 1 && schemas[0] ? (
          <>
            {' '}
            in <code>{schemas[0]}</code>
          </>
        ) : null}
        {versioned ? `; ${versioned === tables.length ? 'all keep' : `${versioned} keep`} versions of each row` : ''}.
        For information; nothing here is a question.
      </p>
      <table className="tables-table">
        <thead>
          <tr>
            <th>Table</th>
            <th>Rows</th>
            <th>One row is</th>
            <th>{source} fields</th>
          </tr>
        </thead>
        <tbody>
          {tables.map((table) => (
            <Fragment key={table.table}>
              <tr>
                <td title={table.table}>
                  <strong>{schemas.length === 1 ? table.table.split('.').pop() : table.table}</strong>
                </td>
                <td>{typeof table.row_count === 'number' ? table.row_count.toLocaleString('en-US') : '—'}</td>
                <td>
                  {table.key.length ? (
                    <>
                      one row per {table.key.join(', ')}
                      {table.versioned ? ', per version' : ''}
                    </>
                  ) : (
                    <small>Not worked out{table.key_evidence ? `: ${table.key_evidence.toLowerCase()}` : ''}</small>
                  )}
                </td>
                <td>
                  {table.columns.length ? (
                    <button
                      type="button"
                      className="link-button"
                      aria-expanded={open === table.table}
                      onClick={() => setOpen(open === table.table ? null : table.table)}
                    >
                      {table.columns.reduce((count, column) => count + column.fields.length, 0)}{' '}
                      {open === table.table ? '▾' : '▸'}
                    </button>
                  ) : (
                    <span className="measures-row__none">—</span>
                  )}
                </td>
              </tr>
              {open === table.table ? (
                <tr className="tables-table__reads">
                  <td colSpan={4}>
                    {table.columns.map((column) => (
                      <span key={column.column}>
                        <code>{column.column}</code> → {column.fields.join(', ')}
                      </span>
                    ))}
                  </td>
                </tr>
              ) : null}
            </Fragment>
          ))}
        </tbody>
      </table>
    </div>
  );
}
