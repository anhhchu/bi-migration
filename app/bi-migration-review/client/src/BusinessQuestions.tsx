import { useState } from 'react';
import { Badge, Button } from '@databricks/appkit-ui/react';
import { FoldableCard } from './FoldableCard';
import { ExternalLink, MessageSquareText } from 'lucide-react';
import { SqlBlock } from './SqlBlock';
import {
  QUESTION_STATUS,
  questionsBySheet,
  type BusinessQuestion,
  type BusinessQuestions,
  type QuestionSheet,
} from '@/lib/business-questions';
import { benchmarkCount, type GenieAgent } from '@/lib/genie-agent';

const sheetTitle = (sheet: QuestionSheet | null, kpiSource?: string) =>
  sheet
    ? [sheet.workbook, sheet.name].filter(Boolean).join(' · ') +
      (sheet.dashboards?.length ? ` (on ${sheet.dashboards.join(', ')})` : '')
    : kpiSource !== undefined
      ? `${kpiSource || 'Datasource'} · KPIs (uploaded without its reports)`
      : 'Other questions';

function QuestionRow({
  question,
  saving,
  onChange,
}: {
  question: BusinessQuestion;
  saving: boolean;
  onChange?: (question: BusinessQuestion, dropped: boolean) => void;
}) {
  const status = question.status ? QUESTION_STATUS[question.status] : null;
  const otherSheets = (question.sheets ?? []).slice(1);
  return (
    <li className="business-question">
      <div className="business-question__line">
        <span className="business-question__text">{question.question}</span>
        {status && !question.dropped ? (
          <Badge variant="outline" className={`status-badge status-badge--${status.tone}`}>
            {status.label}
          </Badge>
        ) : null}
        {onChange ? (
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="business-question__drop"
            disabled={saving}
            onClick={() => onChange(question, !question.dropped)}
          >
            {question.dropped ? 'Keep it' : 'Drop'}
          </Button>
        ) : null}
      </div>
      {question.dropped ? (
        <small className="business-question__note">
          Dropped{question.dropped.by ? ` by ${question.dropped.by}` : ''}.
        </small>
      ) : question.reason && question.status !== 'ANSWERED' ? (
        <small className="business-question__note">{question.reason}</small>
      ) : null}
      {question.phrasings?.length ? (
        <small className="business-question__note">Also asked as: {question.phrasings.join(' · ')}</small>
      ) : null}
      {question.kpis?.length ? (
        <small className="business-question__note">KPIs: {question.kpis.map((kpi) => kpi.name).join(', ')}</small>
      ) : null}
      {otherSheets.length ? (
        <small className="business-question__note">Also on: {otherSheets.map((sheet) => sheet.name).join(', ')}</small>
      ) : null}
      {question.sql ? (
        <details className="business-question__sql">
          <summary>SQL · {question.sql.trim().split('\n').length} lines</summary>
          <SqlBlock sql={question.sql} fold={false} />
        </details>
      ) : null}
    </li>
  );
}

/** Create or update the group's development Genie Agent, and open it once it exists. */
function GenieAgentActions({
  agent,
  create,
}: {
  agent?: GenieAgent | null;
  create?: () => Promise<{ runUrl?: string | null }>;
}) {
  const [state, setState] = useState<{ starting: boolean; runUrl?: string | null; error?: string }>({
    starting: false,
  });
  if (!agent && !create) return null;
  const start = create
    ? () => {
        setState({ starting: true });
        create()
          .then((started) => setState({ starting: false, runUrl: started.runUrl ?? null }))
          .catch((reason: unknown) =>
            setState({ starting: false, error: reason instanceof Error ? reason.message : 'The Job did not start.' })
          );
      }
    : undefined;
  return (
    <div className="genie-agent-actions">
      {agent ? (
        <a className="genie-agent-actions__open" href={agent.url} target="_blank" rel="noreferrer">
          Open Genie Agent <ExternalLink aria-hidden="true" />
        </a>
      ) : null}
      {start ? (
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={state.starting || state.runUrl !== undefined}
          onClick={start}
        >
          {agent ? 'Update Genie Agent' : 'Create Genie Agent'}
        </Button>
      ) : null}
      {state.runUrl ? (
        <a href={state.runUrl} target="_blank" rel="noreferrer">
          Started · View Job run <ExternalLink aria-hidden="true" />
        </a>
      ) : null}
      {state.error ? (
        <small role="alert" className="business-questions__error">
          {state.error}
        </small>
      ) : null}
    </div>
  );
}

/** The questions the BI reports answer, by sheet, with whether each runs on the Metric View. A person can drop a
 * question nobody asks: it stays listed under Dropped and is not counted. */
export function BusinessQuestionsCard({
  part,
  onDrop,
  agent,
  onCreateAgent,
}: {
  part: BusinessQuestions;
  onDrop?: (question: BusinessQuestion, dropped: boolean) => Promise<void>;
  // The group's development Genie Agent, and how to create or update it (a Job run).
  agent?: GenieAgent | null;
  onCreateAgent?: () => Promise<{ runUrl?: string | null }>;
}) {
  const [saving, setSaving] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const listed = part.questions.filter((question) => !question.dropped);
  const dropped = part.questions.filter((question) => question.dropped);
  const change = onDrop
    ? (question: BusinessQuestion, drop: boolean) => {
        setSaving(question.id);
        setError(null);
        onDrop(question, drop)
          .catch((reason: unknown) =>
            setError(reason instanceof Error ? reason.message : 'The question was not saved.')
          )
          .finally(() => setSaving(null));
      }
    : undefined;
  return (
    <FoldableCard
      id="business-questions"
      className="review-evidence-card"
      title={
        <>
          <MessageSquareText className="size-5" aria-hidden="true" />
          Business questions · {part.answerable} of {part.total} answerable
        </>
      }
      actions={<GenieAgentActions agent={agent} create={onCreateAgent} />}
    >
      <div className="business-questions">
        <p className="business-questions__intro">
          What people read each report sheet to answer, with SQL on the Metric View. A question is answerable when its
          SQL runs and returns rows; they are rechecked after every build and Repair and recheck. A datasource uploaded
          without its reports has no sheets, so its questions come from the KPIs it defines.
        </p>
        {agent ? (
          <p className="business-questions__intro">
            Development Genie Agent{agent.title ? ` "${agent.title}"` : ''}: this Metric View, with{' '}
            {agent.benchmark_questions ?? 0} benchmark questions
            {agent.updated_at ? `, updated ${agent.updated_at.slice(0, 10)}` : ''}
            {agent.updated_by ? ` by ${agent.updated_by}` : ''}. Update it after the questions change.
            {agent.note ? ` ${agent.note}` : ''}
          </p>
        ) : onCreateAgent ? (
          <p className="business-questions__intro">
            Create Genie Agent makes a development Genie Agent on this Metric View, with {benchmarkCount(part)}{' '}
            benchmark questions: each answerable question people kept, in all its wordings. The link appears here when
            its Job run finishes (reload the page).
          </p>
        ) : null}
        {error ? (
          <p role="alert" className="business-questions__error">
            {error}
          </p>
        ) : null}
        {questionsBySheet(listed).map((group) => (
          <section key={group.key} className="business-questions__sheet">
            <h4>{sheetTitle(group.sheet, group.kpiSource)}</h4>
            <ul>
              {group.questions.map((question) => (
                <QuestionRow key={question.id} question={question} saving={saving === question.id} onChange={change} />
              ))}
            </ul>
          </section>
        ))}
        {dropped.length ? (
          <details className="business-questions__list">
            <summary>Dropped · {dropped.length}</summary>
            <ul>
              {dropped.map((question) => (
                <QuestionRow key={question.id} question={question} saving={saving === question.id} onChange={change} />
              ))}
            </ul>
          </details>
        ) : null}
      </div>
    </FoldableCard>
  );
}
