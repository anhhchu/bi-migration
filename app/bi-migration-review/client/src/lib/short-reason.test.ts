import { describe, expect, it } from 'vitest';
import { nameList, shortReason } from './short-reason';

describe('shortReason', () => {
  it('keeps the first sentence and says when more was left out', () => {
    expect(shortReason('Both read the same tables. They also share fields.')).toEqual({
      short: 'Both read the same tables.',
      cut: true,
    });
    expect(shortReason('  One   sentence only. ')).toEqual({ short: 'One sentence only.', cut: false });
  });

  it('ends before the details after a colon, semicolon, or bracket', () => {
    expect(shortReason('Both are fixed income holdings with industry classes: positions (A, B) and ratings.')).toEqual({
      short: 'Both are fixed income holdings with industry classes.',
      cut: true,
    });
    expect(shortReason('Monitors fund cash versus its target (drift, cash to allocate).').short).toBe(
      'Monitors fund cash versus its target.'
    );
    expect(shortReason('Short: kept whole.').short).toBe('Short: kept whole.');
  });

  it('cuts a long sentence at a word', () => {
    const long = `Both describe fund results ${'and more details '.repeat(20)}here.`;
    const { short, cut } = shortReason(long, 60);
    expect(cut).toBe(true);
    expect(short.endsWith('…')).toBe(true);
    expect(short.length).toBeLessThanOrEqual(61);
    expect(short).not.toMatch(/\s…$/);
  });

  it('does not split on an abbreviation followed by a lowercase word', () => {
    expect(shortReason('Cash vs. index returns by fund. More.').short).toBe('Cash vs. index returns by fund.');
  });
});

describe('nameList', () => {
  it('lists names in a sentence', () => {
    expect(nameList(['A'])).toBe('A');
    expect(nameList(['A', 'B'])).toBe('A and B');
    expect(nameList(['A', 'B', 'C'])).toBe('A, B and C');
    expect(nameList(['A', 'B', 'C', 'D'])).toBe('A, B and 2 more');
    expect(nameList([])).toBe('');
  });
});
