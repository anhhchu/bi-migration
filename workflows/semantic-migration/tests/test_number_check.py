from datasource_semantic_migration.number_check import with_lod_columns


def test_lod_columns_are_added_to_the_reference_rows_inner_layer_first():
    plans = [
        {"lod_columns": {"__lod_a": ["COUNT(id) OVER (PARTITION BY HOUR(d))", 1]}},
        {"lod_columns": {"__lod_b": ["MAX(`__lod_a`) OVER ()", 2], "__lod_a": ["COUNT(id) OVER (PARTITION BY HOUR(d))", 1]}},
        {"lod_columns": {}},
    ]
    assert with_lod_columns("`c`.`s`.`extract_x`", plans) == (
        "(SELECT *, MAX(`__lod_a`) OVER () AS `__lod_b` FROM "
        "(SELECT *, COUNT(id) OVER (PARTITION BY HOUR(d)) AS `__lod_a` FROM `c`.`s`.`extract_x`) AS lod_layer_1) AS lod_layer_2"
    )
    assert with_lod_columns("t", [{"lod_columns": {}}]) == "t"
