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
