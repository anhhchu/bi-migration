/** SQL as code: kept as the report laid it out (line breaks, indentation), and folded when it is long. */
const FOLD_LINES = 12;

export function SqlBlock({ sql, label }: { sql?: string | null; label?: string }) {
  const text = (sql ?? '').replace(/^\n+|\n+$/g, '');
  if (!text.trim()) return null;
  const lines = text.split('\n').length;
  const block = (
    <pre className="sql-block">
      <code>{text}</code>
    </pre>
  );
  if (lines > FOLD_LINES) {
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
