import { useState } from 'react';
import { Badge, Button } from '@databricks/appkit-ui/react';
import { FoldableCard } from './FoldableCard';
import { MessageSquareText } from 'lucide-react';
import { SqlBlock } from './SqlBlock';
import {
  QUESTION_STATUS,
  questionsBySheet,
  type BusinessQuestion,
  type BusinessQuestions,
  type QuestionSheet,
} from '@/lib/business-questions';

const sheetTitle = (sheet: QuestionSheet | null) =>
  sheet
    ? [sheet.workbook, sheet.name].filter(Boolean).join(' · ') +
      (sheet.dashboards?.length ? ` (on ${sheet.dashboards.join(', ')})` : '')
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

/** The questions the BI reports answer, by sheet, with whether each runs on the Metric View. A person can drop a
 * question nobody asks: it stays listed under Dropped and is not counted. */
export function BusinessQuestionsCard({
  part,
  onDrop,
}: {
  part: BusinessQuestions;
  onDrop?: (question: BusinessQuestion, dropped: boolean) => Promise<void>;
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
    >
      <div className="business-questions">
        <p className="business-questions__intro">
          What people read each report sheet to answer, with SQL on the Metric View. A question is answerable when its
          SQL runs and returns rows; they are rechecked after every build and Repair and recheck.
        </p>
        {error ? (
          <p role="alert" className="business-questions__error">
            {error}
          </p>
        ) : null}
        {questionsBySheet(listed).map((group) => (
          <section key={group.key} className="business-questions__sheet">
            <h4>{sheetTitle(group.sheet)}</h4>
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
