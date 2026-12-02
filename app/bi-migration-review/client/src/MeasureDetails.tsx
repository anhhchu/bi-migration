import { useState } from 'react';
import { Button } from '@databricks/appkit-ui/react';
import { SqlBlock } from './SqlBlock';

/** One measure behind a count: why it is where it is, and its expression or numbers. */
export type MeasureDetail = {
  name: string;
  metric_view_name?: string;
  detail?: string;
  expression?: string;
  values?: Array<{ group?: string | null; grouped_by?: string | null; metric_view?: unknown; reference?: unknown }>;
};

/** The measures of one kind (matched exactly, left out by the import, ...), from the report's measure_breakdown. */
export type MeasureBucket = { key: string; label: string; count: number; items: MeasureDetail[] };

/** A bucket a count is made of: counted, short by (gap), or left out on purpose (not counted). */
export type BucketRef = { bucket: string; role: 'counted' | 'gap' | 'not_counted'; label: string; count: number };

const ROLE_TEXT: Record<BucketRef['role'], string> = {
  gap: 'short by',
  counted: 'counted',
  not_counted: 'not counted',
};

const number = (value: unknown) => {
  // Up to 9 significant digits: enough to show a rounding difference.
  if (typeof value === 'number') return Number.isInteger(value) ? String(value) : String(Number(value.toPrecision(9)));
  if (typeof value === 'string' || typeof value === 'boolean') return String(value);
  return value === null || value === undefined ? '—' : JSON.stringify(value);
};

/** The measures behind a count, one collapsible list per bucket; gaps open first. */
export function MeasureDetails({ refs, breakdown }: { refs: BucketRef[]; breakdown: MeasureBucket[] }) {
  const buckets = new Map(breakdown.map((bucket) => [bucket.key, bucket]));
  return (
    <div className="measure-details">
      {refs.map((ref) => {
        const bucket = buckets.get(ref.bucket);
        if (!bucket) return null;
        return (
          <details key={ref.bucket} className={`measure-details__bucket measure-details__bucket--${ref.role}`}>
            <summary>
              {bucket.label} · {bucket.count} <small>({ROLE_TEXT[ref.role]})</small>
            </summary>
            <ul>
              {bucket.items.map((item) => (
                <li key={item.name}>
                  <strong>{item.name}</strong>
                  {item.metric_view_name ? <span> (as {item.metric_view_name})</span> : null}
                  {item.detail ? <span>: {item.detail}</span> : null}
                  {item.values?.length ? (
                    <small className="measure-details__values">
                      {item.values
                        .map(
                          (value) =>
                            `${value.grouped_by ? `${value.grouped_by} ${value.group ?? ''}` : 'Total'}: Metric View ${number(value.metric_view)}, source ${number(value.reference)}`
                        )
                        .join(' · ')}
                    </small>
                  ) : null}
                  {item.expression && ref.bucket !== 'numbers_match' ? <SqlBlock sql={item.expression} /> : null}
                </li>
              ))}
            </ul>
          </details>
        );
      })}
    </div>
  );
}

/** "Show measures": opens the measures behind a count in place. */
export function MeasureDetailsToggle({ refs, breakdown }: { refs?: BucketRef[]; breakdown?: MeasureBucket[] }) {
  const [open, setOpen] = useState(false);
  if (!refs?.length || !breakdown?.length) return null;
  const total = refs.reduce((sum, ref) => sum + ref.count, 0);
  return (
    <div className="measure-details-toggle">
      <Button type="button" size="sm" variant="outline" onClick={() => setOpen(!open)} aria-expanded={open}>
        {open ? 'Hide measures' : `Show measures (${total})`}
      </Button>
      {open ? <MeasureDetails refs={refs} breakdown={breakdown} /> : null}
    </div>
  );
}
