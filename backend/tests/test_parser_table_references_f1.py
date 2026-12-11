"""Table references the parser must not invent, and the one it used to miss (F1, found by the
Orders & Inventory sample, 9 Dec).

1. MERGE's WHEN MATCHED THEN UPDATE SET: "set" was read as a written table.
2. SELECT ... FOR UPDATE NOWAIT / WAIT n / SKIP LOCKED: "nowait", "wait", "skip" were read as
   written tables.
3. MERGE INTO t USING <table>: the source table was not read at all.

Each case is tested on its own, plus guards for the places where the same words are legitimate.
"""

import pytest

from app.contracts.models import ObjectType
from app.parsers.dependency_analyzer import analyze_dependencies
from app.parsers.oracle_parser import extract_table_references, parse_sources_detailed

# ------------------------------------------------------------------ 1. MERGE ... UPDATE SET


def test_merge_update_set_does_not_write_a_table_called_set():
    reads, writes = extract_table_references("""
        MERGE INTO inventory i
        USING (SELECT warehouse_code, product_id, counted_qty FROM inventory_counts) c
           ON (i.warehouse_code = c.warehouse_code AND i.product_id = c.product_id)
        WHEN MATCHED THEN UPDATE SET i.qty_on_hand = c.counted_qty
        WHEN NOT MATCHED THEN INSERT (warehouse_code, product_id, qty_on_hand)
             VALUES (c.warehouse_code, c.product_id, c.counted_qty);
    """)
    assert writes == ["inventory"]
    assert reads == ["inventory_counts"]


def test_merge_update_set_with_delete_where_writes_only_the_target():
    _, writes = extract_table_references("""
        MERGE INTO inventory i USING inventory_counts c ON (i.product_id = c.product_id)
        WHEN MATCHED THEN
          UPDATE
             SET i.qty_on_hand = c.counted_qty
          DELETE WHERE i.qty_on_hand = 0;
    """)
    assert writes == ["inventory"]


def test_a_table_whose_name_starts_with_set_is_still_written():
    _, writes = extract_table_references("UPDATE settings SET value = 1 WHERE id = 2;")
    assert writes == ["settings"]


# ------------------------------------------------------------------ 2. FOR UPDATE suffixes


@pytest.mark.parametrize("suffix", ["NOWAIT", "WAIT 5", "SKIP LOCKED", "OF qty_on_hand NOWAIT", "", "OF qty_on_hand"],
                         ids=["nowait", "wait n", "skip locked", "of col nowait", "plain", "of col"])
def test_select_for_update_writes_no_table(suffix):
    reads, writes = extract_table_references(
        f"SELECT qty_on_hand INTO v_have FROM inventory WHERE product_id = p_id FOR UPDATE {suffix};")
    assert reads == ["inventory"]
    assert writes == []


def test_for_update_across_lines_writes_no_table():
    _, writes = extract_table_references("SELECT 1 INTO v FROM orders WHERE id = 1 FOR\n  UPDATE\n  NOWAIT;")
    assert writes == []


def test_a_real_update_after_a_for_update_is_still_written():
    _, writes = extract_table_references("""
        SELECT status INTO v_status FROM orders WHERE order_id = p_id FOR UPDATE NOWAIT;
        UPDATE orders SET status = 'RESERVED' WHERE order_id = p_id;
    """)
    assert writes == ["orders"]


def test_a_loop_variable_named_like_update_is_not_affected():
    _, writes = extract_table_references("""
        FOR update_rec IN (SELECT id FROM staging) LOOP
          UPDATE target_table SET flag = 'Y' WHERE id = update_rec.id;
        END LOOP;
    """)
    assert writes == ["target_table"]


def test_a_table_named_nowait_log_is_still_written():
    _, writes = extract_table_references("UPDATE nowait_log SET seen = 1;")
    assert writes == ["nowait_log"]


# ------------------------------------------------------------------ 3. MERGE ... USING <table>


@pytest.mark.parametrize("merge, source", [
    ("MERGE INTO inventory i USING inventory_counts c ON (i.id = c.id)", "inventory_counts"),
    ("MERGE INTO inventory USING inventory_counts ON (inventory.id = inventory_counts.id)", "inventory_counts"),
    ("MERGE INTO hr.inventory i USING stage.inventory_counts c ON (i.id = c.id)", "stage.inventory_counts"),
    ('MERGE INTO inventory i USING "Counts" c ON (i.id = c.id)', "counts"),
    ("merge  into inventory i\n  using\n  inventory_counts c on (i.id = c.id)", "inventory_counts"),
], ids=["alias", "no alias", "schema-qualified", "quoted", "lower case, new lines"])
def test_merge_using_a_table_reads_it(merge, source):
    reads, writes = extract_table_references(f"{merge} WHEN MATCHED THEN UPDATE SET qty = 1;")
    assert source in reads
    assert "set" not in writes


def test_merge_using_a_subquery_reads_only_the_subquery_tables():
    reads, _ = extract_table_references("""
        MERGE INTO inventory i
        USING (SELECT c.product_id, c.counted_qty
                 FROM inventory_counts c JOIN products p USING (product_id)
                WHERE c.warehouse_code = 'BLR') src
           ON (i.product_id = src.product_id)
        WHEN MATCHED THEN UPDATE SET i.qty_on_hand = src.counted_qty;
    """)
    assert reads == ["inventory_counts", "products"]


# ------------------------------------------------------------------ guards: USING elsewhere


def test_execute_immediate_using_binds_are_not_tables():
    reads, writes = extract_table_references(
        "EXECUTE IMMEDIATE 'DELETE FROM t WHERE id = :1' USING v_id;")
    assert (reads, writes) == ([], [])


def test_open_for_using_binds_are_not_tables():
    reads, _ = extract_table_references("OPEN v_rc FOR v_sql USING p_customer_id;")
    assert reads == []


def test_join_using_columns_are_not_tables():
    reads, _ = extract_table_references(
        "SELECT o.order_id FROM orders o JOIN order_lines l USING (order_id) WHERE o.status = 'NEW';")
    assert reads == ["order_lines", "orders"]


def test_a_merge_inside_a_string_is_not_a_reference():
    reads, writes = extract_table_references(
        "v_sql := 'MERGE INTO a USING b ON (a.id = b.id) WHEN MATCHED THEN UPDATE SET x = 1';")
    assert (reads, writes) == ([], [])


# ------------------------------------------------------------------ end to end: not blocked any more

SYNC_PROCEDURE = """
CREATE TABLE inventory (warehouse_code CHAR(3), product_id NUMBER(6), qty_on_hand NUMBER(8));

CREATE TABLE inventory_counts (warehouse_code CHAR(3), product_id NUMBER(6), counted_qty NUMBER(8));

CREATE OR REPLACE PROCEDURE sync_inventory_count (p_warehouse IN VARCHAR2) AS
BEGIN
  MERGE INTO inventory i
  USING inventory_counts c
     ON (i.warehouse_code = c.warehouse_code AND i.product_id = c.product_id)
  WHEN MATCHED THEN
    UPDATE SET i.qty_on_hand = c.counted_qty
    DELETE WHERE i.qty_on_hand = 0
  WHEN NOT MATCHED THEN
    INSERT (warehouse_code, product_id, qty_on_hand)
    VALUES (c.warehouse_code, c.product_id, c.counted_qty)
    WHERE c.counted_qty > 0;
END sync_inventory_count;
/
"""


def test_the_merge_procedure_depends_on_both_tables_and_is_not_blocked():
    objects = parse_sources_detailed({"sync.sql": SYNC_PROCEDURE}).objects
    [procedure] = [o for o in objects if o.type is ObjectType.PROCEDURE]
    assert procedure.writes_tables == ["inventory"]
    assert procedure.reads_tables == ["inventory_counts"]
    assert sorted(procedure.depends_on) == ["table:legacy.inventory", "table:legacy.inventory_counts"]
    graph = analyze_dependencies(objects)
    assert not graph.unresolved
    assert not dict(graph.blocked)
