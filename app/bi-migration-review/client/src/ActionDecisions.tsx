import { useState } from 'react';
import { Button } from '@databricks/appkit-ui/react';
import { ExternalLink, Wrench } from 'lucide-react';
import { SqlBlock } from './SqlBlock';
import {
  DECISION_STATUS_TEXT,
  decisionFor,
  draftDecision,
  isComplete,
  isUndo,
  pendingForRepair,
  supersededEdit,
  undoDecision,
  type DecidableItem,
  type Decision,
  type DecisionInput,
  type DecisionsDocument,
  type Listed,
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
  onMap,
}: {
  item: DecidableItem;
  latest: Decision | undefined;
  context: DecisionContext;
  /** Opens Table mapping where the item is about: a "map" answer is made there, not saved as a decision. */
  onMap?: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [optionId, setOptionId] = useState<string | null>(null);
  const [input, setInput] = useState('');
  const [note, setNote] = useState('');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const options = item.options ?? [];
  if (!options.length && !latest) return null;
  // An applied edit this decision replaces: the next Repair and recheck puts it back first.
  const reverts = latest && latest.status === 'DECIDED' ? supersededEdit(context.decisions, latest) : null;
  const canUndo = Boolean(latest) && !isUndo(latest) && latest?.status !== 'REVERTED';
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
          <strong>{isUndo(latest) ? 'Undone:' : 'Decided:'}</strong>{' '}
          {isUndo(latest) ? latest.label.replace(/^Undo: /, '') : latest.label}
          {['set_measure_expression', 'add_measure', 'add_dimension'].includes(latest.operation?.op ?? '') ? (
            <code className="action-expression">{text(latest.operation?.after)}</code>
          ) : null}
          <small>
            {latest.decided_by} · {latest.decided_at.slice(0, 10)} ·{' '}
            {outside && latest.status === 'DECIDED'
              ? 'waiting on them: work outside the workflow'
              : DECISION_STATUS_TEXT[latest.status]}
            {latest.carried_from ? ` · carried from run ${latest.carried_from}` : ''}
            {latest.not_applied_reason ? ` · Why: ${latest.not_applied_reason}` : ''}
            {latest.note ? ` · Note: ${latest.note}` : ''}
            {reverts ? ` · Repair and recheck first puts back what "${reverts.label}" changed` : ''}
            {isUndo(latest) && !reverts && latest.status === 'DECIDED' ? ' · the item is open again' : ''}
          </small>
        </p>
      ) : null}
      {latest?.status === 'DRAFT_READY' ? <DraftReview item={item} decision={latest} onUse={save} /> : null}
      {open ? (
        <form
          className="action-decision__form"
          onSubmit={(event) => {
            event.preventDefault();
            if (option?.action === 'map') {
              setOpen(false);
              onMap?.();
            } else if (option && isComplete(option, input)) void save(decisionFor(item, option, input, note));
          }}
        >
          <fieldset>
            {/* The item shows its question above; screen readers hear it with the answers. */}
            <legend className={item.question ? 'sr-only' : undefined}>{item.question ?? 'Decide'}</legend>
            {options.map((candidate) => (
              <label key={candidate.id}>
                <input
                  type="radio"
                  name={`decision-${item.id ?? item.title}`}
                  checked={candidate.id === optionId}
                  onChange={() => choose(candidate.id)}
                />
                <span>
                  {candidate.label}
                  {candidate.effect ? <small className="action-decision__effect">{candidate.effect}</small> : null}
                </span>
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
          {option && option.needs !== 'note' && option.action !== 'map' ? (
            <label className="action-decision__input">
              Note (optional)
              <input value={note} onChange={(event) => setNote(event.target.value)} />
            </label>
          ) : null}
          {error ? <p className="action-decision__error">{error}</p> : null}
          <div className="action-decision__buttons">
            {option?.action === 'map' ? (
              <Button type="submit" size="sm" disabled={!onMap}>
                Open Table mapping
              </Button>
            ) : (
              <Button type="submit" size="sm" disabled={!isComplete(option, input) || saving}>
                {saving ? 'Saving…' : 'Save decision'}
              </Button>
            )}
            <Button type="button" size="sm" variant="outline" onClick={() => setOpen(false)}>
              Cancel
            </Button>
          </div>
        </form>
      ) : (
        <div className="action-decision__buttons">
          {options.length ? (
            <Button type="button" size="sm" variant="outline" onClick={() => setOpen(true)}>
              {latest && !isUndo(latest) ? 'Change decision' : 'Decide'}
            </Button>
          ) : null}
          {canUndo && latest ? (
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={saving}
              onClick={() => void save(undoDecision(item, latest))}
            >
              {saving ? 'Saving…' : 'Undo'}
            </Button>
          ) : null}
        </div>
      )}
      {error && !open ? <p className="action-decision__error">{error}</p> : null}
    </div>
  );
}

/** What Genie Code did with a request, in plain words (its patch status). */
const SUGGESTION_STATUS: Record<string, string> = {
  APPLIED: 'Genie Code suggests this fix',
  NOOP: 'Genie Code found nothing to change',
  UNRESOLVABLE: "Genie Code couldn't suggest a fix",
};

/** Genie Code's suggested fix (a draft): each field change can be used on its own; other changes are only shown. */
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
      <strong>{SUGGESTION_STATUS[draft.status ?? ''] ?? 'Genie Code suggested a fix'}</strong>
      {draft.notes ? <p>{draft.notes}</p> : null}
      {(draft.measures ?? []).length === 0 && draft.status === 'APPLIED' ? (
        <p>It changes nothing you can use here.</p>
      ) : null}
      {(draft.measures ?? []).map((change) => (
        <div key={change.measure} className="action-draft__change">
          <span>{change.measure}</span>
          <SqlBlock sql={change.before ?? (change.section === 'dimensions' ? '(new dimension)' : '(new measure)')} />
          <SqlBlock sql={change.after} />
          <Button type="button" size="sm" variant="outline" onClick={() => void onUse(draftDecision(item, change))}>
            Use this
          </Button>
        </div>
      ))}
      {(draft.other_changes ?? []).length ? (
        <p className="action-decision__error">
          It also changes {draft.other_changes?.join(', ')}, which affects every measure, so that part is not offered
          here.
        </p>
      ) : null}
    </div>
  );
}

/** "Repair and recheck": always shown under Human review; it runs when a saved decision changes the Metric View, asks
 * Genie Code for a draft, or changes or undoes an edit that was applied. */
export function RecheckBar({ context, listed }: { context: DecisionContext; listed: Listed }) {
  const [running, setRunning] = useState(false);
  const [result, setResult] = useState<{ runUrl?: string | null; error?: string } | null>(null);
  // Only decisions on items the report lists: Repair and recheck sets aside the others.
  const pending = pendingForRepair(context.decisions, listed);
  const drafts = pending.filter((decision) => decision.operation?.op === 'genie_draft').length;
  const reverts = pending.filter((decision) => supersededEdit(context.decisions, decision)).length;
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
      {pending.length ? (
        <p>
          {pending.length} decision(s) to apply
          {reverts ? ` (${reverts} first undo an earlier edit)` : ''}. Repair and recheck applies them and compares the
          numbers again.
          {drafts ? ` Genie Code suggests ${drafts} fix(es); you review them here before anything changes.` : ''}
        </p>
      ) : (
        <p>Nothing to apply yet. Decisions that change the Metric View are applied here.</p>
      )}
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
