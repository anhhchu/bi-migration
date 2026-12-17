import { describe, expect, it } from 'vitest';
import { sqlOrigin } from './custom-sql';

describe('sqlOrigin', () => {
  it('names the table the custom SQL reads in another database', () => {
    expect(
      sqlOrigin({
        table: 'main.gold.fact_sales',
        tableau_table: 'SalesDW.sales.OrderLine',
        custom_sql: { relation: 'Custom SQL Query', case: 'B', through_temp_table: true },
      })
    ).toBe('for SalesDW.sales.OrderLine in the custom SQL, through a temp table');
  });

  it('says Databricks SQL names its own table', () => {
    expect(
      sqlOrigin({
        table: 'system.billing.usage',
        tableau_table: 'system.billing.usage',
        custom_sql: { case: 'A', through_temp_table: false },
      })
    ).toBe('named in the custom SQL');
  });

  it('says nothing for a table no custom SQL reads', () => {
    expect(sqlOrigin({ table: 'main.sales.orders' })).toBeNull();
    expect(sqlOrigin(undefined)).toBeNull();
  });
});
