import { describe, expect, it } from 'vitest';
import {
  buildTableChoices,
  choiceState,
  effectiveGroups,
  proposedGroups,
  withNewGroup,
  withoutPlacement,
  withPlacement,
  withRename,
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
    expect(view.summary).toEqual({ ready: 1, confirm: 1, missing: 0, leftOut: 0, unplaced: 0, toCheck: 0 });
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
      unplaced: 0,
      toCheck: 0,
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

describe('how sure Genie Code was', () => {
  const sure = [
    { ...groups[0], confidence: 0.95, rationale: 'Both read the orders tables.' },
    { ...groups[1], confidence: 0.6, rationale: 'Shipments: tracked by depot.' },
  ];

  it('shows every group with its confidence and reason, and marks the less sure ones to check', () => {
    const view = buildTableChoices({ groups: sure, matches, decisions: parseTableDecisions(null) });
    const byId = new Map(view.groups.map((group) => [group.groupId, group]));
    expect(byId.get('sales')).toMatchObject({
      confidence: 0.95,
      rationale: 'Both read the orders tables.',
      toCheck: false,
    });
    expect(byId.get('logistics')).toMatchObject({ confidence: 0.6, toCheck: true });
    expect(view.summary.toCheck).toBe(1);
    expect(view.unplaced).toEqual([]);
  });

  it('does not count a group to check once it is left out, and a group made in step 2 has no confidence', () => {
    const leftOut = buildTableChoices({
      groups: sure,
      matches,
      decisions: withGroupChoice(parseTableDecisions(null), ['ds-shipments'], { leftOut: true }, 'a', 'b'),
    });
    expect(leftOut.summary.toCheck).toBe(0);
    const made = withNewGroup(parseTableDecisions(null), 'ds-orders', 'Orders only', 'new-1', 'a', 'b');
    const view = buildTableChoices({ groups: sure, matches, decisions: made });
    expect(view.groups.find((group) => group.isNew)).toMatchObject({ confidence: null, toCheck: false });
  });

  it('reads the confidence and reason Propose saved', () => {
    const read = proposedGroups(
      { groups: [{ key: 'sales', display_name: 'Sales', members: ['ds-orders'], confidence: 0.6, rationale: 'R' }] },
      new Map()
    );
    expect(read.groups[0]).toMatchObject({ confidence: 0.6, rationale: 'R' });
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

  it('carries the captions people gave columns in Tableau to step 2', () => {
    const [detailed] = withColumnDetail([matches[1]], {
      datasources: [{ datasource_id: 'ds-orders', column_captions: { sales_amt: 'Sales Amount' } }],
    });
    const view = buildTableChoices({
      groups,
      matches: [{ ...matches[0] }, detailed, matches[2]],
      decisions: parseTableDecisions(null),
    });

    const orders = view.groups.flatMap((group) => group.datasources).find((item) => item.datasourceId === 'ds-orders');
    expect(orders?.columnCaptions).toEqual({ sales_amt: 'Sales Amount' });
  });
});

describe('custom SQL', () => {
  it('shows each datasource its custom SQL, the Initial SQL behind its temp tables, and other workspaces', () => {
    const sqlMatch: TableMatch = {
      datasource_id: 'ds-orders',
      datasource_name: 'Orders',
      outcome: 'given',
      tables: [
        {
          table: 'system.billing.usage',
          how: 'named_in_sql',
          tableau_table: 'system.billing.usage',
          custom_sql: { relation: 'Custom SQL Query', case: 'A', through_temp_table: false },
        },
      ],
      custom_sql: [{ relation: 'Custom SQL Query', dialect: 'databricks', sql: 'SELECT * FROM system.billing.usage' }],
      initial_sql: ['SET a = 1'],
      other_workspace: ['other.cloud.databricks.com'],
    };

    const view = buildTableChoices({ groups, matches: [sqlMatch], decisions: parseTableDecisions(null) });
    const orders = view.groups.find((group) => group.displayName === 'Sales')?.datasources[0];

    expect(orders).toMatchObject({
      state: 'ready',
      customSql: sqlMatch.custom_sql,
      initialSql: ['SET a = 1'],
      otherWorkspace: ['other.cloud.databricks.com'],
    });
    expect(orders?.proposed[0].custom_sql?.relation).toBe('Custom SQL Query');
    // A datasource without custom SQL has none of it.
    const plain = buildTableChoices({ groups, matches, decisions: parseTableDecisions(null) });
    expect(plain.groups.flatMap((group) => group.datasources).every((item) => !item.customSql.length)).toBe(true);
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
    expect(back.summary).toEqual({ ready: 0, confirm: 1, missing: 0, leftOut: 0, unplaced: 0, toCheck: 0 });
    expect(back.done).toEqual({ builtGroups: 1, builtDatasources: 1, leftOut: 0, toBuild: 1 });
  });

  it('counts the whole run when every group is built or left out', () => {
    const decisions = withGroupChoice(parseTableDecisions(null), ['ds-shipments'], { leftOut: true }, 'a', 'b');
    const leftOut = buildTableChoices({ groups, matches, decisions, builtGroupIds: new Set(['sales']) });
    expect(leftOut.done).toEqual({ builtGroups: 1, builtDatasources: 1, leftOut: 1, toBuild: 0 });

    const all = buildTableChoices({
      groups,
      matches,
      decisions: parseTableDecisions(null),
      builtGroupIds: new Set(['sales', 'logistics']),
    });
    expect(all.done).toEqual({ builtGroups: 2, builtDatasources: 2, leftOut: 0, toBuild: 0 });
    expect(all.summary).toMatchObject({ ready: 0, confirm: 0, missing: 0 });
  });
});

describe('group answers in step 2', () => {
  const visits = {
    datasource_id: 'ds-visits',
    datasource_name: 'Store visits',
    source_path: '/Volumes/a/b/c/Ops.twbx',
  };
  const withVisits: TableMatch[] = [
    ...matches,
    { datasource_id: 'ds-visits', datasource_name: 'Store visits', outcome: 'not_found', tables: [] },
  ];
  const unplaced = [{ ...visits, reason: 'Genie Code did not place it in a group.', suggested_group: 'Logistics' }];

  it('asks where a datasource the proposal could not place belongs, and placing it settles that', () => {
    const asked = buildTableChoices({ groups, unplaced, matches: withVisits, decisions: parseTableDecisions(null) });
    expect(asked.unplaced).toMatchObject([{ name: 'Store visits', state: 'unplaced', suggestedGroup: 'Logistics' }]);
    expect(asked.summary.unplaced).toBe(1);
    expect(asked.open).toBe(2);

    const placed = withPlacement(parseTableDecisions(null), 'ds-visits', 'logistics', 'a', 'b');
    const view = buildTableChoices({ groups, unplaced, matches: withVisits, decisions: placed });
    expect(view.unplaced).toEqual([]);
    // In its group it needs tables now: grouping does not depend on them, step 2 asks for them.
    expect(
      view.groups
        .find((group) => group.groupId === 'logistics')
        ?.datasources.map((item) => [item.name, item.state, item.moved])
    ).toEqual([
      ['Shipments', 'confirm', false],
      ['Store visits', 'missing', true],
    ]);
    const leftOut = withTableChoice(parseTableDecisions(null), { datasourceId: 'ds-visits', leftOut: true }, 'a', 'b');
    expect(buildTableChoices({ groups, unplaced, matches: withVisits, decisions: leftOut }).unplaced[0].state).toBe(
      'left_out'
    );
  });

  it('moves a datasource to its own group, renames groups, and undo brings it back', () => {
    const made = withNewGroup(parseTableDecisions(null), 'ds-orders', 'Order history', 'new-1', 'a', 'b');
    const renamed = withRename(made, 'logistics', 'Shipping', 'Logistics', 'a', 'c');
    const view = buildTableChoices({ groups, matches, decisions: renamed });

    expect(view.groups.map((group) => [group.groupId, group.displayName, group.isNew])).toEqual([
      ['logistics', 'Shipping', false],
      ['new-1', 'Order history', true],
    ]);
    expect(view.groups[1].datasources[0]).toMatchObject({ name: 'Orders', moved: true, proposedGroup: 'Sales' });
    // Sales had only Orders: the group is dropped until Orders comes back.
    const undone = withoutPlacement(renamed, 'ds-orders');
    expect(undone.groups).toEqual({ logistics: { display_name: 'Shipping', decided_by: 'a', decided_at: 'c' } });
    expect(buildTableChoices({ groups, matches, decisions: undone }).groups.map((group) => group.displayName)).toEqual([
      'Shipping',
      'Sales',
    ]);
    // Its Propose name again removes the rename.
    expect(withRename(undone, 'logistics', 'Logistics', 'Logistics', 'a', 'd').groups).toEqual({});
  });

  it('works out the same groups as the migration Job for the same answers', () => {
    // The case of test_group_decisions.test_effective_groups_follow_moves_new_groups_and_names.
    const proposed = proposedGroups(
      {
        groups: [
          { key: 'sales', display_name: 'Sales', members: ['orders', 'returns'], helpers: ['menu'] },
          { key: 'finance', display_name: 'Finance', members: ['targets'], helpers: [] },
        ],
        unplaced: [{ datasource_id: 'visits', reason: 'x' }],
      },
      new Map()
    );
    const result = effectiveGroups(proposed.groups, proposed.unplaced, {
      schema_version: '1.0',
      datasources: {},
      placements: { returns: { group: 'new-1' }, visits: { group: 'sales' }, targets: { group: 'gone' } },
      groups: { 'new-1': { display_name: 'Returns', new: true }, finance: { display_name: 'Plan and budget' } },
    });

    expect(
      result.groups.map((group) => [
        group.groupId,
        group.displayName,
        group.datasources.map((item) => item.datasource_id),
        group.supporting.map((item) => item.datasource_id),
      ])
    ).toEqual([
      ['sales', 'Sales', ['orders', 'visits'], ['menu']],
      ['finance', 'Plan and budget', ['targets'], []],
      ['new-1', 'Returns', ['returns'], []],
    ]);
    expect(result.unplaced).toEqual([]);
  });

  it('accepts a move, a new group, or a rename, each on its own', () => {
    expect(tableChoiceSchema.safeParse({ datasourceId: 'x', moveTo: 'sales' }).success).toBe(true);
    expect(tableChoiceSchema.safeParse({ datasourceId: 'x', newGroup: 'Store visits' }).success).toBe(true);
    expect(tableChoiceSchema.safeParse({ groupId: 'sales', rename: 'Retail sales' }).success).toBe(true);
    expect(tableChoiceSchema.safeParse({ datasourceId: 'x', rename: 'Retail sales' }).success).toBe(false);
    expect(tableChoiceSchema.safeParse({ groupId: 'sales', moveTo: 'finance' }).success).toBe(false);
    expect(tableChoiceSchema.safeParse({ groupId: 'sales', rename: '--' }).success).toBe(false);
    expect(tableChoiceSchema.safeParse({ datasourceId: 'x', moveTo: 'sales', leftOut: true }).success).toBe(false);
  });
});

describe('one Metric View per group', () => {
  const dbu: TableMatch = {
    datasource_id: 'ds-dbu',
    datasource_name: 'DBU Cost by SKU',
    outcome: 'given',
    tables: [
      { table: 'system.billing.usage', how: 'named_in_sql' },
      { table: 'system.billing.list_prices', how: 'named_in_sql' },
    ],
    custom_sql: [
      {
        sql: 'SELECT ...',
        query_id: 'q-daily',
        rows: { groups_by: ['day', 'sku_name'], filters: ["usage_date >= '2026-11-01'"] },
      },
    ],
  };
  const billing: TableMatch = {
    datasource_id: 'ds-billing',
    datasource_name: 'Billing Export',
    outcome: 'found',
    tables: [{ table: 'system.billing.usage', how: 'found' }],
  };
  const platform: ProposedGroup[] = [
    {
      groupId: 'platform',
      displayName: 'Platform Usage',
      confidence: 0.9,
      datasources: [
        { datasource_id: 'ds-dbu', datasource_name: 'DBU Cost by SKU' },
        { datasource_id: 'ds-billing', datasource_name: 'Billing Export' },
      ],
      supporting: [],
    },
  ];

  it('marks a group to check when a custom SQL that aggregates or filters shares tables with a plain datasource', () => {
    const [group] = buildTableChoices({
      groups: platform,
      matches: [dbu, billing],
      decisions: parseTableDecisions(null),
    }).groups;

    expect(group.toCheck).toBe(true);
    expect(group.rowsCheck).toBe(
      "DBU Cost by SKU's custom SQL adds up its rows by day, sku_name, and keeps only the rows where usage_date >= " +
        "'2026-11-01', while Billing Export reads billing.usage as it is. One Metric View can't serve both: move " +
        'them into separate groups.'
    );
  });

  it('clears the check once they are in separate groups, and copies of one query share a group', () => {
    const moved = withNewGroup(parseTableDecisions(null), 'ds-billing', 'Usage records', 'new-1', 'a', 'b');
    const view = buildTableChoices({ groups: platform, matches: [dbu, billing], decisions: moved });
    const copy: TableMatch = { ...dbu, datasource_id: 'ds-copy', datasource_name: 'DBU Cost copy' };
    const copies = buildTableChoices({
      groups: [
        {
          ...platform[0],
          datasources: [platform[0].datasources[0], { datasource_id: 'ds-copy', datasource_name: 'DBU Cost copy' }],
        },
      ],
      matches: [dbu, copy],
      decisions: parseTableDecisions(null),
    });

    expect(view.groups.every((group) => group.rowsCheck === null)).toBe(true);
    expect(copies.groups[0].rowsCheck).toBeNull();
    expect(copies.groups[0].toCheck).toBe(false);
  });
});

describe('one Metric View per group, before any Databricks table is found', () => {
  const group = (ids: string[]): ProposedGroup[] => [
    {
      groupId: 'g',
      displayName: 'Positions',
      confidence: 0.9,
      datasources: ids.map((id) => ({ datasource_id: id, datasource_name: id })),
      supporting: [],
    },
  ];
  const notFound = (id: string, sourceTables: string[], customSql: TableMatch['custom_sql'] = []): TableMatch => ({
    datasource_id: id,
    datasource_name: id,
    outcome: 'not_found',
    tables: [],
    source_tables: sourceTables,
    custom_sql: customSql,
  });
  const filtered = [{ sql: 'SELECT ...', query_id: 'q1', rows: { filters: ["status = 'Open'"] } }];

  it('compares the source tables by schema.table', () => {
    const matches = [
      notFound('Open positions', ['SalesDW.dbo.Positions'], filtered),
      notFound('All positions', ['[dbo].[Positions]']),
    ];
    const [view] = buildTableChoices({
      groups: group(['Open positions', 'All positions']),
      matches,
      decisions: parseTableDecisions(null),
    }).groups;

    expect(view.rowsCheck).toContain('while All positions reads dbo.Positions as it is');
  });

  it('leaves datasources that share no table together, with or without custom SQL', () => {
    const matches = [
      notFound('Report', ['IM.TBL_REPORT']),
      notFound('Report new', ['IM.TBL_REPORT_NEW']),
      notFound('Exceptions', ['DW.CER.FailTrade'], filtered),
    ];
    const [view] = buildTableChoices({
      groups: group(['Report', 'Report new', 'Exceptions']),
      matches,
      decisions: parseTableDecisions(null),
    }).groups;

    expect(view.rowsCheck).toBeNull();
    expect(view.toCheck).toBe(false);
  });
});
