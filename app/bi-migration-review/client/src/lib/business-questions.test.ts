import { describe, expect, it } from 'vitest';
import { questionsBySheet, withQuestionDropped, type BusinessQuestions } from './business-questions';

const part: BusinessQuestions = {
  answerable: 2,
  total: 3,
  dropped: 0,
  questions: [
    {
      id: 'a',
      question: 'Which regions sell the most?',
      status: 'ANSWERED',
      sheets: [{ sheet_id: 's1', name: 'Sales by Region' }],
    },
    {
      id: 'b',
      question: 'Which regions make the most profit?',
      status: 'ANSWERED',
      sheets: [{ sheet_id: 's1', name: 'Sales by Region' }],
    },
    {
      id: 'c',
      question: 'How did profit ratio change?',
      status: 'WAITING',
      sheets: [{ sheet_id: 's2', name: 'Trend' }],
    },
  ],
};

describe('business questions', () => {
  it('lists questions under the sheet they come from', () => {
    expect(
      questionsBySheet(part.questions).map((group) => [group.sheet?.name, group.questions.map((q) => q.id)])
    ).toEqual([
      ['Sales by Region', ['a', 'b']],
      ['Trend', ['c']],
    ]);
  });

  it('lists questions from a datasource without reports under its KPIs', () => {
    const groups = questionsBySheet([
      { id: 'k', question: 'How do actuals compare?', kpis: [{ kpi_id: 'k1', datasource: 'HR Data', name: 'Actual' }] },
      { id: 's', question: 'Q', sheets: [{ sheet_id: 's1', name: 'Sheet' }] },
    ]);
    expect(groups.map((group) => [group.key, group.kpiSource])).toEqual([
      ['kpis:HR Data', 'HR Data'],
      ['s1', undefined],
    ]);
  });

  it('does not count a dropped question, and counts it again when kept', () => {
    const dropped = withQuestionDropped(part, 'a', { by: 'ana@example.com' });
    expect([dropped.answerable, dropped.total, dropped.dropped]).toEqual([1, 2, 1]);
    const kept = withQuestionDropped(dropped, 'a', null);
    expect([kept.answerable, kept.total, kept.dropped]).toEqual([2, 3, 0]);
    expect(kept.questions[0].dropped).toBeUndefined();
  });
});
