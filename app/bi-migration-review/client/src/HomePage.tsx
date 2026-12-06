import { ArrowRight, History, LayoutDashboard, Layers3 } from 'lucide-react';
import { Button } from '@databricks/appkit-ui/react';
import { DASHBOARD_MIGRATION_ENABLED } from '@/lib/features';

type StartOption = 'semantic' | 'runs' | 'dashboard';

const OPTIONS: Array<{
  key: StartOption;
  title: string;
  body: string;
  action: string;
  icon: typeof Layers3;
  primary?: boolean;
}> = [
  {
    key: 'semantic',
    title: 'Migrate semantic models',
    body: 'Tableau datasources or workbooks (.tds, .tdsx, .twb, .twbx) and a list of the Databricks tables to use → grouped, checked Metric Views.',
    action: 'Start',
    icon: Layers3,
    primary: true,
  },
  {
    key: 'runs',
    title: 'Review previous runs',
    body: 'Reopen a run to approve groups, answer review questions, or check Metric View results.',
    action: 'Open runs',
    icon: History,
  },
  {
    key: 'dashboard',
    title: 'Migrate dashboards',
    body: 'Tableau .twb/.twbx → AI/BI dashboards, Metric View and Genie Agent.',
    action: 'Start',
    icon: LayoutDashboard,
  },
];

const STEPS = [
  [
    'Propose',
    'Point to your Tableau files and a list of the Databricks schemas or tables to use. The workflow groups the datasources into semantic domains and finds their tables.',
  ],
  [
    'Approve',
    'Check each group’s datasources and Databricks tables, then approve. Each group gets a Metric View, checked and repaired automatically.',
  ],
  [
    'Review',
    'Answer the few questions left for people. Repair and recheck applies your answers and compares the numbers again; then an owner signs off.',
  ],
];

const STAGES = [
  ['Translation', 'Every Tableau measure is in the Metric View, or left out with a reason.'],
  ['Contract', 'Each table’s grain is worked out from its data, and how each measure totals.'],
  [
    'Design',
    'Each measure is built right: the right total and columns, a query that runs, no unsafe joins. Genie Code repairs what it can first.',
  ],
  ['Parity', 'The numbers match Tableau on the extract’s data. See How the number check works below.'],
  ['Performance', 'Query speed on the dashboard’s real queries. Not measured yet.'],
  ['Certify', 'A named person approves it for production.'],
];

const STATUSES = [
  ['Blocked', 'danger', 'Something must be fixed before the Metric View can be used.'],
  ['Needs review', 'warning', 'It works, but a person must answer a few questions.'],
  [
    'Ready for parity',
    'success',
    'Checks pass, but no numbers were compared: upload the .twbx or .tdsx that holds the extract.',
  ],
  ['Numbers match; ready for sign-off', 'success', 'Checks pass and the numbers match Tableau. Next: sign-off.'],
];

const HUMAN_ONLY = [
  'Table mapping: a table that could not be found, a wrong column, a join, or a datasource filter',
  'Metric View: numbers or formulas that differ from Tableau, fields that couldn’t be built, a name used twice, or measures that can’t be compared',
  'Databricks setup: permissions or a SQL warehouse',
  'Production sign-off',
];

// How the Parity stage compares numbers when the Databricks tables don't hold the same rows as Tableau.
const NUMBER_CHECK = {
  why: 'The Databricks tables rarely hold the same rows as Tableau: they are often remodeled (other keys, amounts in cents, history rows), loaded at another time, or filtered differently. Comparing the live Metric View with Tableau would mix those data differences with real logic errors. So the check runs both sides on the same data: the extract saved inside the Tableau file.',
  steps: [
    ['Load the extract', 'The data in the .twbx or .tdsx is copied into a staging table in Databricks.'],
    [
      'Build a shadow Metric View',
      'A temporary copy of the Metric View, with the same measures, dimensions, and filters, reads the staging table instead of the Databricks tables. Each extract column is matched to the column the Metric View expects, through the table mapping or the same name. A column the Metric View computes in its source, such as a shifted date, is computed the same way from the extract. When the extract has several related tables, the shadow view joins them as the Metric View joins its tables.',
    ],
    [
      'Compute Tableau’s numbers',
      'Each Tableau formula is translated to SQL, separately from the import that built the Metric View, and run on the same staging table.',
    ],
    [
      'Compare',
      'Totals, and the same numbers grouped by up to two dimensions with 2–50 values each. Counts must match exactly; other numbers within 0.01%.',
    ],
  ],
  proves:
    'The Metric View computes the measure the way Tableau does, on Tableau’s data. It doesn’t prove that the Databricks tables hold the same data, or that the Metric View’s source query (joins, unit conversions) reads them correctly: that is data reconciliation, a separate check.',
  notCompared: [
    'Tableau files without an extract (.tds, .twb, live connections)',
    'Fields the extract doesn’t hold: an extract keeps only the fields the workbook uses',
    'INCLUDE and EXCLUDE LODs, table calculations, and fields from other datasources',
    'Measures empty on both sides',
  ],
  parameters:
    'Parameters use their saved values. If those values select no data, date and year parameters move back by the same number of years on both sides, until Tableau’s side has data.',
  use: 'Matching numbers count more than any other check, and a repair that makes a matching measure stop matching is undone.',
};

export function HomePage({ onStart }: { onStart: (option: StartOption) => void }) {
  return (
    <div className="home">
      <section className="home-hero">
        <h2>Migrate Tableau semantic models to Databricks Metric Views</h2>
        <p>Grouped, evaluated, and repaired automatically. You only review what truly needs a person.</p>
      </section>

      <section aria-labelledby="home-start">
        <h3 id="home-start">Get started</h3>
        <div className="home-options">
          {OPTIONS.filter((option) => DASHBOARD_MIGRATION_ENABLED || option.key !== 'dashboard').map(
            ({ key, title, body, action, icon: Icon, primary }) => (
              <article key={key} className={primary ? 'home-option home-option--primary' : 'home-option'}>
                <Icon className="size-5" aria-hidden="true" />
                <h4>{title}</h4>
                <p>{body}</p>
                <Button variant={primary ? 'default' : 'outline'} onClick={() => onStart(key)}>
                  {action} <ArrowRight className="size-4" aria-hidden="true" />
                </Button>
              </article>
            )
          )}
        </div>
      </section>

      <section aria-labelledby="home-how">
        <h3 id="home-how">How it works</h3>
        <ol className="home-steps">
          {STEPS.map(([title, body], index) => (
            <li key={title}>
              <span>{index + 1}</span>
              <div>
                <strong>{title}</strong>
                <p>{body}</p>
              </div>
            </li>
          ))}
        </ol>
      </section>

      <section aria-labelledby="home-eval" className="home-eval">
        <div>
          <h3 id="home-eval">How Metric Views are evaluated</h3>
          <ol className="home-stages">
            {STAGES.map(([title, body]) => (
              <li key={title}>
                <strong>{title}</strong>
                <span>{body}</span>
              </li>
            ))}
          </ol>
          <h4>What the status means</h4>
          <ul className="home-statuses">
            {STATUSES.map(([label, tone, body]) => (
              <li key={label}>
                <span className={`status-badge status-badge--${tone}`}>{label}</span>
                <span>{body}</span>
              </li>
            ))}
          </ul>
          <h4>A person is needed only for</h4>
          <ul className="home-human">
            {HUMAN_ONLY.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
          <h4 id="home-number-check">How the number check works</h4>
          <div className="home-number-check" aria-labelledby="home-number-check">
            <p>{NUMBER_CHECK.why}</p>
            <ol>
              {NUMBER_CHECK.steps.map(([title, body]) => (
                <li key={title}>
                  <strong>{title}.</strong> {body}
                </li>
              ))}
            </ol>
            <p>
              <strong>What a match proves:</strong> {NUMBER_CHECK.proves}
            </p>
            <p>
              <strong>What isn’t compared:</strong>
            </p>
            <ul>
              {NUMBER_CHECK.notCompared.map((item) => (
                <li key={item}>{item}</li>
              ))}
            </ul>
            <p>{NUMBER_CHECK.parameters}</p>
            <p>
              <strong>How results are used:</strong> {NUMBER_CHECK.use}
            </p>
          </div>
        </div>
        <figure className="home-figure">
          <img
            src="/metric-view-report-example.png"
            alt="Semantic group review: run status, group list, membership, Metric View link, and release gate stages"
          />
          <figcaption>Step 3: each group shows its status, membership, Metric View link, and release gate.</figcaption>
        </figure>
      </section>
    </div>
  );
}
