import { describe, expect, it } from 'vitest';
import { applyMappingEdit, mappingEditSchema, missingColumns, type GroupMapping } from './mapping';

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
});
