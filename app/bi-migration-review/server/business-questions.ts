/**
 * The business questions the BI reports answer (business_questions in the workflow's report). A person can drop a
 * question: dropped questions are kept in the group folder, listed, and not counted. The report counts the drops
 * saved when it was written; the App counts the drops saved now.
 */
export const BUSINESS_QUESTIONS_DROPPED_FILE = 'business-questions-dropped.json';

export type DroppedQuestion = { id: string; question?: string; by: string; at: string };
export type DroppedQuestions = { schema_version: string; dropped: DroppedQuestion[] };

export type BusinessQuestion = Record<string, unknown> & {
  id: string;
  status?: string;
  dropped?: { by?: string; at?: string };
};
export type BusinessQuestions = Record<string, unknown> & {
  answerable: number;
  total: number;
  dropped: number;
  questions: BusinessQuestion[];
};

export function parseDropped(contents: string | null): DroppedQuestions {
  try {
    const document = contents ? (JSON.parse(contents) as Partial<DroppedQuestions>) : {};
    return {
      schema_version: document.schema_version ?? '1.0',
      dropped: (document.dropped ?? []).filter((item) => typeof item?.id === 'string'),
    };
  } catch {
    return { schema_version: '1.0', dropped: [] };
  }
}

/** The dropped questions after a person drops a question, or keeps one they dropped. */
export function withDropped(
  contents: string | null,
  change: { id: string; question?: string; dropped: boolean; by: string; now: Date }
): DroppedQuestions {
  const document = parseDropped(contents);
  const others = document.dropped.filter((item) => item.id !== change.id);
  if (!change.dropped) return { ...document, dropped: others };
  return {
    ...document,
    dropped: [
      ...others,
      {
        id: change.id,
        ...(change.question ? { question: change.question } : {}),
        by: change.by,
        at: change.now.toISOString().replace(/\.\d{3}Z$/, '+00:00'),
      },
    ],
  };
}

/** The report's questions marked with the drops saved now, and counted again. */
export function questionsToShow(reported: unknown, droppedText: string | null): BusinessQuestions | null {
  if (!reported || typeof reported !== 'object') return null;
  const part = reported as Partial<BusinessQuestions>;
  const dropped = new Map(parseDropped(droppedText).dropped.map((item) => [item.id, item]));
  const questions = (part.questions ?? []).map((question) => {
    const shown: BusinessQuestion = { ...question };
    delete shown.dropped;
    const drop = dropped.get(question.id);
    return drop ? { ...shown, dropped: { by: drop.by, at: drop.at } } : shown;
  });
  const counted = questions.filter((question) => !('dropped' in question));
  return {
    ...part,
    answerable: counted.filter((question) => question.status === 'ANSWERED').length,
    total: counted.length,
    dropped: questions.length - counted.length,
    questions,
  };
}
