"""Golden cases and Oracle answers for samples/oracle_orders (the Orders & Inventory demonstration).

HAND-WRITTEN, NOT RECORDED. No Oracle database was used. Every answer below was derived by hand
from Oracle semantics and the seed rows in samples/oracle_orders/02_seed_data.sql, as
samples/oracle_orders/EXPECTED.md explains case by case. They are a stand-in for Oracle's answers,
the same way tests/test_multi_schema_pipeline.py writes its answers by hand. A PostgreSQL result that
matches them shows only that PostgreSQL returned these values; it is not evidence that Oracle does,
and not a claim of Oracle-to-PostgreSQL equivalence. If a real Oracle run ever disagrees, Oracle wins:
fix EXPECTED.md and this file.

The format is that of app/validation/golden_tests.py (GOLDEN_TESTS, ORACLE_EXPECTED, MASKED_COLUMNS),
so tests/test_orders_sample_demo.py can lend these entries to the demo engine for one run. The
payroll sample's entries are never changed. Test ids do not collide with the payroll sample's: the
REF cursor cases are rc-01..rc-04 (EXPECTED.md once called them oc-, which the payroll's org_chart
uses).
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

from app.contracts import make_object_id
from app.contracts.models import TestCase
from app.validation.golden_tests import SAMPLE_SCHEMA


def _id(kind: str, name: str) -> str:
    return make_object_id(kind, name, schema=SAMPLE_SCHEMA)


PRODUCT_LABEL = _id("function", "product_label")
ORDER_STATUS_LABEL = _id("function", "order_status_label")
ORDERS_FOR_CUSTOMER = _id("function", "orders_for_customer")
SYNC_INVENTORY_COUNT = _id("procedure", "sync_inventory_count")
RESERVE_ORDER = _id("procedure", "reserve_order")
PRICE_TRIGGER = _id("trigger", "order_lines_price_trg")
LINE_AMOUNTS = _id("view", "v_order_line_amounts")
ORDER_TOTALS = _id("view", "v_order_totals")
CUSTOMER_SALES = _id("view", "v_customer_sales")
CATEGORY_TREE = _id("view", "category_tree")

TABLES = ("product_categories", "products", "customers", "orders", "order_lines", "inventory",
          "inventory_counts", "stock_movements")
TABLE_IDS = tuple(_id("table", t) for t in TABLES)
SEQUENCE = _id("sequence", "movement_seq")


def _t(test_id: str, object_id: str, description: str, **inputs) -> TestCase:
    return TestCase(test_id=test_id, object_id=object_id, origin="golden", description=description, inputs=inputs)


def _view(test_id: str, object_id: str, description: str, order_by: list[str]) -> TestCase:
    return TestCase(test_id=test_id, object_id=object_id, origin="golden", description=description,
                    order_by=order_by)


def _fire(test_id: str, description: str, action: str) -> TestCase:
    return TestCase(test_id=test_id, object_id=PRICE_TRIGGER, origin="golden", description=description,
                    action=action)


GOLDEN_TESTS: dict[str, list[TestCase]] = {
    PRODUCT_LABEL: [
        _t("pl-01", PRODUCT_LABEL, "Trap: CHAR(10) padding kept by || and counted by LENGTH", p_product_id=201),
        _t("pl-02", PRODUCT_LABEL, "Same, another category", p_product_id=207),
        _t("pl-03", PRODUCT_LABEL, "Unknown product hits the NO_DATA_FOUND handler", p_product_id=999),
    ],
    ORDER_STATUS_LABEL: [
        _t("os-01", ORDER_STATUS_LABEL, "Happy path, NVL2 with a promo code", p_order_id=5001),
        _t("os-02", ORDER_STATUS_LABEL, "NVL2 on NULL appends nothing", p_order_id=5002),
        _t("os-03", ORDER_STATUS_LABEL, "Trap: the seed's '' promo code is NULL", p_order_id=5003),
        _t("os-04", ORDER_STATUS_LABEL, "Trap: DECODE matches a NULL status (Draft)", p_order_id=5004),
        _t("os-05", ORDER_STATUS_LABEL, "DECODE default", p_order_id=5005),
        _t("os-06", ORDER_STATUS_LABEL, "Unknown order hits the NO_DATA_FOUND handler", p_order_id=9999),
    ],
    ORDERS_FOR_CUSTOMER: [
        _t("rc-01", ORDERS_FOR_CUSTOMER, "REF cursor: two orders, newest first", p_customer_id=301),
        _t("rc-02", ORDERS_FOR_CUSTOMER, "REF cursor: a cancelled order", p_customer_id=304),
        _t("rc-03", ORDERS_FOR_CUSTOMER, "REF cursor: a NULL (draft) status", p_customer_id=303),
        _t("rc-04", ORDERS_FOR_CUSTOMER, "REF cursor: unknown customer, no rows", p_customer_id=999),
    ],
    SYNC_INVENTORY_COUNT: [
        _t("si-01", SYNC_INVENTORY_COUNT, "Trap: MERGE with UPDATE ... DELETE WHERE and INSERT ... WHERE",
           p_warehouse="BLR"),
        _t("si-02", SYNC_INVENTORY_COUNT, "Another warehouse: one matched row", p_warehouse="DEL"),
        _t("si-03", SYNC_INVENTORY_COUNT, "No counts: nothing changes", p_warehouse="XXX"),
    ],
    RESERVE_ORDER: [
        _t("ro-01", RESERVE_ORDER, "Happy path: BULK COLLECT, FORALL, descending sequence", p_order_id=5002),
        _t("ro-02", RESERVE_ORDER, "All-or-nothing stock check raises ORA-20011", p_order_id=5003),
        _t("ro-03", RESERVE_ORDER, "Wrong status raises ORA-20010", p_order_id=5001),
        _t("ro-04", RESERVE_ORDER, "Trap: a NULL status is not NEW", p_order_id=5004),
        _t("ro-05", RESERVE_ORDER, "Trap: unknown order must raise no-data-found", p_order_id=9999),
    ],
    PRICE_TRIGGER: [
        _fire("tp-01", "A line without a price takes the list price",
              "INSERT INTO order_lines (order_id, line_no, product_id, qty) VALUES (5002, 3, 205, 1)"),
        _fire("tp-02", "Trap: an explicit price is kept (the WHEN clause)",
              "INSERT INTO order_lines VALUES (5002, 3, 205, 1, 100, NULL)"),
        _fire("tp-03", "Trap: unknown product raises no-data-found before the FK check",
              "INSERT INTO order_lines (order_id, line_no, product_id, qty) VALUES (5002, 3, 999, 1)"),
        _fire("tp-04", "Another product's list price (a constant price would fail)",
              "INSERT INTO order_lines (order_id, line_no, product_id, qty) VALUES (5004, 2, 207, 2)"),
    ],
    LINE_AMOUNTS: [_view("vl-01", LINE_AMOUNTS, "NVL2: 0% counts as discounted; half-up rounding",
                         ["order_id", "line_no"])],
    ORDER_TOTALS: [_view("vt-01", ORDER_TOTALS, "View on a view", ["order_id"])],
    CUSTOMER_SALES: [_view("vc-01", CUSTOMER_SALES, "Trap: DECODE NULL tier; view on a view on a view",
                           ["customer_id"])],
    CATEGORY_TREE: [_view("ct-01", CATEGORY_TREE, "Trap: CONNECT BY with ROOT, ISLEAF and SYS_CONNECT_BY_PATH",
                          ["category_id"])],
}

#: Left out of table comparisons, as the payroll sample masks its sequence ids: Oracle does not roll a
#: sequence back, and moved_on is SYSDATE. So ro-01 does not check which line got which movement id.
MASKED_COLUMNS: dict[str, set[str]] = {"stock_movements": {"movement_id", "moved_on"}}


def _d(value: str | int) -> Decimal:
    return Decimal(str(value))


def _line(order_id, line_no, product_id, qty, unit_price, discounted, amount) -> dict:
    return {"order_id": _d(order_id), "line_no": _d(line_no), "product_id": _d(product_id), "qty": _d(qty),
            "unit_price": _d(unit_price), "discounted": discounted, "line_amount": _d(amount)}


def _category(category_id, parent_id, name, depth, path, root, is_leaf) -> dict:
    return {"category_id": _d(category_id), "parent_id": None if parent_id is None else _d(parent_id),
            "category_name": name, "depth": _d(depth), "category_path": path, "root_name": root,
            "is_leaf": _d(is_leaf)}


def _movement(product_id: int, qty_delta: int) -> dict:
    return {"warehouse_code": "BLR", "product_id": _d(product_id), "qty_delta": _d(qty_delta),
            "reason": "RESERVE", "order_id": _d(5002)}


def _ref_rows(*rows) -> list[dict]:
    return [{"order_id": _d(o), "order_date": dt.datetime(2026, 10, day), "status": s} for o, day, s in rows]


#: What Oracle must return, derived by hand (see the module docstring). Keys as in golden_tests.py.
ORACLE_EXPECTED: dict[str, dict] = {
    "pl-01": {"return_value": "PH-1001   |Aurora Phone|10"},
    "pl-02": {"return_value": "RF-9001   |Refurb Tablet|10"},
    "pl-03": {"return_value": None},
    "os-01": {"return_value": "Shipped (promo DIWALI10)"},
    "os-02": {"return_value": "Awaiting stock"},
    "os-03": {"return_value": "Awaiting stock"},
    "os-04": {"return_value": "Draft"},
    "os-05": {"return_value": "Unknown"},
    "os-06": {"return_value": None},
    # The rows fetched from the returned cursor (EXPECTED.md section 3). The harness calls a function
    # with SELECT f(...) and has no way to fetch from a cursor, so these rows can never be matched.
    "rc-01": {"rows": _ref_rows((5002, 5, "NEW"), (5001, 1, "SHIPPED"))},
    "rc-02": {"rows": _ref_rows((5005, 11, "CANCELLED"))},
    "rc-03": {"rows": _ref_rows((5004, 9, None))},
    "rc-04": {"rows": []},
    # The answer key can state the tables changed and the rows inserted. It cannot state updated or
    # deleted rows, so no updated value is checked here (ORD-F2): si-01..03 and ro-01 are weak there.
    "si-01": {"tables_changed": {"inventory"},
              "inserted": {"inventory": [{"warehouse_code": "BLR", "product_id": _d(205), "qty_on_hand": _d(6),
                                          "reorder_level": _d(0), "last_counted": dt.datetime(2026, 10, 15)}]}},
    "si-02": {"tables_changed": {"inventory"}, "inserted": {"inventory": []}},
    "si-03": {"tables_changed": set()},
    "ro-01": {"out_params": {"p_lines": _d(2)},
              "tables_changed": {"inventory", "stock_movements", "orders"},
              "inserted": {"stock_movements": [_movement(203, -1), _movement(204, -3)]}},
    "ro-02": {"error": "ORA-20011"},
    "ro-03": {"error": "ORA-20010"},
    "ro-04": {"error": "ORA-20010"},
    "ro-05": {"error": "ORA-01403"},
    "tp-01": {"tables_changed": {"order_lines"},
              "inserted": {"order_lines": [{"order_id": _d(5002), "line_no": _d(3), "product_id": _d(205),
                                            "qty": _d(1), "unit_price": _d("1299.00"), "discount_pct": None}]}},
    "tp-02": {"tables_changed": {"order_lines"},
              "inserted": {"order_lines": [{"order_id": _d(5002), "line_no": _d(3), "product_id": _d(205),
                                            "qty": _d(1), "unit_price": _d(100), "discount_pct": None}]}},
    "tp-03": {"error": "ORA-01403"},
    "tp-04": {"tables_changed": {"order_lines"},
              "inserted": {"order_lines": [{"order_id": _d(5004), "line_no": _d(2), "product_id": _d(207),
                                            "qty": _d(2), "unit_price": _d("9999.00"), "discount_pct": None}]}},
    "vl-01": {"rows": [
        _line(5001, 1, 201, 1, "24999.00", "Y", "22499.10"),
        _line(5001, 2, 206, 2, "499.00", "N", "998.00"),
        _line(5002, 1, 203, 1, "65999.00", "N", "65999.00"),
        _line(5002, 2, 204, 3, "2499.99", "Y", "7124.97"),
        _line(5003, 1, 202, 2, "18999.50", "N", "37999.00"),
        _line(5003, 2, 205, 1, "1299.00", "Y", "1299.00"),
        _line(5004, 1, 205, 3, "1299.00", "Y", "3409.88"),
        _line(5005, 1, 207, 1, "9999.00", "N", "9999.00")]},
    "vt-01": {"rows": [{"order_id": _d(o), "line_count": _d(n), "order_total": _d(t)} for o, n, t in (
        (5001, 2, "23497.10"), (5002, 2, "73123.97"), (5003, 2, "39298.00"), (5004, 1, "3409.88"),
        (5005, 1, "9999.00"))]},
    "vc-01": {"rows": [{"customer_id": _d(c), "customer_name": n, "tier_label": t, "order_count": _d(k),
                        "total_sales": _d(s)} for c, n, t, k, s in (
        (301, "Kavya Traders", "Gold", 2, "96621.07"), (302, "Mohan Stores", "Silver", 1, "39298.00"),
        (303, "Lata Retail", "Unassigned", 1, "3409.88"), (304, "Ravi Mart", "Standard", 0, "0"))]},
    # Compared in category_id order: no column carries ORDER SIBLINGS BY's order, so it is not checked.
    "ct-01": {"rows": [_category(*row) for row in (
        (1, None, "All Products", 1, "/All Products", "All Products", 0),
        (2, 1, "Electronics", 2, "/All Products/Electronics", "All Products", 0),
        (3, 1, "Home", 2, "/All Products/Home", "All Products", 0),
        (4, 2, "Phones", 3, "/All Products/Electronics/Phones", "All Products", 0),
        (5, 2, "Laptops", 3, "/All Products/Electronics/Laptops", "All Products", 1),
        (6, 3, "Kitchen", 3, "/All Products/Home/Kitchen", "All Products", 1),
        (7, 3, "Furniture", 3, "/All Products/Home/Furniture", "All Products", 1),
        (8, 4, "Phone Cases", 4, "/All Products/Electronics/Phones/Phone Cases", "All Products", 1),
        (9, None, "Clearance", 1, "/Clearance", "Clearance", 0),
        (10, 9, "Refurbished", 2, "/Clearance/Refurbished", "Clearance", 1))]},
}
