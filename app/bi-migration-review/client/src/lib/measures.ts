/** The Measures tab and the numbers bar: every source measure from the report's measure_breakdown, with how it totals
 * (the Contract stage's measures) and what the number check found (parity.outcomes). */

export type MeasureItem = {
  name: string;
  metric_view_name?: string;
  detail?: string;
  expression?: string;
  // The measure's formula in the BI tool, with the names people see, and its datasource (report version 7).
  source_formula?: string;
  source_datasource?: string;
};

export type MeasureGroup = { key: string; label: string; count: number; items: MeasureItem[] };

export type CheckValue = { group?: string | null; candidate?: unknown; reference?: unknown };
export type ParityOutcome = {
  measure: string;
  status?: string;
  candidate_expression?: string;
  reference_sql?: string | null;
  reason?: string | null;
  checks?: Array<{ grouped_by?: string | null; status?: string; values?: CheckValue[] }>;
};

export type ContractMeasure = { name: string; additivity: string; basis?: string };

export type Tone = 'success' | 'warning' | 'danger' | 'neutral';

/** The groups in the order a person reads them: problems first; the ones with nothing to do start folded. */
export const GROUP_ORDER: Array<{ key: string; open: boolean; check: string; tone: Tone }> = [
  { key: 'missing', open: true, check: 'Missing', tone: 'danger' },
  { key: 'numbers_different', open: true, check: 'Numbers differ', tone: 'danger' },
  { key: 'query_failed', open: true, check: 'Query fails', tone: 'danger' },
  { key: 'structure_failed', open: true, check: 'Fails a check', tone: 'danger' },
  { key: 'numbers_not_compared', open: true, check: 'Not compared', tone: 'warning' },
  { key: 'numbers_not_checked', open: false, check: 'Not checked', tone: 'neutral' },
  { key: 'numbers_match', open: false, check: 'Match', tone: 'success' },
  { key: 'left_out', open: false, check: 'Left out', tone: 'neutral' },
];

const IN_METRIC_VIEW = [
  'numbers_match',
  'numbers_different',
  'numbers_not_compared',
  'numbers_not_checked',
  'structure_failed',
  'query_failed',
];
const PROBLEMS = ['numbers_different', 'query_failed', 'structure_failed'];

export const nameKey = (name: string | null | undefined) => (name ?? '').split(/\s+/).join(' ').trim().toLowerCase();

/** The report's groups in reading order, each with whether it starts open. */
export function orderedGroups(breakdown: MeasureGroup[] | undefined): Array<MeasureGroup & { open: boolean }> {
  const byKey = new Map((breakdown ?? []).map((group) => [group.key, group]));
  const known = GROUP_ORDER.flatMap(({ key, open }) => {
    const group = byKey.get(key);
    return group?.count ? [{ ...group, open }] : [];
  });
  // A group a newer workflow adds still shows, last and open.
  const others = (breakdown ?? [])
    .filter((group) => group.count && !GROUP_ORDER.some(({ key }) => key === group.key))
    .map((group) => ({ ...group, open: true }));
  return [...known, ...others];
}

/** How a measure totals, in a few words (from the Contract stage's inferred additivity). */
export function totalsLabel(measure: ContractMeasure | undefined): { text: string; confirm: boolean } | null {
  if (!measure) return null;
  const basis = (measure.basis ?? '').toLowerCase();
  switch (measure.additivity) {
    case 'additive':
      return { text: 'Adds up', confirm: false };
    case 'non_additive':
      if (basis.includes('distinct')) return { text: 'Distinct count: recomputed', confirm: false };
      if (basis.includes('average')) return { text: 'Average: recomputed', confirm: false };
      if (basis.includes('ratio')) return { text: 'Ratio: recomputed', confirm: false };
      return { text: 'Recomputed', confirm: false };
    case 'semi_additive':
      return basis.includes('point-in-time')
        ? { text: 'Latest value: not summed over time', confirm: false }
        : { text: 'Min or max: not summed', confirm: false };
    case 'label':
      return { text: 'Text: not totalled', confirm: false };
    case 'derived':
      return { text: 'From other measures', confirm: false };
    case 'unknown':
      return { text: 'Confirm how it totals', confirm: true };
    default:
      return null;
  }
}

/** The numbers bar: every source measure once, by what happened to it. needsAnswer are the names of open review
 * items, so a left-out measure a person still decides on counts as needing an answer, not left out on purpose. */
export function numberSegments(breakdown: MeasureGroup[] | undefined, needsAnswer: Set<string>) {
  const count = (keys: string[]) =>
    (breakdown ?? []).filter((group) => keys.includes(group.key)).reduce((total, group) => total + group.count, 0);
  const leftOut = (breakdown ?? []).find((group) => group.key === 'left_out')?.items ?? [];
  const leftOutNeeding = leftOut.filter((item) => needsAnswer.has(nameKey(item.name))).length;
  const segments = [
    { key: 'match', label: 'match', count: count(['numbers_match']), tone: 'success' as Tone },
    { key: 'problem', label: 'need a fix', count: count(PROBLEMS), tone: 'danger' as Tone },
    {
      key: 'unchecked',
      label: "couldn't be compared",
      count: count(['numbers_not_compared', 'numbers_not_checked']),
      tone: 'warning' as Tone,
    },
    { key: 'needs', label: 'not built: need your answer', count: count(['missing']) + leftOutNeeding, tone: 'needs' },
    { key: 'purpose', label: 'left out on purpose', count: leftOut.length - leftOutNeeding, tone: 'neutral' as Tone },
  ];
  return {
    matched: count(['numbers_match']),
    inMetricView: count(IN_METRIC_VIEW),
    total: segments.reduce((total, segment) => total + segment.count, 0),
    segments: segments.filter((segment) => segment.count > 0),
    leftOutNeeding,
  };
}

const identifier = (name: string) => `\`${name.replaceAll('`', '``')}\``;

/** A query on the Metric View that a person can copy: the measure, broken down by a dimension when one is known. */
export function exampleQuery(metricView: string, measure: string, dimension?: string | null): string {
  const alias =
    measure
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, '_')
      .replace(/^_+|_+$/g, '') || 'value';
  const value = `MEASURE(${identifier(measure)}) AS ${/^[0-9]/.test(alias) ? `m_${alias}` : alias}`;
  return dimension
    ? `SELECT\n  ${identifier(dimension)},\n  ${value}\nFROM ${metricView}\nGROUP BY ALL\nORDER BY 1`
    : `SELECT\n  ${value}\nFROM ${metricView}`;
}

/** A compared value for reading: whole numbers with separators, small ones to four significant digits. */
export function formatValue(value: unknown): string {
  if (value === null || value === undefined) return '—';
  if (typeof value === 'string' || typeof value === 'boolean') return String(value);
  if (typeof value !== 'number') return JSON.stringify(value);
  if (Number.isInteger(value)) return value.toLocaleString('en-US');
  if (Math.abs(value) >= 100) return value.toLocaleString('en-US', { maximumFractionDigits: 2 });
  return String(Number(value.toPrecision(4)));
}

/** A formula or SQL shows two lines until opened. */
export const LONG_LINES = 2;
export const isLong = (text: string | undefined, width = 46) =>
  Boolean(text) &&
  (text ?? '').split('\n').reduce((lines, line) => lines + Math.max(1, Math.ceil(line.length / width)), 0) > LONG_LINES;
