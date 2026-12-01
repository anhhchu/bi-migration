import { useState } from 'react';
import { Button } from '@databricks/appkit-ui/react';
import { ExternalLink, Wrench } from 'lucide-react';
import {
  DECISION_STATUS_TEXT,
  decisionFor,
  draftDecision,
  isComplete,
  pendingForRepair,
  type DecidableItem,
  type Decision,
  type DecisionInput,
  type DecisionsDocument,
} from '@/lib/decisions';

/** What the action items need to record decisions: the saved decisions and how to save one or apply them. */
export type DecisionContext = {
  decisions: DecisionsDocument;
  save: (decision: DecisionInput) => Promise<void>;
  recheck: () => Promise<{ runUrl?: string | null } | void>;
};

/** An operation field as text (fields are strings; anything else shows as empty). */
const text = (value: unknown) => (typeof value === 'string' ? value : '');

const INPUT_LABEL = {
  expression: 'Expression (Databricks SQL)',
  name: 'New name',
  filter: 'Filter (Databricks SQL condition; empty removes the filter)',
  note: 'What should Genie Code fix?',
} as const;

/** One item's decision: what was decided, and a form to decide (again). */
export function ItemDecision({
  item,
  latest,
  context,
}: {
  item: DecidableItem;
  latest: Decision | undefined;
  context: DecisionContext;
}) {
  const [open, setOpen] = useState(false);
  const [optionId, setOptionId] = useState<string | null>(null);
  const [input, setInput] = useState('');
  const [note, setNote] = useState('');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const options = item.options ?? [];
  if (!options.length) return null;
  // Work outside the workflow, also for a decision saved before its option was known as such.
  const outside = Boolean(
    latest?.outside || options.some((option) => option.outside && option.id === latest?.option_id)
  );
  const option = options.find((candidate) => candidate.id === optionId);

  const choose = (id: string) => {
    setOptionId(id);
    const picked = options.find((candidate) => candidate.id === id);
    // Start from the current value, so an expression or filter is edited rather than retyped.
    const operation = picked?.operation;
    const start =
      picked?.needs === 'expression' || picked?.needs === 'filter'
        ? text(operation?.before)
        : picked?.needs === 'name'
          ? text(operation?.measure)
          : '';
    setInput(start);
  };

  const save = async (decision: DecisionInput) => {
    setSaving(true);
    setError(null);
    try {
      await context.save(decision);
      setOpen(false);
    } catch (saveError) {
      setError(saveError instanceof Error ? saveError.message : 'The decision was not saved.');
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="action-decision">
      {latest ? (
        <p className={`action-decision__saved action-decision__saved--${latest.status.toLowerCase()}`}>
          <strong>Decided:</strong> {latest.label}
          {latest.operation?.op === 'set_measure_expression' || latest.operation?.op === 'add_measure' ? (
            <code className="action-expression">{text(latest.operation.after)}</code>
          ) : null}
          <small>
            {latest.decided_by} · {latest.decided_at.slice(0, 10)} ·{' '}
            {outside && latest.status === 'DECIDED'
              ? 'waiting on them: work outside the workflow'
              : DECISION_STATUS_TEXT[latest.status]}
            {latest.carried_from ? ` · carried from run ${latest.carried_from}` : ''}
            {latest.not_applied_reason ? ` · Why: ${latest.not_applied_reason}` : ''}
            {latest.note ? ` · Note: ${latest.note}` : ''}
          </small>
        </p>
      ) : null}
      {latest?.status === 'DRAFT_READY' ? <DraftReview item={item} decision={latest} onUse={save} /> : null}
      {open ? (
        <form
          className="action-decision__form"
          onSubmit={(event) => {
            event.preventDefault();
            if (option && isComplete(option, input)) void save(decisionFor(item, option, input, note));
          }}
        >
          <fieldset>
            <legend>Decide</legend>
            {options.map((candidate) => (
              <label key={candidate.id}>
                <input
                  type="radio"
                  name={`decision-${item.id ?? item.title}`}
                  checked={candidate.id === optionId}
                  onChange={() => choose(candidate.id)}
                />
                {candidate.label}
              </label>
            ))}
          </fieldset>
          {option?.needs ? (
            <label className="action-decision__input">
              {INPUT_LABEL[option.needs]}
              {option.needs === 'name' ? (
                <input value={input} onChange={(event) => setInput(event.target.value)} />
              ) : (
                <textarea value={input} rows={3} onChange={(event) => setInput(event.target.value)} />
              )}
            </label>
          ) : null}
          {option && option.needs !== 'note' ? (
            <label className="action-decision__input">
              Note (optional)
              <input value={note} onChange={(event) => setNote(event.target.value)} />
            </label>
          ) : null}
          {error ? <p className="action-decision__error">{error}</p> : null}
          <div className="action-decision__buttons">
            <Button type="submit" size="sm" disabled={!isComplete(option, input) || saving}>
              {saving ? 'Saving…' : 'Save decision'}
            </Button>
            <Button type="button" size="sm" variant="outline" onClick={() => setOpen(false)}>
              Cancel
            </Button>
          </div>
        </form>
      ) : (
        <Button type="button" size="sm" variant="outline" onClick={() => setOpen(true)}>
          {latest ? 'Change decision' : 'Decide'}
        </Button>
      )}
    </div>
  );
}

/** A Genie Code draft: each measure change can be used on its own; other changes are only shown. */
function DraftReview({
  item,
  decision,
  onUse,
}: {
  item: DecidableItem;
  decision: Decision;
  onUse: (decision: DecisionInput) => Promise<void>;
}) {
  const draft = decision.draft ?? {};
  return (
    <div className="action-draft">
      <strong>Genie Code draft ({draft.status ?? 'unknown'})</strong>
      {draft.notes ? <p>{draft.notes}</p> : null}
      {(draft.measures ?? []).length === 0 ? <p>The draft changes no measure.</p> : null}
      {(draft.measures ?? []).map((change) => (
        <div key={change.measure} className="action-draft__change">
          <span>{change.measure}</span>
          <code className="action-expression">{change.before ?? '(new measure)'}</code>
          <code className="action-expression">{change.after}</code>
          <Button type="button" size="sm" variant="outline" onClick={() => void onUse(draftDecision(item, change))}>
            Use this
          </Button>
        </div>
      ))}
      {(draft.other_changes ?? []).length ? (
        <p className="action-decision__error">
          The draft also changes {draft.other_changes?.join(', ')}. Those changes affect every measure, so they are not
          offered here; make them in metric-view.yaml yourself if you want them.
        </p>
      ) : null}
    </div>
  );
}

/** "Repair and recheck": shown when a saved decision changes the Metric View or asks Genie Code for a draft. */
export function RecheckBar({ context }: { context: DecisionContext }) {
  const [running, setRunning] = useState(false);
  const [result, setResult] = useState<{ runUrl?: string | null; error?: string } | null>(null);
  const pending = pendingForRepair(context.decisions);
  if (!pending.length && !result) return null;
  const drafts = pending.filter((decision) => decision.operation?.op === 'genie_draft').length;
  const start = async () => {
    setRunning(true);
    setResult(null);
    try {
      setResult((await context.recheck()) ?? {});
    } catch (error) {
      setResult({ error: error instanceof Error ? error.message : 'Repair and recheck did not start.' });
    } finally {
      setRunning(false);
    }
  };
  return (
    <div className="action-recheck">
      <p>
        {pending.length - drafts} edit(s) to apply exactly as decided
        {drafts ? ` and ${drafts} Genie Code draft request(s); drafts are shown here, not deployed` : ''}. Repair and
        recheck deploys the edits, compares the numbers again, and restores the previous Metric View if a measure that
        matched before stops matching.
      </p>
      <Button type="button" size="sm" onClick={() => void start()} disabled={running || !pending.length}>
        <Wrench className="size-4" aria-hidden="true" />
        {running ? 'Starting…' : 'Repair and recheck'}
      </Button>
      {result?.runUrl ? (
        <a href={result.runUrl} target="_blank" rel="noreferrer">
          View Job run <ExternalLink aria-hidden="true" />
        </a>
      ) : null}
      {result && !result.runUrl && !result.error ? (
        <span>Started. The report updates when the Job finishes.</span>
      ) : null}
      {result?.error ? <p className="action-decision__error">{result.error}</p> : null}
    </div>
  );
}
