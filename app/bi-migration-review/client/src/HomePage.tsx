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
    'Point to your Tableau files and a list of the Databricks schemas or tables to use. The workflow groups the datasources into semantic domains and finds their tables. See How datasources are grouped below.',
  ],
  [
    'Approve',
    'Check each group’s datasources and Databricks tables, then approve. For a datasource built on custom SQL, each table says which table of the SQL it stands for, and Show the custom SQL shows the SQL as it reads in Tableau. Each group gets a Metric View, checked and repaired automatically. From custom SQL, Genie Code writes the Metric View’s source as that SQL over the chosen tables, translated to Databricks SQL when it was written for another database, and keeps the SQL’s column names so the number check can compare them with the extract.',
  ],
  [
    'Review',
    'Answer the few questions left for people. Repair and recheck applies your answers and compares the numbers again; then an owner signs off.',
  ],
];

// How Propose groups datasources: semantic_groups.py (semantic_features, semantic_similarity,
// check_grouping_proposal) and prompts/tableau/group_semantic_datasources.md. Keep the weights and limits in sync.
const GROUPING = {
  why: 'Each group becomes one Metric View, so a group holds the datasources that describe the same business subject, such as sales orders or employee headcount. Datasources that only draw a dashboard (menus, clipboards, annotations) are attached to a group as helpers and are not migrated.',
  steps: [
    [
      'Score every pair',
      'The workflow reads each Tableau datasource and gives every pair a similarity score from 0 to 1, worked out the same way every time (see The similarity score).',
    ],
    [
      'Propose groups',
      'Genie Code reads each datasource’s definition (its name, tables, fields, and formulas) and the scores, and groups the datasources by business subject. It writes a reason and a confidence for each group. The scores are evidence, not the decision: datasources on different tables can still belong together, such as in-store and online sales.',
    ],
    [
      'Check the proposal',
      'Code checks Genie Code’s proposal against fixed rules. A group is not kept when its name is unclear or used twice, it has no main datasource, or it mixes BI tools. Each datasource must be in exactly one place. Datasources from groups that are not kept, and any Genie Code could not place, wait for you in step 2. Every group shows how sure Genie Code was and why it put the datasources together; a group below 65% is orange, for you to check and move any datasource that belongs elsewhere. A group becomes one Metric View with one source, so a group is also orange when a datasource’s custom SQL adds up or filters its rows while another datasource in it reads the same table as it is: step 2 says which, and one Metric View can’t serve both.',
    ],
    [
      'You decide',
      'Nothing is built until you approve in step 2. There you can move a datasource to another group, start a new group, or rename one, until the group is built.',
    ],
  ],
  score:
    'For every pair of datasources, five lists are compared with the Jaccard index: the number of items both datasources have, divided by the number of different items either has. 0 means nothing in common and 1 means the same list; a list empty in both counts as 1. The score adds the five values with these weights:',
  weights: [
    [
      'Tables read',
      'Each table’s name, ignoring brackets, schema prefixes, an Excel sheet’s $, and case; for custom SQL, the tables the SQL reads',
      '35%',
    ],
    ['Calculations', 'Each formula’s text, ignoring case and spacing', '30%'],
    ['Fields', 'Each field’s name and data type', '20%'],
    ['Connection types', 'For example Excel, text file, Snowflake, or an extract', '10%'],
    ['Groups and measures', 'Names of Tableau groups, hierarchies, and measures', '5%'],
  ],
  example:
    'An in-store and an online sales datasource read tables with different names (0), but share every calculation (1), 92% of their fields, every connection type (1), and 94% of their group and measure names: 0.35 × 0 + 0.30 × 1 + 0.20 × 0.92 + 0.10 × 1 + 0.05 × 0.94 = 0.63. Pairs scoring 0.10 or more go to Genie Code with all five values.',
  confidence: [
    'The score is plain arithmetic on the Tableau definitions: the same files always give the same scores.',
    'On the 16 datasources of 11 public Tableau sample workbooks, pairs of business datasources about the same subject scored 0.34 to 0.64, and pairs about different subjects at most 0.11. Most of that 0.11 comes from connection types that most files share.',
    'Genie Code’s proposal is checked by code before anyone sees it, and the scores, each group’s reason, and its confidence are saved with the run. Step 3 shows each group’s reason.',
    'A person approves every group before it is built, and places any datasource Genie Code was unsure of.',
  ],
  limits: [
    'The score compares names and formulas, not data. Tables named alike in different systems look alike, and a renamed copy looks different. Genie Code’s reading of the subject and your review cover this.',
    'Genie Code is an AI model, so two runs on the same files can propose different groups. The checks and step 2 are there for that.',
  ],
  tables:
    'A Databricks table named in your mapping or table list, or found with no question, counts in place of the source table’s name, so datasources on different source systems that read one Databricks table look alike. Custom SQL counts as the tables its SQL reads, also through temp tables its Initial SQL builds, and as a fingerprint of the query, so copies of one query look alike; never as its name, which is “Custom SQL Query” or a label its author typed. A datasource whose tables were not found is still grouped, step 2 asks for its tables, and a table chosen in step 2 does not regroup. Business domains and display names in a detailed mapping, when you give them, are followed.',
};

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
  'Table mapping: a table that could not be found, a table the Metric View reads that nobody approved (use it, or change the tables), a wrong column, a join, or a datasource filter',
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

      <section aria-labelledby="home-grouping" className="home-grouping">
        <h3 id="home-grouping">How datasources are grouped</h3>
        <div className="home-explainer">
          <p>{GROUPING.why}</p>
          <ol>
            {GROUPING.steps.map(([title, body]) => (
              <li key={title}>
                <strong>{title}.</strong> {body}
              </li>
            ))}
          </ol>
          <p>{GROUPING.tables}</p>
        </div>
        <h4 id="home-grouping-score">The similarity score</h4>
        <div className="home-explainer" aria-labelledby="home-grouping-score">
          <p>{GROUPING.score}</p>
          <table className="home-weights">
            <thead>
              <tr>
                <th scope="col">List</th>
                <th scope="col">What is compared</th>
                <th scope="col">Weight</th>
              </tr>
            </thead>
            <tbody>
              {GROUPING.weights.map(([list, compared, weight]) => (
                <tr key={list}>
                  <th scope="row">{list}</th>
                  <td>{compared}</td>
                  <td>{weight}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <p>
            <strong>Example:</strong> {GROUPING.example}
          </p>
        </div>
        <h4 id="home-grouping-confidence">Why you can rely on it</h4>
        <div className="home-explainer" aria-labelledby="home-grouping-confidence">
          <ul>
            {GROUPING.confidence.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
          <p>
            <strong>Limits:</strong>
          </p>
          <ul>
            {GROUPING.limits.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </div>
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
          <div className="home-explainer" aria-labelledby="home-number-check">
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
            alt="Step 3 review of a semantic group: run details, group list, release gate stages, how many measures match Tableau, and the Measures tab with each Tableau formula next to its Metric View SQL"
          />
          <figcaption>
            Step 3: each group shows its release gate, how many measures match Tableau, and tabs for what needs you, its
            measures with their Tableau formulas, its tables, and its business questions.
          </figcaption>
        </figure>
      </section>
    </div>
  );
}
