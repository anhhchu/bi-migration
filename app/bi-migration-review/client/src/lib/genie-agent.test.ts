import { describe, expect, it } from 'vitest';
import { benchmarkCount } from './genie-agent';

describe('genie agent', () => {
  it('counts every wording of each answerable question people kept', () => {
    const count = benchmarkCount({
      answerable: 2,
      total: 3,
      dropped: 1,
      questions: [
        { id: 'a', question: 'Q1', phrasings: ['Q1b', 'Q1c'], sql: 'SELECT 1', status: 'ANSWERED' },
        { id: 'b', question: 'Q2', sql: 'SELECT 2', status: 'ANSWERED' },
        { id: 'c', question: 'Q3', phrasings: ['Q3b'], status: 'WAITING' },
        { id: 'd', question: 'Q4', phrasings: ['Q4b'], sql: 'SELECT 4', status: 'ANSWERED', dropped: { by: 'x' } },
      ],
    });
    expect(count).toBe(4);
  });
});
