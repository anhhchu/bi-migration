/** SQL as code: kept as the report laid it out (line breaks, indentation), and folded when it is long. */
const FOLD_LINES = 12;

/** fold: false when the SQL already sits in a section the reader opened (no second fold inside it). */
export function SqlBlock({ sql, label, fold = true }: { sql?: string | null; label?: string; fold?: boolean }) {
  const text = (sql ?? '').replace(/^\n+|\n+$/g, '');
  if (!text.trim()) return null;
  const lines = text.split('\n').length;
  const block = (
    <pre className="sql-block">
      <code>{text}</code>
    </pre>
  );
  if (fold && lines > FOLD_LINES) {
    return (
      <details className="sql-block__fold">
        <summary>
          {label ?? 'SQL'} · {lines} lines
        </summary>
        {block}
      </details>
    );
  }
  return (
    <div className="sql-block__labelled">
      {label ? <span className="sql-block__label">{label}</span> : null}
      {block}
    </div>
  );
}
