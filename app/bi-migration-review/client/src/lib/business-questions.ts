/** The business questions the BI reports answer (business_questions in the workflow's report, report version 6). */
export type QuestionStatus = 'ANSWERED' | 'NO_ROWS' | 'FAILED' | 'WAITING' | 'NOT_ANSWERABLE';

export type QuestionSheet = { sheet_id: string; workbook?: string; name?: string; dashboards?: string[] };

// A KPI of a datasource uploaded without its reports: its questions come from its KPIs.
export type QuestionKpi = { kpi_id: string; datasource?: string; name: string };

export type BusinessQuestion = {
  id: string;
  question: string;
  phrasings?: string[];
  sheets?: QuestionSheet[];
  kpis?: QuestionKpi[];
  sql?: string;
  status?: QuestionStatus;
  reason?: string;
  row_count?: number;
  waiting_on?: string[];
  // Set when a person dropped it: listed, not counted, not a Genie Agent benchmark.
  dropped?: { by?: string; at?: string };
};

export type BusinessQuestions = {
  answerable: number;
  total: number;
  dropped: number;
  checked_at?: string;
  questions: BusinessQuestion[];
};

export const QUESTION_STATUS: Record<
  QuestionStatus,
  { label: string; tone: 'success' | 'warning' | 'danger' | 'neutral' }
> = {
  ANSWERED: { label: 'Answerable', tone: 'success' },
  NO_ROWS: { label: 'No rows', tone: 'warning' },
  FAILED: { label: 'SQL fails', tone: 'danger' },
  WAITING: { label: 'Waiting for a field', tone: 'warning' },
  NOT_ANSWERABLE: { label: 'Not answerable', tone: 'neutral' },
};

/** The questions by the sheet they come from (the first one when several sheets share a question), or by the
 * datasource whose KPIs they ask about, in report order. */
export function questionsBySheet(
  questions: BusinessQuestion[]
): Array<{ key: string; sheet: QuestionSheet | null; kpiSource?: string; questions: BusinessQuestion[] }> {
  const groups = new Map<
    string,
    { key: string; sheet: QuestionSheet | null; kpiSource?: string; questions: BusinessQuestion[] }
  >();
  for (const question of questions) {
    const sheet = question.sheets?.[0] ?? null;
    const kpiSource = sheet ? undefined : (question.kpis?.[0]?.datasource ?? (question.kpis?.length ? '' : undefined));
    const key = sheet ? sheet.sheet_id : kpiSource !== undefined ? `kpis:${kpiSource}` : '';
    const group = groups.get(key) ?? { key, sheet, kpiSource, questions: [] };
    group.questions.push(question);
    groups.set(key, group);
  }
  return [...groups.values()];
}

/** The questions after a person drops one (or keeps one they dropped), counted again. */
export function withQuestionDropped(
  part: BusinessQuestions,
  id: string,
  dropped: { by?: string; at?: string } | null
): BusinessQuestions {
  const questions = part.questions.map((question) => {
    if (question.id !== id) return question;
    const changed = { ...question };
    delete changed.dropped;
    return dropped ? { ...changed, dropped } : changed;
  });
  const counted = questions.filter((question) => !question.dropped);
  return {
    ...part,
    questions,
    answerable: counted.filter((question) => question.status === 'ANSWERED').length,
    total: counted.length,
    dropped: questions.length - counted.length,
  };
}
