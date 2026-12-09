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

export type QuestionGroup = {
  key: string;
  // The workbook the questions come from, or the datasource whose KPIs they ask about.
  title: string;
  kpis: boolean;
  dashboards: string[];
  questions: BusinessQuestion[];
};

/** The questions by workbook (most cover several sheets, so a sheet heading would repeat per question), or by the
 * datasource whose KPIs they ask about; in each, the ones that need attention (waiting, failing) first. */
export function questionsByWorkbook(questions: BusinessQuestion[]): QuestionGroup[] {
  const groups = new Map<string, QuestionGroup>();
  for (const question of questions) {
    const sheet = question.sheets?.[0];
    const kpiSource = question.kpis?.[0]?.datasource;
    const key = sheet
      ? `workbook:${sheet.workbook ?? ''}`
      : question.kpis?.length
        ? `kpis:${kpiSource ?? ''}`
        : 'other';
    const title = sheet
      ? sheet.workbook || 'Workbook'
      : question.kpis?.length
        ? `${kpiSource || 'Datasource'} · KPIs (uploaded without its reports)`
        : 'Other questions';
    const group = groups.get(key) ?? {
      key,
      title,
      kpis: !sheet && Boolean(question.kpis?.length),
      dashboards: [],
      questions: [],
    };
    for (const dashboard of (question.sheets ?? []).flatMap((item) => item.dashboards ?? [])) {
      if (!group.dashboards.includes(dashboard)) group.dashboards.push(dashboard);
    }
    group.questions.push(question);
    groups.set(key, group);
  }
  const attention = (question: BusinessQuestion) => (question.status === 'ANSWERED' ? 1 : 0);
  return [...groups.values()].map((group) => ({
    ...group,
    questions: [...group.questions].sort((left, right) => attention(left) - attention(right)),
  }));
}

/** Left-out fields that answerable-in-waiting questions need, with how many questions wait on each (by name key). */
export function questionsWaitingOn(questions: BusinessQuestion[] | undefined): Map<string, number> {
  const waiting = new Map<string, number>();
  for (const question of questions ?? []) {
    if (question.dropped || question.status !== 'WAITING') continue;
    for (const name of question.waiting_on ?? []) {
      const key = name.split(/\s+/).join(' ').trim().toLowerCase();
      waiting.set(key, (waiting.get(key) ?? 0) + 1);
    }
  }
  return waiting;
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
