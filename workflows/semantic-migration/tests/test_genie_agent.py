from __future__ import annotations

import json
import re

from datasource_semantic_migration.genie_agent import (
    agent_description,
    agent_record,
    agent_title,
    benchmark_questions,
    load_agent,
    serialized_space,
)

FQN = "main.sales.orders_view"
QUESTIONS = {
    "questions": [
        {"id": "aaaaaaaaaaaa", "question": "Which regions sell the most?", "phrasings": ["Sales by region", "Top regions"],
         "sql": f"SELECT region, MEASURE(sales) AS sales FROM {FQN} GROUP BY ALL", "status": "ANSWERED"},
        {"id": "bbbbbbbbbbbb", "question": "How did profit change?", "sql": f"SELECT MEASURE(x) FROM {FQN}", "status": "FAILED"},
        {"id": "cccccccccccc", "question": "How many orders?", "sql": None, "status": "WAITING"},
        {"id": "dddddddddddd", "question": "What are total sales?", "phrasings": ["Total sales"],
         "sql": f"SELECT MEASURE(sales) AS sales FROM {FQN}", "status": "ANSWERED"},
    ]
}
MANIFEST = {
    "group_id": "superstore",
    "display_name": "Superstore Retail Sales",
    "candidate_metric_view_fqn": FQN,
    "datasources": [{"datasource_name": "Orders"}, {"datasource_name": "Orders"}, {"datasource_name": "Returns"}],
}


def test_benchmarks_are_every_wording_of_each_answerable_question_people_kept():
    benchmarks = benchmark_questions(QUESTIONS, dropped={"dddddddddddd": {"by": "someone@example.com"}})

    assert sorted(item["question"][0] for item in benchmarks) == ["Sales by region", "Top regions", "Which regions sell the most?"]
    assert all(item["answer"] == [{"format": "SQL", "content": [QUESTIONS["questions"][0]["sql"]]}] for item in benchmarks)
    assert [item["id"] for item in benchmarks] == sorted(item["id"] for item in benchmarks)
    assert all(re.fullmatch(r"[0-9a-f]{32}", item["id"]) for item in benchmarks)
    # The same questions give the same ids, so updating the Agent keeps them.
    assert benchmark_questions(QUESTIONS, dropped={"dddddddddddd": {}}) == benchmarks
    assert len(benchmark_questions(QUESTIONS)) == 5
    assert benchmark_questions(None) == []


def test_serialized_space_holds_the_metric_view_and_the_benchmarks():
    benchmarks = benchmark_questions(QUESTIONS)
    space = json.loads(serialized_space(FQN, "What it answers.", benchmarks))

    assert space["version"] == 2
    assert space["data_sources"] == {"tables": [{"identifier": FQN, "description": ["What it answers."]}]}
    assert space["benchmarks"] == {"questions": benchmarks}
    assert "benchmarks" not in json.loads(serialized_space(FQN, "d", []))


def test_title_and_description_say_what_the_agent_answers_and_that_it_is_in_development():
    assert agent_title(MANIFEST) == "Superstore Retail Sales (development)"
    description = agent_description(MANIFEST, "Tableau")
    assert FQN in description and "Orders, Returns" in description and "not yet released to production" in description


def test_updating_the_same_agent_keeps_who_created_it(tmp_path):
    first = agent_record(previous=None, space_id="s1", url="u", title="t", metric_view_fqn=FQN, benchmark_count=3,
                         question_count=1, requested_by="ana@example.com", owner="owner@example.com", now="T1", job_run_id="1")
    (tmp_path / "genie-agent.json").write_text(json.dumps(first), encoding="utf-8")
    again = agent_record(previous=load_agent(tmp_path), space_id="s1", url="u", title="t", metric_view_fqn=FQN,
                         benchmark_count=5, question_count=2, requested_by="bo@example.com", owner="owner@example.com",
                         now="T2", job_run_id="2")

    assert (again["created_by"], again["created_at"]) == ("ana@example.com", "T1")
    assert (again["updated_by"], again["updated_at"], again["benchmark_questions"]) == ("bo@example.com", "T2", 5)
    replaced = agent_record(previous=first, space_id="s2", url="u", title="t", metric_view_fqn=FQN, benchmark_count=0,
                            question_count=0, requested_by="", owner="owner@example.com", now="T3", job_run_id="3")
    assert (replaced["created_by"], replaced["created_at"]) == ("owner@example.com", "T3")
    assert load_agent(tmp_path / "missing") is None
