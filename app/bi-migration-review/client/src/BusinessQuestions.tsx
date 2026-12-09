import { useState } from 'react';
import { Badge, Button } from '@databricks/appkit-ui/react';
import { ExternalLink, Sparkles } from 'lucide-react';
import { SqlBlock } from './SqlBlock';
import {
  QUESTION_STATUS,
  questionsByWorkbook,
  type BusinessQuestion,
  type BusinessQuestions,
} from '@/lib/business-questions';
import { benchmarkCount, type GenieAgent } from '@/lib/genie-agent';

function QuestionRow({
  question,
  saving,
  onChange,
  onOpenNeeds,
}: {
  question: BusinessQuestion;
  saving: boolean;
  onChange?: (question: BusinessQuestion, dropped: boolean) => void;
  // Opens the Needs you tab, where the left-out field a waiting question needs is decided.
  onOpenNeeds?: () => void;
}) {
  const status = question.status ? QUESTION_STATUS[question.status] : null;
  const dashboards = [...new Set((question.sheets ?? []).flatMap((sheet) => sheet.dashboards ?? []))];
  const sheets = (question.sheets ?? []).map((sheet) => sheet.name).filter(Boolean);
  const wordings = question.phrasings?.length ?? 0;
  // Where people see it: its dashboards, else its sheets, or the KPIs it asks about.
  const where = dashboards.length
    ? `On ${dashboards.join(', ')}`
    : sheets.length
      ? `From ${sheets.join(', ')}`
      : question.kpis?.length
        ? `KPIs: ${question.kpis.map((kpi) => kpi.name).join(', ')}`
        : null;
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
        <small className="business-question__note">
          {question.reason}
          {question.status === 'WAITING' && question.waiting_on?.length && onOpenNeeds ? (
            <>
              {' '}
              <button type="button" className="link-button" onClick={onOpenNeeds}>
                Decide it in Needs you
              </button>
            </>
          ) : null}
        </small>
      ) : null}
      {where ? <small className="business-question__note">{where}</small> : null}
      {question.sql || wordings ? (
        <details className="business-question__sql">
          <summary>
            {[question.sql ? 'SQL' : null, wordings ? `${wordings} other wording${wordings === 1 ? '' : 's'}` : null]
              .filter(Boolean)
              .join(' and ')}
          </summary>
          {wordings ? (
            <p className="business-question__note">Also asked as: {question.phrasings?.join(' · ')}</p>
          ) : null}
          {question.sql ? <SqlBlock sql={question.sql} fold={false} /> : null}
        </details>
      ) : null}
    </li>
  );
}

/** Create or update the group's development Genie Agent, and open it once it exists. */
function GenieAgentBox({
  agent,
  benchmarks,
  create,
}: {
  agent?: GenieAgent | null;
  benchmarks: number;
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
  // The questions changed since the Agent was made (a question dropped, kept, or newly answerable).
  const changed = agent && agent.benchmark_questions !== undefined && agent.benchmark_questions !== benchmarks;
  return (
    <div className="genie-agent-box">
      <span className="genie-agent-box__icon" aria-hidden="true">
        <Sparkles className="size-4" />
      </span>
      <div className="genie-agent-box__text">
        {agent ? (
          <>
            <strong>{agent.title ?? 'Development Genie Agent'}</strong>
            <small>
              {agent.benchmark_questions ?? 0} benchmark questions
              {agent.updated_at ? ` · updated ${agent.updated_at.slice(0, 10)}` : ''}
              {agent.updated_by ? ` by ${agent.updated_by}` : ''}.
              {changed ? ` The questions changed since: updating gives ${benchmarks}.` : ''}
              {agent.note ? ` ${agent.note}` : ''}
            </small>
          </>
        ) : (
          <>
            <strong>Try it in Genie</strong>
            <small>
              Create Genie Agent makes a development Genie Agent on this Metric View, with {benchmarks} benchmark
              questions: each answerable question people kept, in all its wordings. You can do it now; it doesn&apos;t
              wait for sign-off. It is a Job run of a few minutes; the link appears here when it finishes (reload the
              page).
            </small>
          </>
        )}
        {state.error ? (
          <small role="alert" className="business-questions__error">
            {state.error}
          </small>
        ) : null}
      </div>
      <div className="genie-agent-box__actions">
        {agent ? (
          <a href={agent.url} target="_blank" rel="noreferrer">
            Open Genie Agent <ExternalLink aria-hidden="true" />
          </a>
        ) : null}
        {state.runUrl ? (
          <a href={state.runUrl} target="_blank" rel="noreferrer">
            View Job run <ExternalLink aria-hidden="true" />
          </a>
        ) : null}
        {start && (!agent || changed) ? (
          <Button
            type="button"
            size="sm"
            variant={agent ? 'outline' : 'default'}
            disabled={state.starting || state.runUrl !== undefined || benchmarks === 0}
            onClick={start}
          >
            {state.starting || state.runUrl !== undefined
              ? 'Creating…'
              : agent
                ? 'Update Genie Agent'
                : 'Create Genie Agent'}
          </Button>
        ) : null}
      </div>
    </div>
  );
}

/** The Business questions tab: what the BI reports answer, by workbook, with whether each runs on the Metric View.
 * A person can drop a question nobody asks: it stays listed under Dropped and is not counted. */
export function BusinessQuestionsPanel({
  part,
  onDrop,
  agent,
  onCreateAgent,
  onOpenNeeds,
}: {
  part: BusinessQuestions;
  onDrop?: (question: BusinessQuestion, dropped: boolean) => Promise<void>;
  // The group's development Genie Agent, and how to create or update it (a Job run).
  agent?: GenieAgent | null;
  onCreateAgent?: () => Promise<{ runUrl?: string | null }>;
  onOpenNeeds?: () => void;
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
  const groups = questionsByWorkbook(listed);
  return (
    <div className="business-questions">
      <p className="step3-panel__intro">
        What people read these reports to answer, run as SQL on this Metric View. A question is answerable when its SQL
        runs and returns rows; they run again after every Repair and recheck. Drop a question nobody asks.
      </p>
      <GenieAgentBox agent={agent} benchmarks={benchmarkCount(part)} create={onCreateAgent} />
      {error ? (
        <p role="alert" className="business-questions__error">
          {error}
        </p>
      ) : null}
      {groups.map((group, index) => {
        const answerable = group.questions.filter((question) => question.status === 'ANSWERED').length;
        const needsLook = answerable < group.questions.length;
        return (
          <details key={group.key} className="business-questions__workbook" open={index === 0 || needsLook}>
            <summary>
              <strong>{group.title}</strong>
              <small>
                {group.dashboards.length ? `${group.dashboards.join(', ')} · ` : ''}
                {group.questions.length} question{group.questions.length === 1 ? '' : 's'}
              </small>
              <Badge variant="outline" className={`status-badge status-badge--${needsLook ? 'warning' : 'success'}`}>
                {needsLook ? `${group.questions.length - answerable} to look at` : `${answerable} answerable`}
              </Badge>
            </summary>
            <ul>
              {group.questions.map((question) => (
                <QuestionRow
                  key={question.id}
                  question={question}
                  saving={saving === question.id}
                  onChange={change}
                  onOpenNeeds={onOpenNeeds}
                />
              ))}
            </ul>
          </details>
        );
      })}
      {dropped.length ? (
        <details className="business-questions__workbook">
          <summary>
            <strong>Dropped</strong>
            <small>{dropped.length}</small>
          </summary>
          <ul>
            {dropped.map((question) => (
              <QuestionRow key={question.id} question={question} saving={saving === question.id} onChange={change} />
            ))}
          </ul>
        </details>
      ) : null}
    </div>
  );
}
