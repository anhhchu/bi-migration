from __future__ import annotations

import json

from datasource_semantic_migration.business_questions import (
    ANSWERED,
    FAILED,
    NO_ROWS,
    NOT_ANSWERABLE,
    WAITING,
    apply_answers,
    check_questions,
    current_questions,
    dropped_questions,
    normalize,
    plain_error,
    questions_dir,
    report_part,
    restated,
    save_questions,
    sql_problem,
    waiting_questions,
)

FQN = "main.sales.orders_view"
DIGEST = {
    "sheets": [
        {"sheet_id": "s1", "workbook": "Sales Review", "name": "Sales by Region", "dashboards": ["Overview"]},
        {"sheet_id": "s2", "workbook": "Sales Review", "name": "Profit Ratio Trend"},
    ]
}
FROM_IMPORT = {
    "questions": [
        {
            "sheet_ids": ["s1"],
            "question": "Which regions sell the most?",
            "phrasings": ["Sales by region", "which regions sell the most?", "Top regions by sales"],
            "sql": f"SELECT region, MEASURE(sales) AS sales FROM {FQN} GROUP BY ALL ORDER BY sales DESC",
        },
        {"sheet_ids": ["s2"], "question": "How did profit ratio change by month?", "waiting_on": ["Profit Ratio"]},
        {"sheet_ids": ["unknown"], "question": "Not from a listed sheet"},
        {"sheet_ids": ["s2"], "question": "  "},
        {"sheet_ids": ["s1"], "question": "How do sales compare with targets?", "note": "Targets come from another datasource."},
    ]
}


def _questions():
    return normalize(FROM_IMPORT, DIGEST)


def test_normalize_keeps_questions_from_listed_sheets_with_ids_and_distinct_phrasings():
    questions = _questions()

    assert [item["question"] for item in questions] == [
        "Which regions sell the most?",
        "How did profit ratio change by month?",
        "How do sales compare with targets?",
    ]
    first = questions[0]
    assert len(first["id"]) == 12
    assert first["phrasings"] == ["Sales by region", "Top regions by sales"]
    assert first["sheets"] == [{"sheet_id": "s1", "workbook": "Sales Review", "name": "Sales by Region", "dashboards": ["Overview"]}]
    assert questions[1]["waiting_on"] == ["Profit Ratio"] and questions[1]["sql"] is None
    assert questions[2]["note"] == "Targets come from another datasource."


def test_sql_problem_allows_only_one_query_that_reads_the_metric_view():
    assert sql_problem(f"SELECT MEASURE(sales) FROM {FQN};", FQN) is None
    assert sql_problem(f"WITH t AS (SELECT MEASURE(sales) AS s FROM `main`.`sales`.`orders_view`) SELECT s FROM t", FQN) is None
    # A word inside a string or a quoted name is not a statement.
    assert sql_problem(f"SELECT MEASURE(sales) FROM {FQN} WHERE status = 'drop'", FQN) is None
    assert sql_problem(None, FQN) == "No SQL was written."
    assert sql_problem(f"DROP VIEW {FQN}", FQN) == "It is not a query."
    assert sql_problem(f"SELECT 1 FROM {FQN}; DROP VIEW {FQN}", FQN) == "It is more than one statement."
    assert sql_problem(f"WITH t AS (SELECT 1) INSERT INTO x SELECT * FROM {FQN}", FQN).startswith("It contains INSERT")
    assert sql_problem("SELECT MEASURE(sales) FROM orders_view", FQN) == "It does not read the Metric View."


def test_plain_error_names_the_missing_field():
    error = Exception(
        "[UNRESOLVED_COLUMN.WITH_SUGGESTION] A column, variable, or function parameter with name `profit_ratio` "
        "cannot be resolved. Did you mean one of the following? SQLSTATE: 42703\n== SQL ==\n..."
    )
    assert plain_error(error) == "It uses profit_ratio, which the Metric View doesn't have."
    assert plain_error("[DIVIDE_BY_ZERO] Division by zero. SQLSTATE: 22012") == "Division by zero."


def test_check_questions_runs_each_sql_and_says_why_a_question_is_not_answerable():
    questions = _questions() + [
        {"id": "empty", "question": "Q", "sheets": [], "sql": f"SELECT MEASURE(sales) FROM {FQN} WHERE 1 = 0"},
        {"id": "broken", "question": "Q", "sheets": [], "sql": f"SELECT MEASURE(nope) FROM {FQN}"},
    ]
    ran = []

    def run_query(sql):
        ran.append(sql)
        if "nope" in sql:
            raise Exception("[UNRESOLVED_COLUMN] name `nope` cannot be resolved.")
        return [] if "1 = 0" in sql else [("East", 10), ("West", 5)]

    checked = check_questions(
        questions, metric_view_fqn=FQN, metric_view={"measures": [{"name": "sales"}]}, run_query=run_query,
        definition_hash="h1",
    )

    by_question = {item["id"]: item for item in checked}
    assert [item["status"] for item in checked] == [ANSWERED, WAITING, NOT_ANSWERABLE, NO_ROWS, FAILED]
    assert checked[0]["row_count"] == 2
    assert checked[1]["reason"] == "Needs Profit Ratio, which the Metric View doesn't have."
    assert checked[2]["reason"] == "Targets come from another datasource."
    assert by_question["broken"]["reason"] == "It uses nope, which the Metric View doesn't have."
    assert len(ran) == 3


def test_check_questions_reuses_results_when_the_sql_and_metric_view_are_unchanged():
    questions = _questions()[:1]
    first = check_questions(questions, metric_view_fqn=FQN, metric_view={}, run_query=lambda sql: [1], definition_hash="h1")
    previous = {"definition_hash": "h1", "questions": first}

    def fail(sql):
        raise AssertionError("not run again")

    assert check_questions(questions, metric_view_fqn=FQN, metric_view={}, run_query=fail, definition_hash="h1",
                           previous=previous)[0]["status"] == ANSWERED
    changed = check_questions(questions, metric_view_fqn=FQN, metric_view={}, run_query=lambda sql: [],
                              definition_hash="h2", previous=previous)
    assert changed[0]["status"] == NO_ROWS


def test_waiting_questions_go_to_repair_and_its_answers_fill_their_sql():
    questions = _questions()

    waiting = waiting_questions(questions, ["profit ratio"])
    assert [item["question"] for item in waiting] == ["How did profit ratio change by month?"]
    assert waiting_questions(questions, ["Sales"]) == []

    answered = apply_answers(questions, {"answers": [{"id": waiting[0]["id"], "sql": f"SELECT MEASURE(`Profit Ratio`) FROM {FQN}"}]})
    assert answered[1]["sql"].startswith("SELECT") and "waiting_on" not in answered[1]
    assert answered[1]["sql_by"] == "repair"
    assert answered[0] == questions[0]


def test_waiting_question_says_its_sql_comes_next_when_the_metric_view_has_the_field():
    question = _questions()[1]

    checked = check_questions([question], metric_view_fqn=FQN, metric_view={"measures": [{"name": "Profit Ratio"}]},
                              run_query=lambda sql: [], definition_hash="h")

    assert checked[0]["status"] == WAITING
    assert checked[0]["reason"] == "Its SQL is written the next time Genie Code repairs this Metric View."


def test_current_questions_starts_again_when_the_import_wrote_new_questions(tmp_path):
    folder = questions_dir(tmp_path)
    folder.mkdir(parents=True)
    assert current_questions(tmp_path) is None
    (folder / "report-digest.json").write_text(json.dumps(DIGEST), encoding="utf-8")
    (folder / "from-import.json").write_text(json.dumps(FROM_IMPORT), encoding="utf-8")

    current = current_questions(tmp_path)
    assert len(current["questions"]) == 3
    save_questions(tmp_path, {**current, "questions": current["questions"][:1], "checked_at": "now"})
    assert len(current_questions(tmp_path)["questions"]) == 1

    (folder / "from-import.json").write_text(json.dumps({"questions": FROM_IMPORT["questions"][:2]}), encoding="utf-8")
    assert len(current_questions(tmp_path)["questions"]) == 2


def test_normalize_reads_a_waiting_on_string_as_one_field_name():
    from_import = {"questions": [
        {"sheet_ids": ["s2"], "question": "Who are the most satisfied employees?", "waiting_on": "Metrics_Employee"},
        {"sheet_ids": ["s2"], "question": "How did the arrows change?", "waiting_on": "Profit CM, Diff $ +"},
    ]}

    questions = normalize(from_import, DIGEST)

    assert [item["waiting_on"] for item in questions] == [["Metrics_Employee"], ["Profit CM, Diff $ +"]]
    checked = check_questions(questions[:1], metric_view_fqn=FQN, metric_view={}, run_query=lambda sql: [],
                              definition_hash="h")
    assert checked[0]["reason"] == "Needs Metrics_Employee, which the Metric View doesn't have."


def test_saved_questions_take_waiting_on_from_the_import_and_are_checked_again(tmp_path):
    folder = questions_dir(tmp_path)
    folder.mkdir(parents=True)
    (folder / "report-digest.json").write_text(json.dumps(DIGEST), encoding="utf-8")
    from_import = {"questions": [
        FROM_IMPORT["questions"][0],
        {"sheet_ids": ["s2"], "question": "Who are the most satisfied employees?", "waiting_on": "Metrics_Employee"},
    ]}
    (folder / "from-import.json").write_text(json.dumps(from_import), encoding="utf-8")
    current = current_questions(tmp_path)
    # Saved before a waiting_on string was read as one name: the name split into letters.
    split = [{**current["questions"][1], "waiting_on": list("Metrics"), "status": WAITING, "reason": "Needs M, e, t."}]
    answered = [{**current["questions"][0], "status": ANSWERED, "row_count": 4}]
    save_questions(tmp_path, {**current, "questions": answered + split, "definition_hash": "h", "checked_at": "now"})

    again = current_questions(tmp_path)

    assert again["questions"][0] == answered[0]
    assert again["questions"][1]["waiting_on"] == ["Metrics_Employee"] and "reason" not in again["questions"][1]
    checked = check_questions(again["questions"], metric_view_fqn=FQN, metric_view={}, definition_hash="h",
                              run_query=lambda sql: [], previous=again)
    assert checked[0]["status"] == ANSWERED and checked[0]["row_count"] == 4
    assert checked[1]["reason"] == "Needs Metrics_Employee, which the Metric View doesn't have."


def test_report_part_counts_answerable_questions_without_dropped_ones(tmp_path):
    checked = check_questions(_questions(), metric_view_fqn=FQN, metric_view={}, run_query=lambda sql: [1], definition_hash="h")
    (tmp_path / "business-questions-dropped.json").write_text(
        json.dumps({"dropped": [{"id": checked[2]["id"], "by": "ana@example.com", "at": "2026-12-03T00:00:00Z"}]}),
        encoding="utf-8",
    )

    part = report_part({"questions": checked, "checked_at": "2026-12-03T00:00:00Z"}, dropped_questions(tmp_path))

    assert (part["answerable"], part["total"], part["dropped"]) == (1, 2, 1)
    assert part["questions"][2]["dropped"] == {"by": "ana@example.com", "at": "2026-12-03T00:00:00Z"}
    assert "sql" not in part["questions"][1]
    assert report_part(None) is None


def test_the_group_review_lists_the_checked_questions_without_dropped_ones_in_the_count(tmp_path):
    import yaml

    from datasource_semantic_migration.report_refresh import current_group_review

    group = tmp_path / "runs" / "1--2026-12-01T00-00Z" / "groups" / "orders"
    internal = group / "_internal"
    internal.mkdir(parents=True)
    (internal / "group-manifest.json").write_text(json.dumps({"group_id": "orders", "workflow_run_id": "1"}))
    (internal / "evaluation.json").write_text(json.dumps({"agent_result": {}}))
    (group / "metric-view.yaml").write_text(yaml.safe_dump({"measures": [{"name": "sales", "expr": "SUM(sales)"}]}))
    assert current_group_review(group)["business_questions"] is None

    checked = check_questions(_questions(), metric_view_fqn=FQN, metric_view={}, run_query=lambda sql: [1], definition_hash="h")
    save_questions(internal, {"questions": checked, "checked_at": "2026-12-03T00:00:00Z"})
    (group / "business-questions-dropped.json").write_text(json.dumps({"dropped": [{"id": checked[1]["id"]}]}))

    part = current_group_review(group)["business_questions"]
    assert (part["answerable"], part["total"], part["dropped"]) == (1, 2, 1)
    assert part["questions"][0]["sql"] == FROM_IMPORT["questions"][0]["sql"]
    assert part["questions"][1]["dropped"] == {}


def test_normalize_keeps_at_most_fifteen_questions_in_the_order_written():
    many = {"questions": [{"sheet_ids": ["s1"], "question": f"Question {index}?"} for index in range(20)]}

    questions = normalize(many, DIGEST)

    assert [item["question"] for item in questions] == [f"Question {index}?" for index in range(15)]


def test_questions_of_a_datasource_without_sheets_point_to_its_kpis():
    digest = {"sheets": [], "kpis": [{"kpi_id": "k1", "datasource": "HR Data", "name": "Actual", "calculated": True}]}
    from_import = {"questions": [
        {"kpi_ids": ["k1"], "question": "How do actuals compare by business unit?", "sql": f"SELECT 1 FROM {FQN}"},
        {"kpi_ids": ["unknown"], "question": "Not a listed KPI"},
    ]}

    questions = normalize(from_import, digest)

    assert [item["question"] for item in questions] == ["How do actuals compare by business unit?"]
    assert questions[0]["sheets"] == []
    assert questions[0]["kpis"] == [{"kpi_id": "k1", "datasource": "HR Data", "name": "Actual"}]
    part = report_part({"questions": [{**questions[0], "status": ANSWERED}], "checked_at": "now"})
    assert part["questions"][0]["kpis"][0]["name"] == "Actual"


def test_a_report_rebuilt_without_a_check_states_waiting_questions_again():
    from_import = {"questions": [
        FROM_IMPORT["questions"][0],
        {"sheet_ids": ["s2"], "question": "Who ranks first?", "waiting_on": "Performance Watch Rank"},
    ]}
    current = normalize(from_import, DIGEST)
    # Saved by a check before the fix: the name split into letters, spaces dropped.
    saved = {"checked_at": "now", "questions": [
        {**current[0], "status": ANSWERED, "row_count": 3},
        {**current[1], "waiting_on": list("PerformanceWatchRank"), "status": WAITING, "reason": "Needs P, e, r."},
    ]}

    again = restated(saved, from_import, DIGEST, {"measures": []})

    assert again["questions"][0] == saved["questions"][0]
    assert again["questions"][1]["waiting_on"] == ["Performance Watch Rank"]
    assert again["questions"][1]["reason"] == "Needs Performance Watch Rank, which the Metric View doesn't have."
    built = restated(saved, from_import, DIGEST, {"measures": [{"name": "Performance Watch Rank"}]})
    assert built["questions"][1]["reason"] == "Its SQL is written the next time Genie Code repairs this Metric View."
    assert restated(saved, None, DIGEST, None) is saved
