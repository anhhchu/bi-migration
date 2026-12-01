import { z } from 'zod';

/**
 * People's decisions on a semantic group's action items: groups/<group>/decisions.json.
 *
 * The App appends one decision per answer (the latest one for an item wins) as the signed-in user; the semantic
 * repair Job, in decisions mode, applies their Metric View edits exactly as written and records each outcome.
 * The format is shared with workflows/semantic-migration/src/datasource_semantic_migration/decisions.py.
 */
export const DECISIONS_FILE = 'decisions.json';

const name = z.string().trim().min(1).max(300);
const expression = z.string().trim().min(1).max(20000);

/** The Metric View edits a decision can make, plus a request for a Genie Code draft (never deployed as is). */
export const operationSchema = z.discriminatedUnion('op', [
  z.object({
    op: z.literal('set_measure_expression'),
    measure: name,
    before: z.string().max(20000),
    after: expression,
  }),
  z.object({ op: z.literal('add_measure'), measure: name, after: expression }),
  z.object({ op: z.literal('remove_field'), name, before: z.string().max(20000).optional() }),
  z.object({ op: z.literal('rename_measure'), measure: name, after_name: name }),
  z.object({ op: z.literal('set_filter'), before: z.string().max(20000), after: z.string().trim().max(20000) }),
  z.object({ op: z.literal('genie_draft'), measures: z.array(z.string().max(300)).max(50) }),
]);

export const decisionInputSchema = z
  .object({
    item_id: z.string().min(1).max(200),
    kind: z.string().min(1).max(100),
    names: z.array(name).min(1).max(500),
    option_id: z.string().min(1).max(100),
    label: z.string().min(1).max(500),
    operation: operationSchema.nullable(),
    note: z.string().trim().max(4000).default(''),
    // Work the person does outside the workflow: the item stays open until a later run no longer reports it.
    outside: z.boolean().default(false),
  })
  .refine((decision) => decision.operation?.op !== 'genie_draft' || decision.note.length > 0, {
    message: 'Say what Genie Code should fix in the note.',
    path: ['note'],
  });

export type DecisionInput = z.infer<typeof decisionInputSchema>;
export type Decision = DecisionInput & {
  id: string;
  decided_by: string;
  decided_at: string;
  status: 'DECIDED' | 'APPLIED' | 'ROLLED_BACK' | 'STALE' | 'DRAFT_READY';
  draft?: { measures?: Array<{ measure: string; before: string | null; after: string }>; other_changes?: string[] };
};
export type DecisionsDocument = { schema_version: string; decisions: Decision[] };

export function parseDecisions(contents: string | null): DecisionsDocument {
  if (!contents) return { schema_version: '1.0', decisions: [] };
  const document = JSON.parse(contents) as Partial<DecisionsDocument>;
  return { schema_version: document.schema_version ?? '1.0', decisions: document.decisions ?? [] };
}

/** The document with one more decision; earlier decisions stay as history, and the latest one for an item wins. */
export function appendDecision(
  document: DecisionsDocument,
  input: DecisionInput,
  who: { id: string; decidedBy: string; now: Date }
): DecisionsDocument {
  const decision: Decision = {
    ...input,
    id: who.id,
    decided_by: who.decidedBy,
    decided_at: who.now.toISOString().replace(/\.\d{3}Z$/, '+00:00'),
    status: 'DECIDED',
  };
  return { ...document, decisions: [...document.decisions, decision] };
}

/** Latest decision per item id. */
export function latestDecisions(document: DecisionsDocument): Map<string, Decision> {
  const latest = new Map<string, Decision>();
  for (const decision of document.decisions) latest.set(decision.item_id, decision);
  return latest;
}

/** Whether "Repair and recheck" has anything to do: an edit to apply or a Genie Code draft to request. */
export function hasWorkForRepair(document: DecisionsDocument): boolean {
  return [...latestDecisions(document).values()].some(
    (decision) => decision.status === 'DECIDED' && decision.operation !== null
  );
}
