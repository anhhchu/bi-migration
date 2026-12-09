import { describe, expect, it } from 'vitest';
import { exampleQuery, formatValue, isLong, nameKey, numberSegments, orderedGroups, totalsLabel } from './measures';

const breakdown = [
  { key: 'numbers_match', label: 'Numbers match Tableau', count: 3, items: [] },
  {
    key: 'left_out',
    label: 'Left out',
    count: 3,
    items: [{ name: 'Max' }, { name: 'Above Target' }, { name: 'Index' }],
  },
  { key: 'numbers_not_compared', label: 'Could not be compared', count: 1, items: [] },
  { key: 'missing', label: 'Missing', count: 1, items: [{ name: 'Page -' }] },
  { key: 'something_new', label: 'New kind', count: 2, items: [] },
];

describe('measures', () => {
  it('orders the groups problems first, folds the ones with nothing to do, and keeps unknown ones', () => {
    expect(orderedGroups(breakdown).map((group) => [group.key, group.open])).toEqual([
      ['missing', true],
      ['numbers_not_compared', true],
      ['numbers_match', false],
      ['left_out', false],
      ['something_new', true],
    ]);
  });

  it('counts each measure once in the numbers bar, splitting left out by whether a person still decides', () => {
    const bar = numberSegments(breakdown, new Set([nameKey('Max'), nameKey('Page -')]));
    expect(bar.matched).toBe(3);
    expect(bar.inMetricView).toBe(4);
    expect(bar.segments.map((segment) => [segment.key, segment.count])).toEqual([
      ['match', 3],
      ['unchecked', 1],
      ['needs', 2],
      ['purpose', 2],
    ]);
    expect(bar.leftOutNeeding).toBe(1);
  });

  it('says how a measure totals in plain words', () => {
    expect(totalsLabel({ name: 'Sales', additivity: 'additive' })?.text).toBe('Adds up');
    expect(totalsLabel({ name: '# Orders', additivity: 'non_additive', basis: 'Distinct count: …' })?.text).toBe(
      'Distinct count: recomputed'
    );
    expect(totalsLabel({ name: 'Profit Ratio', additivity: 'non_additive', basis: 'Ratio of aggregates' })?.text).toBe(
      'Ratio: recomputed'
    );
    expect(totalsLabel({ name: 'X', additivity: 'unknown' })).toEqual({ text: 'Confirm how it totals', confirm: true });
    expect(totalsLabel(undefined)).toBeNull();
  });

  it('writes an example query with quoted names', () => {
    expect(exampleQuery('main.sales.view', 'Profit Ratio', 'Category')).toBe(
      'SELECT\n  `Category`,\n  MEASURE(`Profit Ratio`) AS profit_ratio\nFROM main.sales.view\nGROUP BY ALL\nORDER BY 1'
    );
    expect(exampleQuery('v', '# Orders')).toBe('SELECT\n  MEASURE(`# Orders`) AS orders\nFROM v');
    expect(exampleQuery('v', '2024 Sales')).toContain('AS m_2024_sales');
  });

  it('formats compared values for reading', () => {
    expect(formatValue(296)).toBe('296');
    expect(formatValue(2297200.8603)).toBe('2,297,200.86');
    expect(formatValue(0.12467217)).toBe('0.1247');
    expect(formatValue(null)).toBe('—');
  });

  it('tells a long formula from a short one', () => {
    expect(isLong('SUM([Sales])')).toBe(false);
    expect(
      isLong(
        "CASE WHEN measure_select = 'Orders' THEN COUNT(DISTINCT order_id) FILTER (WHERE YEAR(order_date) = year_parameter) END"
      )
    ).toBe(true);
    expect(isLong('a\nb\nc')).toBe(true);
  });
});
