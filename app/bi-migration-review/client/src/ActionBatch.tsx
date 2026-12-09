import { Fragment, useState, type ReactNode } from 'react';
import { Button } from '@databricks/appkit-ui/react';
import { ItemDecision, type ColumnChoice, type DecisionContext } from './ActionDecisions';
import {
  DECISION_STATUS_TEXT,
  decisionFor,
  isUndo,
  undoDecision,
  type DecidableItem,
  type Decision,
} from '@/lib/decisions';
import { isOneClick, shortLabel } from '@/lib/batches';

/** A review item as a row of a table of items that ask the same question. */
export type BatchRow = DecidableItem & {
  id?: string;
  detail: string;
  // Where the field stands (Left out of the Metric View; Built, but different from Tableau's formula).
  situation?: string;
  blocking?: boolean;
  settled?: boolean;
};

// Rows shown before "Show N more".
const SHOWN = 6;

function RowNames({ names, title }: { names?: string[]; title: string }) {
  const [open, setOpen] = useState(false);
  const list = names?.length ? names : [title];
  return (
    <div className="action-batch__names">
      <strong>{list[0]}</strong>
      {list.length > 1 ? (
        <>
          {' '}
          <button type="button" className="link-button" aria-expanded={open} onClick={() => setOpen(!open)}>
            {open ? 'fewer' : `and ${list.length - 1} more`}
          </button>
          {open ? (
            <div className="action-names">
              {list.slice(1).map((name) => (
                <span key={name}>{name}</span>
              ))}
            </div>
          ) : null}
        </>
      ) : null}
    </div>
  );
}

/** Why the item is here: two lines until opened. */
function Why({ text }: { text: string }) {
  const [open, setOpen] = useState(false);
  const long = text.length > 140;
  return (
    <div className="action-batch__why">
      <span
        className={long && !open ? 'action-batch__why-text action-batch__why-text--clamp' : 'action-batch__why-text'}
      >
        {text}
      </span>
      {long ? (
        <button type="button" className="link-button" onClick={() => setOpen(!open)}>
          {open ? 'less' : 'more'}
        </button>
      ) : null}
    </div>
  );
}

/** Items that ask the same question, in one table: a row per item with its own answer, and one click to give every
 * open row the same answer. Each row is saved as its own decision, as on its own; an answer that needs words (a note,
 * an expression) opens its form in the row. */
export function ItemBatch({
  items,
  latest,
  context,
  onMap,
  extra,
  columns,
}: {
  items: BatchRow[];
  // The columns an answer that names a column picks from.
  columns?: ColumnChoice[];
  latest: (item: BatchRow) => Decision | undefined;
  context: DecisionContext;
  onMap?: (item: BatchRow) => void;
  // Shown under a row's names (how many business questions need it).
  extra?: (item: BatchRow) => ReactNode;
}) {
  const [editing, setEditing] = useState<{ id: string; option: string } | null>(null);
  const [saving, setSaving] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [showAll, setShowAll] = useState(false);
  const first = items[0];
  const options = first.options ?? [];
  // The answer a row holds now: its latest decision, unless that was undone or replaced.
  const chosen = (item: BatchRow) => {
    const decision = latest(item);
    return decision && !isUndo(decision) && decision.status !== 'REVERTED' ? decision : undefined;
  };
  const saveAll = async (key: string, decisions: ReturnType<typeof decisionFor>[]) => {
    if (!decisions.length) return;
    setSaving(key);
    setError(null);
    try {
      if (context.saveMany) await context.saveMany(decisions);
      else for (const decision of decisions) await context.save(decision);
    } catch (saveError) {
      setError(saveError instanceof Error ? saveError.message : 'The decisions were not saved.');
    } finally {
      setSaving(null);
    }
  };
  const answer = (item: BatchRow, optionId: string) => {
    const option = item.options?.find((candidate) => candidate.id === optionId);
    return option ? decisionFor(item, option, '', '') : null;
  };
  const openRows = items.filter((item) => !item.settled);
  const fields = items.reduce((total, item) => total + (item.names?.length ?? 1), 0);
  const shown = showAll ? items : items.slice(0, SHOWN);
  return (
    <li className="action-batch">
      <div className="action-batch__head">
        <div>
          <span className="action-batch__count">
            {items.length} items{fields > items.length ? ` · ${fields} fields` : ''}
          </span>
          <h5>
            {first.situation && first.question ? (
              <>
                {first.situation}: {first.question.charAt(0).toLowerCase() + first.question.slice(1)}
              </>
            ) : (
              first.question
            )}
          </h5>
        </div>
        {openRows.length > 1 ? (
          <div className="action-batch__all">
            {options.filter(isOneClick).map((option) => (
              <Button
                key={option.id}
                type="button"
                size="sm"
                variant="outline"
                disabled={saving !== null}
                onClick={() =>
                  void saveAll(
                    `all:${option.id}`,
                    openRows
                      .filter((item) => chosen(item)?.option_id !== option.id)
                      .map((item) => answer(item, option.id))
                      .filter((decision) => decision !== null)
                  )
                }
              >
                {saving === `all:${option.id}` ? 'Saving…' : `${shortLabel(option.label)} for all ${openRows.length}`}
              </Button>
            ))}
          </div>
        ) : null}
      </div>
      {options.some((option) => option.effect) ? (
        <ul className="action-batch__effects">
          {options.map((option) =>
            option.effect ? (
              <li key={option.id}>
                <strong>{shortLabel(option.label)}:</strong> {option.effect}
              </li>
            ) : null
          )}
        </ul>
      ) : null}
      {error ? <p className="action-decision__error">{error}</p> : null}
      <table className="action-batch__table">
        <thead>
          <tr>
            <th>Field</th>
            <th>Why</th>
            <th>Your answer</th>
          </tr>
        </thead>
        <tbody>
          {shown.map((item) => {
            const key = item.id ?? item.title;
            const decided = chosen(item);
            const last = latest(item);
            const canUndo = Boolean(last) && !isUndo(last) && last?.status !== 'REVERTED';
            return (
              <Fragment key={key}>
                <tr className={item.settled ? 'action-batch__row action-batch__row--settled' : 'action-batch__row'}>
                  <td>
                    <RowNames names={item.names} title={item.title} />
                    {item.blocking && !item.settled ? (
                      <span className="action-batch__blocking">Blocks the release gate</span>
                    ) : null}
                    {extra?.(item)}
                  </td>
                  <td>
                    <Why text={item.detail} />
                  </td>
                  <td>
                    <div className="action-batch__answers" role="group" aria-label={`Answer for ${item.title}`}>
                      {(item.options ?? []).map((option) => (
                        <button
                          key={option.id}
                          type="button"
                          aria-pressed={decided?.option_id === option.id}
                          className={
                            decided?.option_id === option.id
                              ? 'action-batch__answer action-batch__answer--on'
                              : 'action-batch__answer'
                          }
                          title={option.effect}
                          disabled={saving !== null}
                          onClick={() => {
                            if (isOneClick(option)) {
                              const decision = answer(item, option.id);
                              if (decision && decided?.option_id !== option.id) void saveAll(key, [decision]);
                            } else if (option.action === 'map') onMap?.(item);
                            else setEditing({ id: key, option: option.id });
                          }}
                        >
                          {shortLabel(option.label)}
                        </button>
                      ))}
                    </div>
                    {last ? (
                      <small className="action-batch__state">
                        {saving === key
                          ? 'Saving…'
                          : `${isUndo(last) ? 'Undone' : DECISION_STATUS_TEXT[last.status]} · ${last.decided_by.split('@')[0]}, ${last.decided_at.slice(0, 10)}`}
                        {canUndo && last ? (
                          <>
                            {' · '}
                            <button
                              type="button"
                              className="link-button"
                              disabled={saving !== null}
                              onClick={() => void saveAll(key, [undoDecision(item, last)])}
                            >
                              Undo
                            </button>
                          </>
                        ) : null}
                      </small>
                    ) : null}
                  </td>
                </tr>
                {editing?.id === key ? (
                  <tr className="action-batch__form">
                    <td colSpan={3}>
                      <ItemDecision
                        item={item}
                        latest={last}
                        context={context}
                        onMap={onMap ? () => onMap(item) : undefined}
                        startWith={editing.option}
                        onClose={() => setEditing(null)}
                        columns={columns}
                      />
                    </td>
                  </tr>
                ) : null}
              </Fragment>
            );
          })}
        </tbody>
      </table>
      {items.length > SHOWN && !showAll ? (
        <button type="button" className="link-button action-batch__more" onClick={() => setShowAll(true)}>
          Show {items.length - SHOWN} more
        </button>
      ) : null}
    </li>
  );
}
