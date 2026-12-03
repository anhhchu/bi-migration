import { describe, expect, it } from 'vitest';
import { parseDropped, questionsToShow, withDropped } from './business-questions';

const now = new Date('2026-12-03T00:00:00.000Z');
const reported = {
  answerable: 1,
  total: 2,
  dropped: 0,
  questions: [
    { id: 'aaaaaaaaaaaa', question: 'Which regions sell the most?', status: 'ANSWERED' },
    { id: 'bbbbbbbbbbbb', question: 'How did profit ratio change?', status: 'WAITING' },
    { id: 'cccccccccccc', question: 'Top customers in 2023?', status: 'ANSWERED', dropped: { by: 'old@example.com' } },
  ],
};

describe('business questions', () => {
  it('records who dropped a question, once, and forgets it when they keep it again', () => {
    let document = withDropped(null, { id: 'aaaaaaaaaaaa', question: 'Q', dropped: true, by: 'ana@example.com', now });
    document = withDropped(JSON.stringify(document), { id: 'aaaaaaaaaaaa', dropped: true, by: 'bo@example.com', now });
    expect(document.dropped).toEqual([{ id: 'aaaaaaaaaaaa', by: 'bo@example.com', at: '2026-12-03T00:00:00+00:00' }]);
    document = withDropped(JSON.stringify(document), { id: 'aaaaaaaaaaaa', dropped: false, by: 'bo@example.com', now });
    expect(document.dropped).toEqual([]);
    expect(parseDropped('not json').dropped).toEqual([]);
  });

  it('counts the questions with the drops saved now, not those the report was written with', () => {
    const dropped = withDropped(null, { id: 'aaaaaaaaaaaa', dropped: true, by: 'ana@example.com', now });
    const shown = questionsToShow(reported, JSON.stringify(dropped));
    expect([shown?.answerable, shown?.total, shown?.dropped]).toEqual([1, 2, 1]);
    expect(shown?.questions[0].dropped).toEqual({ by: 'ana@example.com', at: '2026-12-03T00:00:00+00:00' });
    expect('dropped' in (shown?.questions[2] ?? {})).toBe(false);
    expect(questionsToShow(null, null)).toBeNull();
  });
});
