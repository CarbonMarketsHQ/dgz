"""Parity holds a block's output to the schema Guardian validates it against.

Guardian refuses a document carrying a field its schema does not declare, at run
time, after the numbers have already agreed under node. The CLEAR dev policy hit
this: its block wrote a top-level tec_proj_j_y that the schema declares only inside
the project fuel rows.
"""

from dgz.parity import undeclared_fields

ROW = "#fuel"
SCHEMA = {
    "properties": {
        "project_id": {"type": "string"},
        "er_y": {"type": "number"},
        "project_fuels": {"type": "array", "items": {"$ref": ROW}},
        "results": {"type": "array", "items": {"$ref": "#result"}},
        "electricity": {"type": "string"},
    },
    "allOf": [{"if": {"properties": {"electricity": {"const": "grid"}}},
               "then": {"properties": {"pe_elec_y": {"type": "number"}}}}],
    "$defs": {
        ROW: {"properties": {"fuel": {"type": "string"}, "tec_proj_j_y": {"type": "number"}}},
        "#result": {"properties": {"fuel": {"type": "string"}, "share": {"type": "number"}}},
    },
}


def test_a_field_declared_only_in_table_rows_is_caught_at_the_top():
    given = {"project_id": "P1", "project_fuels": [{"fuel": "lpg", "tec_proj_j_y": 2.0}]}
    result = dict(given, er_y=191.843, tec_proj_j_y=2.0)
    assert undeclared_fields(given, result, SCHEMA) == ["tec_proj_j_y"]


def test_a_field_of_a_condition_branch_is_declared():
    given = {"project_id": "P1", "electricity": "grid"}
    assert undeclared_fields(given, dict(given, pe_elec_y=1.2), SCHEMA) == []


def test_rows_the_block_adds_are_held_to_the_row_schema():
    given = {"project_id": "P1"}
    result = dict(given, results=[{"fuel": "lpg", "share": 1.0, "weight": 3}])
    assert undeclared_fields(given, result, SCHEMA) == ["results[].weight"]


def test_what_the_fixture_carries_and_system_fields_are_not_judged():
    given = {"project_id": "P1", "tec_proj_j_h_y": [0.5, 0.5], "_label": "case"}
    result = dict(given, er_y=1.0, ref="urn:uuid:p", id="urn:uuid:r", _note="x")
    assert undeclared_fields(given, result, SCHEMA) == []
