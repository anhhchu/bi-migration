import { describe, expect, it } from 'vitest';
import {
  applyMappingEdit,
  MappingConflictError,
  mappingEditSchema,
  missingColumns,
  type GroupMapping,
} from './mapping';

const mapping: GroupMapping = {
  version: '1.0',
  table_mappings: [
    {
      source: {
        system: 'tableau_hyper',
        database: 'Hospital',
        schema: 'Hospital ER',
        datasource: 'Hospital ER',
        table: 'Hospital ER.csv',
      },
      target: { table: 'main.er.er_visits', grain: 'one visit', business_keys: ['patient_id'], temporal_model: 'none' },
    },
  ],
};

describe('mapping edits', () => {
  it("makes a grain the build worked out the person's once they change it", () => {
    const worked: GroupMapping = {
      table_mappings: [
        {
          source: { datasource: 'Hospital ER', table: 'Hospital ER.csv' },
          target: { table: 'main.er.er_visits', grain: 'one row per visit_id', grain_source: 'data' },
        },
      ],
    };
    const unchanged = applyMappingEdit(
      worked,
      mappingEditSchema.parse({
        datasource: 'Hospital ER',
        table: 'Hospital ER.csv',
        target_table: 'main.er.er_visits',
        grain: 'one row per visit_id',
      })
    ).after;
    const changed = applyMappingEdit(
      worked,
      mappingEditSchema.parse({
        datasource: 'Hospital ER',
        table: 'Hospital ER.csv',
        target_table: 'main.er.er_visits',
        grain: 'one row per visit and department',
      })
    ).after;
    expect(unchanged.target.grain_source).toBe('data');
    expect(changed.target).toMatchObject({ grain: 'one row per visit and department' });
    expect(changed.target.grain_source).toBeUndefined();
  });

  it('changes an entry in place and keeps the rest of it', () => {
    const edit = mappingEditSchema.parse({
      datasource: 'Hospital ER',
      table: 'hospital er.csv',
      target_table: 'main.er.er_visits_v2',
      columns: { 'Patient Id': 'patient_id' },
    });
    const { mapping: updated, before, after } = applyMappingEdit(mapping, edit);
    expect(before?.target.table).toBe('main.er.er_visits');
    expect(after.target).toMatchObject({ table: 'main.er.er_visits_v2', grain: 'one visit', temporal_model: 'none' });
    expect(after.columns).toEqual({ 'Patient Id': 'patient_id' });
    expect(updated.table_mappings).toHaveLength(1);
    expect(mapping.table_mappings?.[0].target.table).toBe('main.er.er_visits'); // The input is not changed.
  });

  it('adds an entry for a table the mapping does not have, with its datasource system details', () => {
    const edit = mappingEditSchema.parse({
      datasource: 'Hospital ER',
      table: 'mock_daily_utilization.csv',
      target_table: 'main.er.daily_utilization',
      grain: 'one row per date',
      business_keys: ['date'],
    });
    const { mapping: updated, before, after } = applyMappingEdit(mapping, edit);
    expect(before).toBeNull();
    expect(updated.table_mappings).toHaveLength(2);
    expect(after.source).toMatchObject({
      system: 'tableau_hyper',
      database: 'Hospital',
      table: 'mock_daily_utilization.csv',
    });
    expect(after.target).toMatchObject({ table: 'main.er.daily_utilization', business_keys: ['date'] });
  });

  it('refuses a table that is not catalog.schema.table and lists columns the table lacks', () => {
    const base = { datasource: 'Hospital ER', table: 'x' };
    expect(mappingEditSchema.safeParse({ ...base, target_table: 'er_visits' }).success).toBe(false);
    const edit = mappingEditSchema.parse({
      ...base,
      target_table: 'a.b.c',
      business_keys: ['date'],
      columns: { P: 'patients' },
    });
    expect(missingColumns(edit, ['Date', 'doctors_on_shift'])).toEqual(['patients']);
  });

  // Superstore: hand-written entries name no datasource, and Orders maps to two Databricks tables.
  const twoEntries: GroupMapping = {
    version: '1.0',
    table_mappings: [
      {
        unit_conversions: [{ source_field: 'Sales', target_expression: 'net_amount_cents / 100.0' }],
        source: { system: 'tableau_hyper', table: 'Orders' },
        target: { table: 'main.sales.order_lines', business_keys: ['sales_line_id'] },
      },
      { source: { system: 'tableau_hyper', table: 'Orders' }, target: { table: 'main.sales.customers' } },
    ],
  };

  it('changes the entry the form opened, when the entry names no datasource', () => {
    const edit = mappingEditSchema.parse({
      datasource: '',
      table: 'Orders',
      entry_index: 1,
      original_target: 'main.sales.customers',
      target_table: 'main.sales.customers_v2',
      columns: { 'Customer ID': 'customer_key' },
    });
    const { mapping: updated, before, after } = applyMappingEdit(twoEntries, edit);
    expect(before?.target.table).toBe('main.sales.customers');
    expect(after.source).toEqual({ system: 'tableau_hyper', table: 'Orders' }); // No empty datasource is added.
    expect(updated.table_mappings?.map((entry) => entry.target.table)).toEqual([
      'main.sales.order_lines',
      'main.sales.customers_v2',
    ]);
    expect(updated.table_mappings?.[0].unit_conversions).toEqual(twoEntries.table_mappings?.[0].unit_conversions);
  });

  it('refuses an edit for an entry that changed, or that does not say which of two entries it is for', () => {
    const base = { table: 'Orders', target_table: 'main.sales.x' };
    const stale = mappingEditSchema.parse({ ...base, entry_index: 0, original_target: 'main.sales.customers' });
    expect(() => applyMappingEdit(twoEntries, stale)).toThrow(MappingConflictError);
    const unclear = mappingEditSchema.parse(base);
    expect(() => applyMappingEdit(twoEntries, unclear)).toThrow(/2 entries for Orders/);
    const gone = mappingEditSchema.parse({ ...base, entry_index: 5 });
    expect(() => applyMappingEdit(twoEntries, gone)).toThrow(MappingConflictError);
  });
});
