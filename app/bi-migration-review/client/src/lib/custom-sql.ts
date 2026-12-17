/** A table as table matching found it, as far as custom SQL tells: which relation reads it, under which name. */
export type SqlTable = {
  table: string;
  tableau_table?: string;
  custom_sql?: { relation?: string | null; case?: string | null; through_temp_table?: boolean | null };
};

/**
 * For a table custom SQL reads: the name the SQL uses for it ("for sales.OrderLine in the custom SQL"), or that the
 * SQL names it, when it is Databricks SQL. Null for any other table.
 */
export function sqlOrigin(evidence?: SqlTable): string | null {
  const origin = evidence?.custom_sql;
  if (!evidence || !origin) return null;
  const through = origin.through_temp_table ? ', through a temp table' : '';
  const named = evidence.tableau_table;
  if (!named || named.toLowerCase() === evidence.table.toLowerCase()) return `named in the custom SQL${through}`;
  return `for ${named} in the custom SQL${through}`;
}
