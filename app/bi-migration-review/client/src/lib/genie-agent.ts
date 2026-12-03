import type { BusinessQuestions } from './business-questions';

/** The group's development Genie Agent (genie-agent.json, written by the Datasource Genie Agent Job). */
export type GenieAgent = {
  space_id: string;
  url: string;
  title?: string;
  benchmark_questions?: number;
  business_questions?: number;
  updated_by?: string;
  updated_at?: string;
  note?: string;
};

/** How many benchmark questions creating the Agent now gives: every wording of each answerable question people kept. */
export function benchmarkCount(part: BusinessQuestions): number {
  return part.questions
    .filter((question) => question.status === 'ANSWERED' && question.sql && !question.dropped)
    .reduce((total, question) => total + 1 + (question.phrasings?.length ?? 0), 0);
}
