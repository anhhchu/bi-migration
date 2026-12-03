import { type ReactNode } from 'react';
import { Card, CardContent, CardHeader, CardTitle } from '@databricks/appkit-ui/react';
import { ChevronRight } from 'lucide-react';
import { usePersistentState } from '@/lib/persistent-state';

const isBoolean = (value: unknown): value is boolean => typeof value === 'boolean';

/** A group page card that folds to its title and a one-line summary. Whether it is open is remembered in this
 * browser; a folded card keeps its content (a form being filled in) and only hides it. */
export function FoldableCard({
  id,
  title,
  summary,
  defaultOpen = false,
  className,
  actions,
  children,
}: {
  id: string;
  title: ReactNode;
  summary?: ReactNode;
  defaultOpen?: boolean;
  className?: string;
  // Shown beside the title, folded or not (View full report).
  actions?: ReactNode;
  children: ReactNode;
}) {
  const [open, setOpen] = usePersistentState(`group-card-open:${id}`, defaultOpen, isBoolean);
  return (
    <Card className={['workspace-card foldable-card', className].filter(Boolean).join(' ')}>
      <CardHeader>
        <div className="review-card-heading">
          <button type="button" className="foldable-card__toggle" aria-expanded={open} onClick={() => setOpen(!open)}>
            <ChevronRight className="foldable-card__chevron size-4" aria-hidden="true" />
            <CardTitle className="flex items-center gap-2">{title}</CardTitle>
            {!open && summary ? <span className="foldable-card__summary">{summary}</span> : null}
          </button>
          {actions}
        </div>
      </CardHeader>
      <CardContent className="semantic-review-section" hidden={!open}>
        {children}
      </CardContent>
    </Card>
  );
}
