# Orders & Inventory: a second demonstration sample

19 Oracle objects (8 tables, a descending sequence, 3 functions, 2 procedures, 1 trigger, 4 views)
with the traps listed in [EXPECTED.md](EXPECTED.md): CHAR(n) padding, DECODE with NULL, NVL2, `''`
as NULL, a REF cursor, MERGE with `DELETE WHERE`, an explicit cursor with BULK COLLECT and FORALL,
RAISE_APPLICATION_ERROR, a BEFORE INSERT trigger with WHEN, stacked views and CONNECT BY.

| File | What it is |
| --- | --- |
| `01_schema.sql` ... `06_views.sql` | the Oracle upload |
| `EXPECTED.md` | what each object must do, and the golden cases with Oracle's answers (written by hand) |
| `postgres_target/` | the PostgreSQL tables and rows the run is tested on, written by hand (see below) |
| `backend/tests/orders_sample_answers.py` | the same golden cases and answers, machine-readable, labelled hand-written |
| `backend/tests/test_orders_sample_demo.py` | runs the sample and checks every outcome below |

## How it is run

`backend/tests/test_orders_sample_demo.py` calls the demo worker's engine,
`demo_engine.run_demo_migration`, unchanged: the parser, readiness, the prepared-target check, the
rules converter with Gemini off, the restricted deployer (pv_deployer), the repair loop, and
PostgreSQL validation as pv_runner, judged by the answer key, on a throwaway database that is
dropped afterwards. For the length of one run the test lends the engine two inputs, and gives them
back afterwards:

- the target: `postgres_target/` instead of the payroll sample's `sample_target/`. Schema
  migration (M3) does not create targets yet. The run's own prepared-target check compares these
  tables with the Oracle DDL, so a target that drifts stops the run (five drifts are tested);
- the golden tests and answers from `orders_sample_answers.py`, added next to the payroll sample's.
  No payroll entry is replaced (the test checks that no id clashes).

No app code is changed. The demo as it ships, used from the web app, still runs only the payroll
sample. Uploaded there, this sample ends **not_run**: none of its tables are in the payroll target
(tested). To offer it in the web app, the demo engine would need to pick the target files and the
answer key for each upload. That is a separate change to the app and needs approval.

**No Oracle ran.** Every Oracle answer is written by hand from Oracle semantics. "Passed" below
means PostgreSQL matched those hand-written answers on the listed cases. It is not evidence that
Oracle returns them, and not a claim that the PostgreSQL object behaves like the Oracle one in
general.

## Outcome of every object in PixelVyne today

Run on 28 Dec 2026 at `233623f` + this sample. `EXPECTED_OUTCOMES` in the test holds the same table:
any change (a new pass above all) fails the test until this table is updated and explained.

| # | Object | Outcome | Evidence, or why not |
| --- | --- | --- | --- |
| 1-8 | the 8 tables | passed (schema check only) | Present in the target with the columns, types, NOT NULL, defaults and keys of the Oracle DDL. The reason says "prepared before the run, not migrated by it": the target was written by hand, and no data was migrated. |
| 9 | `movement_seq` | passed (schema check only) | Same check: START WITH, INCREMENT BY -1, MINVALUE, MAXVALUE and NO CYCLE match. |
| 10 | `product_label` | needs human (refused) | The CHAR(10) trap is detected: "LENGTH of CHAR(10) value v_sku: Oracle counts the blank padding, PostgreSQL does not". Nothing deployed, no test ran. |
| 11 | `order_status_label` | needs human (Gemini route) | NVL2 has no deterministic rule ("Oracle-only function"); Gemini is off. |
| 12 | `orders_for_customer` | needs human (Gemini route) | REF cursor; no rule. Even converted, the harness could not test it (ORD-F4). |
| 13 | `sync_inventory_count` | needs human (refused) | "CHAR(3) value warehouse_code compared with a VARCHAR2 value". A careful refusal: Oracle compares those without padding, PostgreSQL ignores trailing blanks. The MERGE trap is not reached. |
| 14 | `reserve_order` | needs human (Gemini route) | Explicit cursor, BULK COLLECT / FORALL, RAISE_APPLICATION_ERROR: no rules. |
| 15 | `order_lines_price_trg` | **passed, with tests** | Converted by the rules (sqlglot) on attempt 1, deployed, and tp-01, tp-02, tp-03 all passed: the list price is filled in, an explicit price is kept (the WHEN clause), and an unknown product raises no-data-found (P0002, from `SELECT ... INTO STRICT`) before the foreign key's 23503. |
| 16 | `v_order_line_amounts` | needs human (Gemini route) | NVL2: no rule. |
| 17 | `v_order_totals` | not converted (blocked) | Depends on `v_order_line_amounts`. |
| 18 | `v_customer_sales` | not converted (blocked) | Depends on `v_order_line_amounts` through `v_order_totals`. |
| 19 | `category_tree` | needs human (Gemini route) | CONNECT BY with CONNECT_BY_ROOT, CONNECT_BY_ISLEAF and ORDER SIBLINGS BY: no rule. |

The run is `completed`, with 0 Gemini requests, 1 object deployed and 1 tested. Each of the 7
needs-human objects has a ticket. No object passed without all of its golden tests passing (tested).

**Variant (labelled, not the sample).** With NVL2 written as CASE by hand and
`sync_inventory_count`'s parameter declared CHAR, the stacked views are reached:
`v_order_line_amounts` (vl-01, 8 rows), `v_order_totals` (vt-01, 5 rows) and `v_customer_sales`
(vc-01, 4 rows) pass through the rules on attempt 1. DECODE's NULL branch becomes
`WHEN c.tier IS NULL THEN 'Unassigned'`, so customer 303 is "Unassigned", not "Standard".
`sync_inventory_count` then stops at "No deterministic rule for: MERGE". These passes say nothing
about NVL2, which the variant removes.

## Findings (not fixed here)

| Id | Finding | Effect | How the test records it |
| --- | --- | --- | --- |
| ORD-F1 | A column with a non-literal default (`DEFAULT SYSDATE`) cannot be compared by the prepared-target check, and that one table stops the **whole** run (`not_run`, nothing converted). | The sample as committed on 9 Dec could not run at all, so `moved_on` lost its default here and `reserve_order` sets it. No false pass. | the expected outcome of the 9 Dec form |
| ORD-F2 | The answer key (recorded and hand-written answers) states the tables changed and the rows inserted, never the rows updated or deleted. | A MERGE that loses `DELETE WHERE` (row 206 kept with 0) is judged **passed** on si-01. A false pass, if such a conversion is ever produced. | strict xfail, plus today's outcome |
| ORD-F3 | For RAISE_APPLICATION_ERROR the answer key compares the error category only. The live comparator compares the message too (H2); the recorded path does not. | A version that raises "Order 5003 is not NEW" where Oracle raises ORA-20011 "Not enough stock..." is judged **passed** on ro-02. | strict xfail, plus today's outcome |
| ORD-F4 | The harness cannot fetch from a REF cursor, and an expected empty row set matches a function result that has no rows at all. | rc-01..rc-03 can never pass; rc-04 passes for **any** function, here one that returns every order. The object as a whole cannot pass, because rc-01..03 fail. | strict xfail, plus today's outcome |
| ORD-F5 | A view test compares rows in its `order_by` order; no column carries ORDER SIBLINGS BY's order. | ct-01 checks every value of `category_tree`, not its order. | documented (EXPECTED.md section 8) |
| ORD-F6 | The not_run reason for missing tables says "run scripts/seed_target.py --schema-only", which loads the payroll sample's tables. | Misleading advice for any other upload. | asserted in the not_run test |
| ORD-F7 | NVL2 has no deterministic rule. | The two views with no hidden trap cannot pass in the demo; the trap-free part of the sample shows no clean pass. A gap, not a false pass. | the expected outcome |

Also seen, not a defect: the DDL reader logs "contains unsupported syntax. Falling back to parsing
as a 'Command'" for the PL/SQL files (sqlglot warnings, noise only).

## What the tests prove, and what they do not

| Test | Proves | Does not prove |
| --- | --- | --- |
| every object ends as above | today's routing, refusals, blocking and passes for all 19 objects; any change fails | anything about Oracle |
| nothing passes without its golden tests; the trigger passes with STRICT | the one converted object ran tp-01..03 and all matched the hand-written answers | that the trigger matches Oracle beyond those three inserts |
| tables and sequence checked against the Oracle DDL; five drifted targets refused | the hand-written target matches the DDL; a swapped composite key, an ascending sequence, a wrong MAXVALUE, `varchar` for `char(10)` and a lost default are each refused | that data would migrate (nothing migrates data yet); foreign-key drifts were probed by hand only (they are refused), not committed as tests, to stay clear of the foreign-key work |
| a faithful PostgreSQL version passes every answer (18 cases); a literal one fails exactly pl-01, pl-02, os-04, si-01, ro-05 | the hand-written answers are consistent and can tell the traps apart | that Oracle returns them |
| variant | the stacked views and DECODE NULL convert and pass through the rules | NVL2 handling (removed in the variant) |
| ORD-F1, F2, F3, F4, F6 tests | each of those findings exists at `233623f` | that a fix would be right: they only pin today's behaviour |

## Known limitations

- No live Oracle: every answer is hand-written. The first Oracle run is the authority.
- The target is hand-written (M3 does not create targets yet); the run checks it against the DDL.
- Gemini is off, so 7 of the 10 code objects stop at "needs the Gemini fallback" or a refusal, and
  2 more are blocked. The MERGE, BULK COLLECT, REF cursor and CONNECT BY traps are not exercised by
  any conversion; only the hand-written PostgreSQL versions exercise the answer key for them.
- `movement_id` and `moved_on` are masked, so which order line got which sequence value is not
  checked.
- The web app's demo does not offer this sample (see "How it is run").
