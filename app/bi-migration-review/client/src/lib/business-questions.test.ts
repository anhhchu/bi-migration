import { describe, expect, it } from 'vitest';
import {
  questionsBySheet,
  questionsByWorkbook,
  questionsWaitingOn,
  withQuestionDropped,
  type BusinessQuestions,
} from './business-questions';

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

  it('groups questions by workbook with its dashboards, waiting ones first, and KPI questions by datasource', () => {
    const groups = questionsByWorkbook([
      {
        id: '1',
        question: 'Sales by region?',
        status: 'ANSWERED',
        sheets: [{ sheet_id: 's1', workbook: 'Finance', dashboards: ['Exec'] }],
      },
      {
        id: '2',
        question: 'Top employees?',
        status: 'WAITING',
        waiting_on: ['Metrics_Employee'],
        sheets: [{ sheet_id: 's2', workbook: 'Finance', dashboards: ['People', 'Exec'] }],
      },
      {
        id: '3',
        question: 'Revenue by unit?',
        status: 'ANSWERED',
        kpis: [{ kpi_id: 'k1', datasource: 'Financial Performance', name: 'Revenue' }],
      },
    ]);
    expect(
      groups.map((group) => [group.title, group.dashboards, group.questions.map((question) => question.id)])
    ).toEqual([
      ['Finance', ['Exec', 'People'], ['2', '1']],
      ['Financial Performance · KPIs (uploaded without its reports)', [], ['3']],
    ]);
    expect(groups[1].kpis).toBe(true);
  });

  it('counts the waiting questions that need each left-out field', () => {
    const waiting = questionsWaitingOn([
      { id: '1', question: 'a', status: 'WAITING', waiting_on: ['Metrics_Employee'] },
      { id: '2', question: 'b', status: 'WAITING', waiting_on: ['Metrics  Employee'.replace('  ', '_')] },
      { id: '3', question: 'c', status: 'WAITING', waiting_on: ['Age (bin)'], dropped: { by: 'x' } },
      { id: '4', question: 'd', status: 'ANSWERED', waiting_on: ['Age (bin)'] },
    ]);
    expect([...waiting.entries()]).toEqual([['metrics_employee', 2]]);
  });
});
