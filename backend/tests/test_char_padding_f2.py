"""CHAR(n) blank padding goes to review, with a reason that says why (F2, found by the Orders &
Inventory sample, 9 Dec). Detection only: no rewrite, and translation is unchanged.

Oracle keeps CHAR(n) values padded to n: LENGTH counts the padding, and a CHAR compared with a
VARCHAR2 value is compared without padding ('AB  ' <> 'AB'). PostgreSQL's char(n) ignores
trailing blanks in both. Before F2, product_label went to review only because LENGTH happened not
to be allow-listed; these tests hold the right reason in place even if LENGTH is allow-listed.
"""

import pytest

from app.contracts.models import ObjectType
from app.migration import features
from app.migration.features import Handling, column_types, detect_features
from app.orchestration.run_result import routes_for
from app.parsers.oracle_parser import parse_sources_detailed
from app.validation.triage import routing_reasons

COLUMNS = {
    "products.sku": "CHAR(10)",
    "products.product_name": "VARCHAR2(60)",
    "products.code": "VARCHAR2(10)",
    "orders.ship_warehouse": "CHAR(3)",
    "orders.promo_code": "VARCHAR2(10)",
    "warehouses.ship_warehouse": "VARCHAR2(3)",  # same name, other kind: a bare name is ambiguous
}

PRODUCT_LABEL = """
CREATE OR REPLACE FUNCTION product_label (p_product_id IN NUMBER) RETURN VARCHAR2 AS
  v_sku  products.sku%TYPE;
  v_name products.product_name%TYPE;
BEGIN
  SELECT sku, product_name INTO v_sku, v_name FROM products WHERE product_id = p_product_id;
  RETURN v_sku || '|' || v_name || '|' || LENGTH(v_sku);
END product_label;
"""


def char_findings(source: str, columns=COLUMNS):
    return [f for f in detect_features(source, columns=columns).findings if f.feature == "CHAR_PADDING"]


# ------------------------------------------------------------------ LENGTH / LENGTHB


def test_length_of_a_percent_type_char_variable_goes_to_review_with_the_reason():
    [finding] = char_findings(PRODUCT_LABEL)
    assert finding.handling is Handling.REVIEW
    assert finding.detail == "LENGTH of CHAR(10) value v_sku: Oracle counts the blank padding, PostgreSQL does not"
    assert finding.line == 7


def test_the_same_function_on_a_varchar2_column_is_not_flagged():
    assert char_findings(PRODUCT_LABEL.replace("products.sku%TYPE", "products.code%TYPE")) == []


@pytest.mark.parametrize("declaration", ["CHAR(8)", "CHAR (8)", "CHAR(8 BYTE)", "CHAR(8 CHAR)", "NCHAR(8)", "CHAR"])
def test_length_of_a_local_char_variable_is_flagged(declaration):
    source = f"DECLARE v_code {declaration}; BEGIN v_code := 'A'; DBMS_OUTPUT.PUT_LINE(LENGTH(v_code)); END;"
    [finding] = char_findings(source, columns={})
    assert "Oracle counts the blank padding" in finding.detail


def test_lengthb_of_a_char_parameter_is_flagged():
    source = "CREATE FUNCTION f (p_code IN CHAR) RETURN NUMBER AS BEGIN RETURN LENGTHB(p_code); END;"
    [finding] = char_findings(source, columns={})
    assert finding.detail.startswith("LENGTHB of CHAR(1) value p_code")


def test_length_of_a_char_column_in_a_view_is_flagged_through_its_alias():
    [finding] = char_findings("CREATE VIEW v AS SELECT LENGTH(p.sku) AS n FROM products p")
    assert finding.detail.startswith("LENGTH of CHAR(10) value p.sku")


@pytest.mark.parametrize("source", [
    "DECLARE v VARCHAR2(10); BEGIN DBMS_OUTPUT.PUT_LINE(LENGTH(v)); END;",
    "CREATE VIEW v AS SELECT LENGTH(product_name) AS n FROM products",
    "CREATE VIEW v AS SELECT LENGTH(TRIM(sku)) AS n FROM products",   # not a bare CHAR value
    "CREATE VIEW v AS SELECT LENGTH(ship_warehouse) AS n FROM orders",  # bare name: CHAR here, VARCHAR2 there
    "v := 'LENGTH(sku)';",                                              # inside a string
], ids=["varchar2 variable", "varchar2 column", "expression", "ambiguous bare name", "string"])
def test_lengths_that_are_not_of_a_char_value_are_not_flagged(source):
    assert char_findings(source) == []


# ------------------------------------------------------------------ comparisons


def test_a_char_column_compared_with_a_varchar2_parameter_is_flagged():
    source = """CREATE PROCEDURE p (p_wh IN VARCHAR2) AS BEGIN
                  UPDATE orders SET promo_code = NULL WHERE orders.ship_warehouse = p_wh; END;"""
    [finding] = char_findings(source)
    assert finding.detail.startswith("CHAR(3) value orders.ship_warehouse compared with a VARCHAR2 value")


def test_the_comparison_is_found_either_way_round_and_with_every_operator():
    for op in ("=", "<>", "!=", "^="):
        source = f"CREATE PROCEDURE p (p_wh IN VARCHAR2) AS BEGIN IF p_wh {op} orders.ship_warehouse THEN NULL; END IF; END;"
        assert len(char_findings(source)) == 1, op


@pytest.mark.parametrize("source", [
    # CHAR with CHAR (%TYPE): blank-padded in Oracle, same as PostgreSQL
    "CREATE PROCEDURE p (p_wh IN orders.ship_warehouse%TYPE) AS BEGIN "
    "UPDATE orders SET promo_code = NULL WHERE orders.ship_warehouse = p_wh; END;",
    # CHAR with a literal: blank-padded in Oracle too
    "CREATE VIEW v AS SELECT * FROM orders WHERE orders.ship_warehouse = 'BLR'",
    # VARCHAR2 with VARCHAR2
    "CREATE PROCEDURE p (p_code IN VARCHAR2) AS BEGIN UPDATE products SET code = NULL WHERE products.code = p_code; END;",
    # assignment and named arguments are not comparisons
    "DECLARE v_c CHAR(3); v_v VARCHAR2(3); BEGIN v_c := v_v; END;",
    "DECLARE v_c CHAR(3); v_v VARCHAR2(3); BEGIN proc(p_in => v_v, p_c => v_c); END;",
], ids=["char-char", "char-literal", "varchar-varchar", "assignment", "named argument"])
def test_comparisons_without_the_padding_risk_are_not_flagged(source):
    assert char_findings(source) == []


# ------------------------------------------------------------------ unchanged without table context


def test_without_columns_nothing_changes():
    assert char_findings(PRODUCT_LABEL, columns=None) == []


def test_it_stays_in_review_for_the_char_reason_even_if_length_is_allow_listed(monkeypatch):
    monkeypatch.setitem(features.ALLOWED_FUNCTIONS, "LENGTH", ())
    report = detect_features(PRODUCT_LABEL, columns=COLUMNS)
    assert "UNKNOWN_CONSTRUCT" not in report.features
    assert report.handling is Handling.REVIEW
    assert "Oracle counts the blank padding" in report.review_reason()


# ------------------------------------------------------------------ wired into every caller

SOURCES = {
    "01_schema.sql": "CREATE TABLE products (product_id NUMBER(6) PRIMARY KEY, sku CHAR(10), "
                     "product_name VARCHAR2(60));\n",
    "02_functions.sql": PRODUCT_LABEL.strip() + "\n/\n",
}


def test_column_types_come_from_the_uploaded_tables():
    objects = parse_sources_detailed(SOURCES).objects
    types = {"product_id": "NUMBER(6)", "sku": "CHAR(10)", "product_name": "VARCHAR2(60)"}
    # table.column, and schema.table.column so tables of two schemas never collide (multi-schema uploads)
    assert column_types(objects) == {**{f"products.{c}": t for c, t in types.items()},
                                     **{f"legacy.products.{c}": t for c, t in types.items()}}


def test_routing_and_triage_give_the_char_reason():
    objects = parse_sources_detailed(SOURCES).objects
    [function] = [o for o in objects if o.type is ObjectType.FUNCTION]
    assert routes_for(objects)[function.object_id].value == "review"
    assert "Oracle counts the blank padding" in routing_reasons(objects)[function.object_id]


def test_the_converter_refuses_it_for_the_char_reason():
    from app.migration.converter import OracleToPostgresConverter

    objects = parse_sources_detailed(SOURCES).objects
    [function] = [o for o in objects if o.type is ObjectType.FUNCTION]
    result = OracleToPostgresConverter(deployer=None, objects=objects).convert(function)
    assert result.needs_review and not result.compiled_ok
    assert result.failure_code == "review_required"
    assert "Oracle counts the blank padding" in (result.compile_error or "")
