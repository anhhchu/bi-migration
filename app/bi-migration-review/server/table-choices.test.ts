import { describe, expect, it } from 'vitest';
import {
  buildTableChoices,
  choiceState,
  parseTableDecisions,
  tableChoiceSchema,
  withColumnDetail,
  withGroupChoice,
  withTableChoice,
  type ProposedGroup,
  type TableMatch,
} from './table-choices';

const matches: TableMatch[] = [
  {
    datasource_id: 'ds-shipments',
    datasource_name: 'Shipments',
    outcome: 'needs_choice',
    column_count: 21,
    covered_count: 19,
    tables: [{ table: 'main.logistics.shipments', how: 'found', columns: 19 }],
    alternatives: ['main.logistics_archive.shipments'],
    candidates: [
      { table: 'main.logistics.shipments', columns: 19 },
      { table: 'main.logistics_archive.shipments', columns: 19 },
    ],
    reason: 'Another listed table has the same columns.',
  },
  {
    datasource_id: 'ds-orders',
    datasource_name: 'Orders',
    outcome: 'found',
    tables: [{ table: 'main.sales.orders', how: 'found', columns: 12 }],
  },
  { datasource_id: 'ds-menu', datasource_name: 'Menu', outcome: 'not_found', tables: [] },
];
const groups: ProposedGroup[] = [
  {
    groupId: 'sales',
    displayName: 'Sales',
    datasources: [{ datasource_id: 'ds-orders', datasource_name: 'Orders', source_path: '/Volumes/a/b/c/Sales.twbx' }],
    supporting: [],
  },
  {
    groupId: 'logistics',
    displayName: 'Logistics',
    datasources: [
      { datasource_id: 'ds-shipments', datasource_name: 'Shipments', source_path: '/Volumes/a/b/c/Ops.twbx' },
    ],
    supporting: [{ datasource_id: 'ds-help', datasource_name: 'Help' }],
  },
];

describe('table choices', () => {
  it('opens only what needs a person and keeps approve closed until it is answered', () => {
    const view = buildTableChoices({ groups, matches, decisions: parseTableDecisions(null) });

    expect(view.groups.map((group) => [group.displayName, group.open])).toEqual([
      ['Logistics', 1],
      ['Sales', 0],
    ]);
    expect(view.groups[0].datasources[0]).toMatchObject({
      state: 'confirm',
      file: 'Ops.twbx',
      tables: ['main.logistics.shipments'],
    });
    expect(view.summary).toEqual({ ready: 1, confirm: 1, missing: 0, leftOut: 0 });
    expect(view.notMigrated.map((item) => item.name)).toEqual(['Menu']);
    expect(view.settled).toBe(false);
  });

  it('records an answer with who and when, and undo removes it', () => {
    const decided = withTableChoice(
      parseTableDecisions(null),
      tableChoiceSchema.parse({ datasourceId: 'ds-shipments', tables: ['main.logistics_archive.shipments'] }),
      'analyst@example.com',
      '2026-12-06T10:00:00Z'
    );
    const view = buildTableChoices({ groups, matches, decisions: decided });

    expect(decided.datasources['ds-shipments']).toEqual({
      tables: ['main.logistics_archive.shipments'],
      decided_by: 'analyst@example.com',
      decided_at: '2026-12-06T10:00:00Z',
    });
    expect(view.groups.find((group) => group.groupId === 'logistics')?.datasources[0]).toMatchObject({
      state: 'ready',
      tables: ['main.logistics_archive.shipments'],
    });
    expect(view.settled).toBe(true);
    const undone = withTableChoice(
      decided,
      tableChoiceSchema.parse({ datasourceId: 'ds-shipments', reset: true }),
      'a',
      'b'
    );
    expect(undone.datasources).toEqual({});
  });

  it('counts a datasource left out as settled and reads states from the outcome', () => {
    const decided = withTableChoice(
      parseTableDecisions(null),
      tableChoiceSchema.parse({ datasourceId: 'ds-shipments', leftOut: true }),
      'a',
      'b'
    );

    expect(buildTableChoices({ groups, matches, decisions: decided }).summary).toEqual({
      ready: 1,
      confirm: 0,
      missing: 0,
      leftOut: 1,
    });
    expect(choiceState({ outcome: 'given', tables: [], detailed_mapping_tables: ['orders'] }, null)).toBe('ready');
    expect(choiceState({ outcome: 'found', tables: [] }, null)).toBe('missing');
  });

  it('accepts one kind of answer at a time, with full table names', () => {
    expect(
      tableChoiceSchema.safeParse({ datasourceId: 'x', tables: ['main.sales.orders'], leftOut: true }).success
    ).toBe(false);
    expect(tableChoiceSchema.safeParse({ datasourceId: 'x', tables: ['sales.orders'] }).success).toBe(false);
    expect(tableChoiceSchema.safeParse({ datasourceId: 'x' }).success).toBe(false);
  });
});

describe('column detail', () => {
  it('fills found columns from the full evidence for runs proposed before the summary had them', () => {
    const [detailed] = withColumnDetail([matches[1]], {
      datasources: [
        {
          datasource_id: 'ds-orders',
          column_names: ['Order ID', 'Sales'],
          tables: [{ table: 'main.sales.orders', columns: ['Order ID'] }],
        },
      ],
    });

    expect(detailed.column_names).toEqual(['Order ID', 'Sales']);
    expect(detailed.tables?.[0].found_columns).toEqual(['Order ID']);
    expect(withColumnDetail([matches[1]], null)).toEqual([matches[1]]);
  });
});

describe('group answers', () => {
  it('leaves out a whole group and brings it back without losing chosen tables', () => {
    const chosen = withTableChoice(
      parseTableDecisions(null),
      tableChoiceSchema.parse({ datasourceId: 'ds-orders', tables: ['main.sales.orders_v2'] }),
      'a',
      'b'
    );
    const ids = ['ds-orders', 'ds-shipments'];
    const out = withGroupChoice(chosen, ids, tableChoiceSchema.parse({ groupId: 'sales', leftOut: true }), 'a', 'c');
    const back = withGroupChoice(out, ids, { reset: true }, 'a', 'd');

    expect(Object.values(out.datasources).every((decision) => decision.left_out)).toBe(true);
    expect(back.datasources).toEqual({});
    expect(
      withGroupChoice(chosen, ['ds-shipments'], { leftOut: true }, 'a', 'c').datasources['ds-orders'].tables
    ).toEqual(['main.sales.orders_v2']);
    expect(tableChoiceSchema.safeParse({ groupId: 'sales', tables: ['main.a.b'] }).success).toBe(false);
    expect(tableChoiceSchema.safeParse({ groupId: 'sales', datasourceId: 'x', reset: true }).success).toBe(false);
  });

  it('counts a group with every datasource left out', () => {
    const decisions = withGroupChoice(parseTableDecisions(null), ['ds-orders'], { leftOut: true }, 'a', 'b');
    const sales = buildTableChoices({ groups, matches, decisions }).groups.find((group) => group.groupId === 'sales');

    expect(sales).toMatchObject({ leftOut: 1, open: 0 });
  });
});

describe('after a first approval', () => {
  it('keeps the groups not built open and counts only what is left to build', () => {
    const decisions = withGroupChoice(parseTableDecisions(null), ['ds-shipments'], { leftOut: true }, 'a', 'b');
    const view = buildTableChoices({ groups, matches, decisions, builtGroupIds: new Set(['sales']) });

    expect(view.groups.map((group) => [group.groupId, group.built])).toEqual([
      ['logistics', false],
      ['sales', true],
    ]);
    expect(view.buildable).toBe(0);
    expect(view.settled).toBe(false);
    const back = buildTableChoices({
      groups,
      matches,
      decisions: withGroupChoice(decisions, ['ds-shipments'], { reset: true }, 'a', 'c'),
      builtGroupIds: new Set(['sales']),
    });
    expect(back.summary).toEqual({ ready: 0, confirm: 1, missing: 0, leftOut: 0 });
  });
});
