/**
 * The development Genie Agent of a semantic group (genie-agent.json in the group folder), written by the Datasource
 * Genie Agent Job: its Metric View, with the group's business questions as benchmark questions. The App links to it.
 */
export const GENIE_AGENT_FILE = 'genie-agent.json';

export type GenieAgent = {
  space_id: string;
  url: string;
  title?: string;
  metric_view_fqn?: string;
  benchmark_questions?: number;
  business_questions?: number;
  created_by?: string;
  created_at?: string;
  updated_by?: string;
  updated_at?: string;
  note?: string;
};

/** The group's Agent, or null when none was created (or the file cannot be read). */
export function parseGenieAgent(contents: string | null): GenieAgent | null {
  if (!contents) return null;
  try {
    const agent = JSON.parse(contents) as Partial<GenieAgent>;
    return typeof agent.space_id === 'string' && typeof agent.url === 'string' && agent.url.startsWith('https://')
      ? (agent as GenieAgent)
      : null;
  } catch {
    return null;
  }
}
