import { describe, expect, it } from 'vitest';
import {
  columnKey,
  columnMappings,
  columnRows,
  entryForFix,
  mappingChangeFor,
  mappingDiff,
  changesForItem,
  matchKeys,
  proposalsFor,
  readColumns,
  skippedMappingText,
  splitTableName,
  type ColumnRead,
} from './mapping';

const table = [
  { name: 'order_date', type: 'date' },
  { name: 'customer_key', type: 'string' },
  { name: 'net_amount_cents', type: 'bigint' },
  { name: 'region', type: 'string' },
];

describe('mapping form', () => {
  it('compares names the way the workflow does', () => {
    expect(columnKey('Order Date')).toBe('order_date');
    expect(columnKey('  Country/Region ')).toBe('country_region');
    expect(columnKey('__x__')).toBe('x');
  });

  it('pairs same-name columns, keeps saved choices, and shows conversions and unmatched columns', () => {
    const rows = columnRows(
      [
        { name: 'Order Date', datatype: 'date' },
        { name: 'Customer ID', datatype: 'string' },
        { name: 'Sales', datatype: 'real' },
        { name: 'Segment', datatype: 'string' },
      ],
      { 'Customer ID': 'customer_key' },
      table,
      { unitConversions: [{ source_field: 'Sales', target_expression: 'net_amount_cents / 100.0' }] }
    );
    expect(rows.map((row) => [row.field, row.status, row.column])).toEqual([
      ['Order Date', 'same-name', 'order_date'],
      ['Customer ID', 'mapped', 'customer_key'],
      ['Sales', 'converted', ''],
      ['Segment', 'unmatched', ''],
    ]);
    expect(rows[2].expression).toBe('net_amount_cents / 100.0');
    // Only the differently named column is saved; the workflow pairs same names by itself.
    expect(columnMappings(rows)).toEqual({ 'Customer ID': 'customer_key' });
  });

  it('drops a saved choice the chosen table does not have, and keeps saved fields the BI table does not list', () => {
    const rows = columnRows(
      [{ name: 'Region', datatype: 'string' }],
      { Region: 'sales_region', Extra: 'region' },
      table
    );
    expect(rows.map((row) => [row.field, row.status, row.column])).toEqual([
      ['Region', 'same-name', 'region'],
      ['Extra', 'mapped', 'region'],
    ]);
    // Choosing the same-name column explicitly saves nothing for it.
    expect(columnMappings(columnRows([{ name: 'Region', datatype: '' }], { Region: 'REGION' }, table))).toEqual({});
  });

  it('shows a column another table of the same BI table reads, unless this table reads it too', () => {
    const orders = [
      { name: 'City', datatype: 'string' },
      { name: 'Region', datatype: 'string' },
      { name: 'Ship Mode', datatype: 'string' },
    ];
    const customers = [
      { name: 'city_name', type: 'string' },
      { name: 'region', type: 'string' },
    ];
    const read = readColumns(orders, { columns: { City: 'city_name' } }, customers);
    expect(read).toEqual(['city', 'region']);
    const elsewhere = Object.fromEntries(read.map((key) => [key, 'customer_bitemporal']));
    const rows = columnRows(orders, {}, table, { elsewhere });
    expect(rows.map((row) => [row.field, row.status, row.readFrom])).toEqual([
      ['City', 'elsewhere', 'customer_bitemporal'],
      ['Region', 'same-name', undefined],
      ['Ship Mode', 'unmatched', undefined],
    ]);
    // A table in another schema is not listed: its saved mappings and conversions still count.
    expect(
      readColumns(orders, { columns: { City: 'city_name' }, unit_conversions: [{ source_field: 'Ship Mode' }] }, null)
    ).toEqual(['city', 'ship_mode']);
  });

  it('starts from what Genie Code chose, and saves the pairings a person keeps', () => {
    const reads: ColumnRead[] = [
      { table: 'Orders', column: 'Customer ID', reads: [{ table: 'main.s.orders', column: 'customer_key' }] },
      { table: 'Orders', column: 'Order Date', reads: [{ table: 'main.s.orders', column: 'order_date' }] },
      {
        table: 'Orders',
        column: 'Sales',
        reads: [{ table: 'main.s.orders', column: 'net_amount_cents' }],
        expression: 's.net_amount_cents / 100.0',
      },
      { table: 'Orders', column: 'City', reads: [{ table: 'main.s.customers', column: 'city_name' }] },
      { table: 'Returns', column: 'Region', reads: [{ table: 'main.s.orders', column: 'customer_key' }] },
    ];
    const proposals = proposalsFor(reads, { datasource: '', table: 'orders' }, 'main.s.orders');
    expect(proposals).toEqual({
      customer_id: { column: 'customer_key' },
      order_date: { column: 'order_date' },
      sales: { expression: 's.net_amount_cents / 100.0' },
      city: { readFrom: 'customers' },
    });
    const source = ['Customer ID', 'Order Date', 'Sales', 'City', 'Region', 'Segment'].map((name) => ({
      name,
      datatype: '',
    }));
    const rows = columnRows(source, {}, table, { proposals });
    expect(rows.map((row) => [row.field, row.status, row.column || row.expression || row.readFrom || ''])).toEqual([
      ['Customer ID', 'proposed', 'customer_key'],
      ['Order Date', 'same-name', 'order_date'],
      ['Sales', 'computed', 's.net_amount_cents / 100.0'],
      ['City', 'elsewhere', 'customers'],
      ['Region', 'same-name', 'region'],
      ['Segment', 'unmatched', ''],
    ]);
    expect(columnMappings(rows)).toEqual({ 'Customer ID': 'customer_key' });
    // A person's choice comes before Genie Code's.
    expect(columnRows(source.slice(0, 1), { 'Customer ID': 'region' }, table, { proposals })[0]).toMatchObject({
      status: 'mapped',
      column: 'region',
    });
    // Another table in the form: Genie Code's column name carries over when that table has it.
    const moved = proposalsFor(reads, { datasource: '', table: 'Orders' }, 'main.s.orders_v2', 'main.s.orders');
    expect(moved.customer_id).toEqual({ column: 'customer_key' });
  });

  it('finds the entry an action item is about, and a column change that waits for a rebuild', () => {
    const fix = {
      datasource: 'Superstore',
      table: 'Orders',
      column: 'State',
      target_table: 'main.s.customers',
      target_column: 'state_code',
    };
    const mapping = {
      table_mappings: [
        { source: { table: 'Orders' }, target: { table: 'main.s.order_lines' } },
        { source: { table: 'Orders' }, target: { table: 'main.s.customers' }, columns: { State: 'state_name' } },
      ],
    };
    expect(entryForFix(mapping.table_mappings, fix)).toBe(1);
    expect(mappingChangeFor(mapping, fix)).toBe('state_name');
    // The mapping already says what the Metric View reads: nothing waits.
    expect(
      mappingChangeFor({ table_mappings: [{ ...mapping.table_mappings[1], columns: { state: 'STATE_CODE' } }] }, fix)
    ).toBeNull();
    // No entry reads that Databricks table: any entry of the BI table.
    expect(entryForFix(mapping.table_mappings, { ...fix, target_table: 'main.s.other' })).toBe(0);
  });

  it('keeps business keys the table has, in its spelling, and lists the others', () => {
    expect(matchKeys(['Order Date', 'order_date', 'patient_id'], table)).toEqual({
      kept: ['order_date'],
      missing: ['patient_id'],
    });
  });

  it('splits a table name', () => {
    expect(splitTableName('main.sales.orders')).toEqual({ catalog: 'main', schema: 'sales', table: 'orders' });
    expect(splitTableName('orders')).toEqual({ catalog: '', schema: '', table: '' });
  });

  it('says what a saved mapping change changed, and nothing for a save that changed nothing', () => {
    const before = {
      source: { table: 'Orders' },
      target: { table: 'main.s.customers', grain: 'one row per customer', business_keys: ['customer_id'] },
      columns: { State: 'state_code', City: 'city_name' },
    };
    expect(mappingDiff(before, structuredClone(before))).toEqual([]);
    expect(
      mappingDiff(before, {
        source: { table: 'Orders' },
        target: { table: 'main.s.customer_names', grain: 'one row per customer', business_keys: ['customer_id'] },
        columns: { State: 'state_name', Segment: 'customer_tier' },
      })
    ).toEqual([
      'Table: customers → customer_names',
      'State reads state_name (was state_code)',
      'City: column mapping removed (was city_name)',
      'Segment reads customer_tier',
    ]);
    expect(mappingDiff(null, { source: { table: 'Returns' }, target: { table: 'main.s.returns' } })).toEqual([
      'Added: Returns reads returns',
    ]);
  });

  it('lists the mapping changes saved for an item since its report was built', () => {
    const entry = {
      source: { table: 'Orders' },
      target: { table: 'main.s.customers' },
      columns: { State: 'state_code' },
    };
    const changed = { ...entry, columns: { State: 'state_name' } };
    const changes = [
      { item_id: 'item-1', changed_at: '2026-12-01T10:00:00+00:00', before: entry, after: changed },
      { item_id: 'item-1', changed_at: '2026-12-02T10:00:00+00:00', before: entry, after: changed },
      { item_id: 'item-2', changed_at: '2026-12-02T11:00:00+00:00', before: entry, after: changed },
    ];
    // The first change is older than the report, so the report already includes it.
    expect(changesForItem(changes, 'item-1', '2026-12-02T00:00:00+00:00')).toEqual([
      'State reads state_name (was state_code)',
    ]);
    expect(changesForItem(changes, undefined, undefined)).toEqual([]);
  });
});

describe('skippedMappingText', () => {
  it('names the file and place of a left-out row', () => {
    expect(
      skippedMappingText({ file: 'superstore.yaml', where: 'line 9', reason: 'main.sales.peple was not found.' })
    ).toBe('superstore.yaml, line 9: main.sales.peple was not found.');
    expect(skippedMappingText({ file: 'broken.yaml', where: '', reason: 'not valid YAML.' })).toBe(
      'broken.yaml: not valid YAML.'
    );
    expect(skippedMappingText({})).toBe('could not be read.');
  });
});
