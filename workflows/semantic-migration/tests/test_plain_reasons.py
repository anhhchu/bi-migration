from datasource_semantic_migration.plain_reasons import not_compared_reason


def outcome(reason, code=None, expression=None):
    return {"measure": "M", "status": "NOT_COMPARABLE", "reason": reason, "reason_code": code, "candidate_expression": expression}


def test_saved_number_check_reasons_read_short_and_plain():
    assert not_compared_reason(outcome("Column(s) margin not found in the extract; add a column mapping."), "Tableau") == (
        "The extract has no column margin."
    )
    assert not_compared_reason(outcome("No reference value: function MAKEPOINT is not supported yet"), "Tableau") == (
        "The check can't run MAKEPOINT yet."
    )
    assert not_compared_reason(outcome("No reference value: field 'doctors' is not in the extract."), "Tableau") == (
        "The extract has no field 'doctors'."
    )
    assert not_compared_reason(outcome("Something new."), "Tableau") == "Something new."


def test_an_empty_measure_reads_the_same_for_old_and_new_results():
    expected = "Empty in both Tableau and the Metric View, so there was nothing to compare."
    assert not_compared_reason(outcome("No row of the extract gives this measure a value, ...", "EMPTY_EVERYWHERE"), "Tableau") == expected
    assert not_compared_reason(outcome("The measure is empty for every group."), "Tableau") == expected


def test_an_empty_measure_names_the_parameter_choice_it_needs():
    parameters = [{"name": "measure_select", "default": "'Revenue'"}]
    gated = outcome("No row...", "EMPTY_EVERYWHERE", "CASE WHEN measure_select = 'Orders' THEN COUNT(order_id) END")
    assert not_compared_reason(gated, "Tableau", parameters).endswith(
        "It only has a value when the parameter measure_select is 'Orders'; the check used its default, 'Revenue'."
    )
    # The default already picks this branch: the parameter is not why it is empty.
    picked = outcome("No row...", "EMPTY_EVERYWHERE", "CASE WHEN measure_select = 'Revenue' THEN SUM(x) END")
    assert "parameter" not in not_compared_reason(picked, "Tableau", parameters)
