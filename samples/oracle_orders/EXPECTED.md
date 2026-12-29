# Expected behaviour: Orders & Inventory sample system

The second PixelVyne sample (the first is `samples/oracle/`, Employee & Payroll). Same idea:
this file is the "functional responsibility" input and the golden answer key. Each object
lists what it must do, golden test cases with the result Oracle should produce, and the
migration trap it carries.

**Wired in, as a test only.** `backend/tests/test_orders_sample_demo.py` runs this folder through
the demo engine; [README.md](README.md) says what every object ends as in PixelVyne today, why, and
which findings the sample exposes. Today the sample itself ends **not_run** (finding ORD-F1:
`stock_movements.moved_on DEFAULT SYSDATE`); the test reaches the other objects through a labelled
variant of that column. The demo as it ships (the web app) does not use this sample, and the sample
stays out of it until the answer key is fixed (ORD-F2, ORD-F3) and reviewed.

**Not verified.** The answer key cannot check an updated value or a deleted row. So UPDATE and DELETE
work (`sync_inventory_count`, `reserve_order`) must not be called verified, whatever passes. INSERTs
in procedures are checked only as far as the answer key goes: the new rows and their unmasked columns.

**How the golden values were made: by hand, never on Oracle.** No Oracle database was available.
The values were derived from Oracle semantics and the seed rows. The original commit (9 Dec) also
reports a cross-check with a hand-written, Oracle-like emulation on PostgreSQL 16.15; that run is not
in the repository and was not repeated. What was repeated (28 Dec), by the test above, on
PostgreSQL 16: hand-written PostgreSQL versions of `product_label`, `order_status_label`,
`sync_inventory_count`, `reserve_order` and `category_tree` match every answer of their 18 cases.
PixelVyne's own conversion of the trigger matches its 4 cases in the moved_on variant. The three
stacked views match their 3 cases only in the NVL2 variant, where NVL2 is rewritten as CASE by hand
(README.md). In the sample itself nothing is converted. That shows the answers are consistent
with a faithful PostgreSQL translation. It does not show that Oracle returns them, and for the two
procedures it does not show much: see "What the test can check" in sections 4 and 5. The machine-readable copy is `backend/tests/orders_sample_answers.py`, labelled
hand-written. **The first real Oracle run is the authority:** if it disagrees with this file,
trust Oracle and fix both files. Section 10 lists the Oracle-semantics claims and how sure each one
is.

All cases assume the seed data in `02_seed_data.sql`, freshly loaded, and run inside a
transaction that is rolled back afterwards.

---

## Object inventory (19 objects)

| # | Object | Type | File | Depends on | Patterns |
| --- | --- | --- | --- | --- | --- |
| 1 | `product_categories` | table | 01 | itself (parent_id) | self-referencing FK (hierarchy) |
| 2 | `products` | table | 01 | product_categories | **CHAR(10)** sku, CHAR(1) status, UNIQUE |
| 3 | `customers` | table | 01 | | CHAR(1) nullable tier |
| 4 | `orders` | table | 01 | customers | CHAR(3), nullable status (draft) |
| 5 | `order_lines` | table | 01 | orders, products | **composite PK** (order_id, line_no) |
| 6 | `inventory` | table | 01 | products | **composite PK** (warehouse_code, product_id) |
| 7 | `inventory_counts` | table | 01 | | **composite PK**; MERGE source |
| 8 | `stock_movements` | table | 01 | | `DEFAULT SYSDATE` (stops the whole run today: finding ORD-F1) |
| 9 | `movement_seq` | sequence | 01 | | **descending** (INCREMENT BY -1), MAXVALUE, CACHE |
| 10 | `product_label` | function | 03 | products | **CHAR(n)** padding in `\|\|` and `LENGTH` |
| 11 | `order_status_label` | function | 03 | orders | **DECODE** with NULL, **NVL2**, `''` |
| 12 | `orders_for_customer` | function | 03 | orders | **REF cursor** (`SYS_REFCURSOR`) |
| 13 | `sync_inventory_count` | procedure | 04 | inventory, inventory_counts | **MERGE** with `DELETE WHERE` and insert `WHERE` |
| 14 | `reserve_order` | procedure | 04 | orders, order_lines, inventory, stock_movements, movement_seq | **explicit parameterised cursor**, **BULK COLLECT**, FORALL, RAISE_APPLICATION_ERROR, descending sequence |
| 15 | `order_lines_price_trg` | trigger | 05 | order_lines, products | BEFORE INSERT with `WHEN`, `SELECT INTO :NEW` |
| 16 | `v_order_line_amounts` | view | 06 | order_lines | **NVL2** |
| 17 | `v_order_totals` | view | 06 | v_order_line_amounts | **view on a view** |
| 18 | `v_customer_sales` | view | 06 | v_order_totals, orders, customers | **view on a view on a view**, DECODE with NULL |
| 19 | `category_tree` | view | 06 | product_categories | **CONNECT BY**, LEVEL, SYS_CONNECT_BY_PATH, CONNECT_BY_ROOT, CONNECT_BY_ISLEAF, ORDER SIBLINGS BY |

Creation order: the files in name order (01 → 06). Inside `06_views.sql` the stacked views are
in dependency order.

---

## 1. `product_label` (function)

**Responsibility:** `'<sku>|<name>|<length of sku>'`. `sku` is `CHAR(10)`, so Oracle keeps its
blank padding when concatenating, and `LENGTH` counts the padding. Unknown product → NULL.

| Test | p_product_id | Oracle return | Why it exists |
| --- | --- | --- | --- |
| pl-01 | 201 | `PH-1001   \|Aurora Phone\|10` (3 blanks after the sku) | CHAR padding kept and counted |
| pl-02 | 207 | `RF-9001   \|Refurb Tablet\|10` | Same, other category |
| pl-03 | 999 | NULL | NO_DATA_FOUND handler |

**Trap:** PostgreSQL `char(n)` drops trailing blanks in most operations. A literal `||`
conversion returns **`PH-1001|Aurora Phone|7`** (padding lost and not counted). `CONCAT` keeps the
padding, but `length()` still returns 7, giving **`PH-1001   |Aurora Phone|7`**. Both were checked
on PostgreSQL 16.15.

---

## 2. `order_status_label` (function)

**Responsibility:** readable status: NEW → `Awaiting stock`, RESERVED → `Reserved`, SHIPPED →
`Shipped`, NULL → `Draft`, anything else → `Unknown`. Then ` (promo <code>)` is added when the
order has a promo code. Unknown order → NULL.

| Test | p_order_id | Oracle return | Why it exists |
| --- | --- | --- | --- |
| os-01 | 5001 | `Shipped (promo DIWALI10)` | Happy path, NVL2 with a value |
| os-02 | 5002 | `Awaiting stock` | NVL2 on NULL returns `''` (NULL in Oracle), so nothing is appended |
| os-03 | 5003 | `Awaiting stock` | **Trap.** Seeded with promo `''`, which Oracle stored as NULL |
| os-04 | 5004 | `Draft` | **Trap.** DECODE matches NULL status |
| os-05 | 5005 | `Unknown` | DECODE default |
| os-06 | 9999 | NULL | NO_DATA_FOUND handler |

**Traps:**
- DECODE treats NULL = NULL. A literal `CASE status WHEN NULL` never matches, so **os-04 returns
  `Unknown` instead of `Draft`**.
- NVL2's third argument is `''`, which is NULL in Oracle, and Oracle's `||` ignores NULL.
- If the seed data is hand-ported to PostgreSQL with `''` kept, order 5003 has a real empty
  promo code, and **os-03 returns `Awaiting stock (promo )`**. Data copied *from* Oracle already
  holds NULL, so this trap only bites hand-ported seed scripts.
- Without `STRICT`, os-06 never reaches its handler, but the result is still NULL (`NULL || ''` is
  NULL in PostgreSQL), so os-06 does not catch a missing `STRICT`. (Corrected 28 Dec: the 9 Dec
  summary listed os-06 as failing.)

---

## 3. `orders_for_customer` (function, REF cursor)

**Responsibility:** opens and returns a cursor over the customer's orders: `order_id,
order_date, status`, newest first, ties by order_id. Unknown customer → an open cursor with no
rows, not an error.

| Test | p_customer_id | Rows fetched from the cursor, in order |
| --- | --- | --- |
| rc-01 | 301 | (5002, 2026-10-05, NEW), (5001, 2026-10-01, SHIPPED) |
| rc-02 | 304 | (5005, 2026-10-11, CANCELLED) |
| rc-03 | 303 | (5004, 2026-10-09, NULL) |
| rc-04 | 999 | no rows |

**Trap:** PostgreSQL returns a `refcursor`, which the caller must `FETCH` inside the same
transaction. A test harness that just calls the function and reads a scalar sees only the
cursor's name. The golden test therefore compares the **fetched rows**.

The test ids were oc-01..oc-04 until 28 Dec; they are rc-01..rc-04 because the payroll sample's
`org_chart` already uses oc-01. **The PixelVyne harness cannot fetch from a cursor** (it calls a
function with `SELECT f(...)` and reads one value), so rc-01..rc-03 can never pass, and rc-04
passes for any function at all (finding ORD-F4).

---

## 4. `sync_inventory_count` (procedure, MERGE)

**Responsibility:** merge the warehouse's counts from `inventory_counts` into `inventory`:
- product already stocked → `qty_on_hand` and `last_counted` updated; if the new quantity is 0,
  the row is then deleted;
- product not stocked yet → a new row (reorder_level 0), **only if the count is above 0**.

**Golden test si-01:** `sync_inventory_count('BLR')`, then
`SELECT * FROM inventory WHERE warehouse_code = 'BLR' ORDER BY product_id` → 4 rows:

| product_id | qty_on_hand | reorder_level | last_counted | Why |
| --- | --- | --- | --- | --- |
| 201 | 8 | 5 | 2026-10-15 | matched, updated (10 → 8) |
| 203 | 2 | 1 | 2026-09-30 | not in the count: untouched |
| 204 | 5 | 2 | 2026-09-30 | not in the count: untouched |
| 205 | 6 | 0 | 2026-10-15 | not matched, inserted |

Product 206 (counted 0) is **gone**, and product 202 (counted 0, not stocked) was **not
inserted**. DEL rows are unchanged.

| Test | Call | Expected |
| --- | --- | --- |
| si-02 | `sync_inventory_count('DEL')` | DEL 202: 1 → 5, last_counted 2026-10-16; other DEL rows unchanged; BLR unchanged |
| si-03 | `sync_inventory_count('XXX')` | no change anywhere |

**Traps:** PostgreSQL 15+ has MERGE, but not Oracle's `UPDATE … DELETE WHERE` or `INSERT …
WHERE` forms. They must become `WHEN MATCHED AND … THEN DELETE` and `WHEN NOT MATCHED AND … THEN
INSERT`. Oracle evaluates `DELETE WHERE` on the **updated** values, so the PostgreSQL condition
must test the incoming `counted_qty`, not the old `qty_on_hand`. Dropping both clauses gives
**6 rows: 206 kept with 0, and 202 inserted with 0** (checked on PostgreSQL 16.15).

**What the test can check (finding ORD-F2).** The answer key states which tables change and which
rows are inserted. It cannot state an updated value or a deleted row (its format has no field for
them, and adding one is an app change, not made here). So the si- cases check only that
`inventory` changes and which rows are new: si-01 catches the extra 202 row of a version that drops
both clauses, but these wrong versions pass all three cases today (strict xfails in the test):
- `DELETE WHERE` lost: 206 is kept with 0;
- `UPDATE SET qty_on_hand = i.qty_on_hand + c.counted_qty`: 201 becomes 18, not 8.

---

## 5. `reserve_order` (procedure, explicit cursor + BULK COLLECT)

**Responsibility:** for a NEW order, check every line against stock at the order's ship
warehouse first. If any line lacks stock: ORA-20011, nothing changes. Otherwise:
- reduce stock;
- write one `stock_movements` row per line, in line order, with ids from the descending
  `movement_seq`;
- set the order to RESERVED;
- return the line count.

A status other than NEW (NULL included) → ORA-20010. Unknown order → ORA-01403.

**Golden test ro-01:** `reserve_order(5002, p_lines)` → `p_lines = 2`, and:
- `inventory` BLR 203: 2 → **1**; BLR 204: 5 → **2**; nothing else changes.
- `stock_movements` +2 rows (`moved_on` = SYSDATE, from the column's default; in the test both `movement_id` and `moved_on` are
  masked, as the payroll sample masks its sequence ids, so which line got which id is not checked):

| movement_id | warehouse_code | product_id | qty_delta | reason | order_id |
| --- | --- | --- | --- | --- | --- |
| 899998 | BLR | 203 | -1 | RESERVE | 5002 |
| 899997 | BLR | 204 | -3 | RESERVE | 5002 |

- `orders` 5002 status → `RESERVED`.

**What the test can check (finding ORD-F2).** ro-01 checks `p_lines`, that `inventory`,
`stock_movements` and `orders` change, and the two new movement rows (ids masked). It cannot check
an updated value, so these wrong versions pass all five ro- cases today (strict xfails in the
test): one that sets the order to `SHIPPED`, and one that takes twice the stock (203 → 0,
204 → -1). ro-02..05 check the error's category only (finding ORD-F3): a version that raises
"Order 5003 is not NEW" for ro-02 passes too.

| Test | p_order_id | Oracle outcome | Why it exists |
| --- | --- | --- | --- |
| ro-02 | 5003 | ORA-20011 `Not enough stock for product 202`; no changes | All-or-nothing check (DEL has 1, needs 2) |
| ro-03 | 5001 | ORA-20010 `Order 5001 is not NEW` | Wrong status |
| ro-04 | 5004 | ORA-20010 `Order 5004 is not NEW` | NULL status is not NEW |
| ro-05 | 9999 | ORA-01403 no data found | Unhandled missing row |

**Traps:**
- **Descending sequence.** If `INCREMENT BY -1` or `MAXVALUE` is lost, the ids come out as
  899998, 899999, and 899999 already exists, so the insert fails (duplicate key).
- **Collections.** `BULK COLLECT`, `TABLE OF … %TYPE` and `FORALL` have no PL/pgSQL
  equivalent. They become arrays or a set-based UPDATE/INSERT, and line order must be preserved
  for the ids.
- `RAISE_APPLICATION_ERROR` → `RAISE EXCEPTION` with a SQLSTATE; the message text must match.
  The answer key cannot check that today: it compares the error's category only (finding ORD-F3).
- Without `STRICT`, **ro-05 raises ORA-20010-style "not NEW" instead of no-data-found**, because
  the status is NULL.

---

## 6. `order_lines_price_trg` (trigger)

**Responsibility:** an order line inserted without a price takes the product's list price; an
explicit price is kept.

| Test | Action | Expected |
| --- | --- | --- |
| tp-01 | `INSERT INTO order_lines (order_id, line_no, product_id, qty) VALUES (5002, 3, 205, 1)` | row has unit_price **1299.00** |
| tp-02 | `INSERT INTO order_lines VALUES (5002, 3, 205, 1, 100, NULL)` | unit_price stays **100** |
| tp-03 | `INSERT INTO order_lines (order_id, line_no, product_id, qty) VALUES (5002, 3, 999, 1)` | error ORA-01403 from the trigger (before the FK check) |
| tp-04 | `INSERT INTO order_lines (order_id, line_no, product_id, qty) VALUES (5004, 2, 207, 2)` | row has unit_price **9999.00** (added 28 Dec: a trigger that always fills 1299.00 fails here) |

**Trap:** PostgreSQL needs a trigger function. Without `STRICT`, tp-03 fails later, with a
**foreign-key violation (23503) instead of no-data-found**.

---

## 7. `v_order_line_amounts`, `v_order_totals`, `v_customer_sales` (stacked views)

`line_amount = ROUND(qty × unit_price × (1 − discount_pct/100), 2)`, with a NULL discount meaning
0%. `discounted` = `Y` whenever discount_pct is not NULL (0% counts).

**vl-01:** `SELECT order_id, line_no, discounted, line_amount FROM v_order_line_amounts ORDER BY 1, 2`

| order_id | line_no | discounted | line_amount | Note |
| --- | --- | --- | --- | --- |
| 5001 | 1 | Y | 22499.10 | 10% |
| 5001 | 2 | N | 998.00 | |
| 5002 | 1 | N | 65999.00 | |
| 5002 | 2 | Y | 7124.97 | 7124.9715 |
| 5003 | 1 | N | 37999.00 | |
| 5003 | 2 | Y | 1299.00 | 0% is still "discounted" |
| 5004 | 1 | Y | 3409.88 | 3409.875 rounds half up |
| 5005 | 1 | N | 9999.00 | |

**vt-01:** `SELECT * FROM v_order_totals ORDER BY order_id`
→ (5001, 2, 23497.10), (5002, 2, 73123.97), (5003, 2, 39298.00), (5004, 1, 3409.88), (5005, 1, 9999.00)

**vc-01:** `SELECT * FROM v_customer_sales ORDER BY customer_id`

| customer_id | customer_name | tier_label | order_count | total_sales | Note |
| --- | --- | --- | --- | --- | --- |
| 301 | Kavya Traders | Gold | 2 | 96621.07 | |
| 302 | Mohan Stores | Silver | 1 | 39298.00 | |
| 303 | Lata Retail | Unassigned | 1 | 3409.88 | **Trap:** NULL tier; the draft order counts |
| 304 | Ravi Mart | Standard | 0 | 0 | Only order is cancelled |

**Traps:** NVL2 → CASE; DECODE NULL → `IS NULL` (a literal CASE gives 303 `Standard`). The three
views must be created in order, which tests the dependency graph.

---

## 8. `category_tree` (view, CONNECT BY)

**Responsibility:** every category from both roots, depth-first, with siblings (and roots)
sorted by name. Columns: depth (root = 1), path from the root with `/` before each name, root
name, and leaf flag (1 = no children).

**Golden test ct-01:** `SELECT * FROM category_tree` returns 10 rows **in this order**:

| category_id | parent_id | category_name | depth | category_path | root_name | is_leaf |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | | All Products | 1 | /All Products | All Products | 0 |
| 2 | 1 | Electronics | 2 | /All Products/Electronics | All Products | 0 |
| 5 | 2 | Laptops | 3 | /All Products/Electronics/Laptops | All Products | 1 |
| 4 | 2 | Phones | 3 | /All Products/Electronics/Phones | All Products | 0 |
| 8 | 4 | Phone Cases | 4 | /All Products/Electronics/Phones/Phone Cases | All Products | 1 |
| 3 | 1 | Home | 2 | /All Products/Home | All Products | 0 |
| 7 | 3 | Furniture | 3 | /All Products/Home/Furniture | All Products | 1 |
| 6 | 3 | Kitchen | 3 | /All Products/Home/Kitchen | All Products | 1 |
| 9 | | Clearance | 1 | /Clearance | Clearance | 0 |
| 10 | 9 | Refurbished | 2 | /Clearance/Refurbished | Clearance | 1 |

The seed inserts categories out of alphabetical order, so insert order cannot fake the result.

**Traps:**
- A recursive CTE needs a sort key that carries the path of names, to reproduce `ORDER SIBLINGS
  BY`. Sorting by the path string is not a safe substitute: it depends on the
  collation and on how `/` and spaces compare with letters.
- `CONNECT_BY_ROOT` (carry the root's name down) and `CONNECT_BY_ISLEAF` (a "has no children"
  check) have no direct equivalent. This goes beyond the first sample's `org_chart`.
- **What the test checks:** ct-01 compares the rows in `category_id` order, because no column carries
  the ORDER SIBLINGS BY order. Every value is checked; the order of the view is not.
- **Order caveat:** Oracle returns the view's ORDER SIBLINGS order for a plain `SELECT *`, but a
  query on a view without its own ORDER BY is not formally guaranteed. Confirm it on the first
  Oracle run.

---

## 9. Tables, data and the sequence (for schema and data migration, M3)

| Check | Expected |
| --- | --- |
| Composite PKs | `order_lines (order_id, line_no)`, `inventory (warehouse_code, product_id)`, `inventory_counts (warehouse_code, product_id)` keep their column order |
| CHAR(n) | `products.sku` stays `char(10)` with padding: `octet_length(sku) = 10` for every row; CHAR(1)/CHAR(3) keep their lengths |
| `''` in seed | `orders.promo_code` for 5003 is **NULL** after copying (Oracle stored NULL) |
| Self-FK | `product_categories.parent_id` FK to itself; rows need parents before children, or deferred/after-load constraints |
| Defaults | `products.status DEFAULT 'A'`, `inventory.reorder_level DEFAULT 0`, `stock_movements.moved_on DEFAULT SYSDATE` (→ a PostgreSQL date/time default) |
| Row counts | product_categories 10, products 7, customers 4, orders 5, order_lines 8, inventory 7, inventory_counts 5, stock_movements 2 |
| `movement_seq` | descending: INCREMENT BY -1, MAXVALUE 900000, MINVALUE 1, NOCYCLE, CACHE 20. With the M3 descending rule (`min(LAST_NUMBER, lowest copied id + increment)` = `min(899998, 899999 − 1)`), the **next value must be 899998**. An ascending rule would give 900001, which is above MAXVALUE: the sequence would be exhausted. |

---

## 10. Confidence in the Oracle semantics used (not run on Oracle)

| Claim | Confidence | Basis |
| --- | --- | --- |
| `''` inserted into VARCHAR2 is stored as NULL | Certain | Documented Oracle behaviour |
| DECODE matches NULL to NULL | Certain | Documented |
| CHAR(n) values are blank-padded; padding kept in `\|\|`, counted by LENGTH | Certain | Documented |
| MERGE `DELETE WHERE` applies only to rows updated by the merge, evaluated after the update | High | Oracle MERGE reference |
| `WHEN NOT MATCHED … INSERT … WHERE` filters inserts | High | Oracle MERGE reference |
| FORALL + NEXTVAL assigns ids in index order (899998 to line 1) | High | Usual behaviour; confirm on first run |
| ORDER SIBLINGS BY order survives `SELECT *` from the view | Medium-high | Practice, not a formal guarantee (section 8) |
| BEFORE-row trigger error comes before the FK check (tp-03) | High | Row triggers fire before constraint checks |
| Error stacks: ro-05 / tp-03 also show ORA-06512 (and ORA-04088 for the trigger) lines | High | Compare the first ORA- code only |

---

## Summary: what a literal conversion gets wrong

| Object | Failing tests | Root cause |
| --- | --- | --- |
| product_label | pl-01, pl-02 | CHAR(n) padding / LENGTH |
| order_status_label | os-04 (os-03 with a hand-ported seed) | DECODE NULL; `''` (the 9 Dec version also listed os-06 for a missing `STRICT`; it still returns NULL, so it does not fail) |
| orders_for_customer | all, if the harness does not FETCH | REF cursor |
| sync_inventory_count | si-01 | MERGE DELETE WHERE / insert WHERE |
| reserve_order | ro-05 (no `STRICT`); ro-01 only if the target's sequence ascends, which the prepared-target check refuses first (the 9 Dec version listed ro-01 without this condition) | descending sequence; collections; no `STRICT` |
| order_lines_price_trg | tp-03 | no `STRICT` |
| v_customer_sales | vc-01 (row 303) | DECODE NULL |
| v_order_line_amounts, v_order_totals | none expected if converted correctly | NVL2 rewrite only |
| category_tree | ct-01 | CONNECT BY with ROOT, ISLEAF, ORDER SIBLINGS |

Two views deliberately have no hidden semantic trap, so a run shows clean passes too. Today they
do not: NVL2 has no deterministic rule, so `v_order_line_amounts` waits for Gemini or a person and
both views above it are blocked. They pass only in the labelled NVL2 variant (README.md).

`backend/tests/test_orders_sample_demo.py` holds a literal PostgreSQL version of product_label,
order_status_label, sync_inventory_count and reserve_order, and checks that the answer key fails
exactly pl-01, pl-02, os-04, si-01 and ro-05 for them.
