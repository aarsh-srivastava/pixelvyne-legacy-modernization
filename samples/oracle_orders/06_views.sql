-- File 6 of 6: views. Plain SQL, each statement ends with ';'.
-- Three of them are stacked: v_customer_sales -> v_order_totals -> v_order_line_amounts,
-- so they must be created (and migrated) in this order.

-- One row per order line with its amount after discount.
-- NVL2: any non-NULL discount_pct (0 included) counts as "discounted".
CREATE OR REPLACE VIEW v_order_line_amounts AS
SELECT l.order_id,
       l.line_no,
       l.product_id,
       l.qty,
       l.unit_price,
       NVL2(l.discount_pct, 'Y', 'N')                                          AS discounted,
       ROUND(l.qty * l.unit_price * (1 - NVL2(l.discount_pct, l.discount_pct / 100, 0)), 2) AS line_amount
  FROM order_lines l;

-- View on a view: one row per order.
CREATE OR REPLACE VIEW v_order_totals AS
SELECT order_id,
       COUNT(*)         AS line_count,
       SUM(line_amount) AS order_total
  FROM v_order_line_amounts
 GROUP BY order_id;

-- View on a view on a view: one row per customer. Cancelled orders are left out;
-- drafts (NULL status) count. DECODE maps a NULL tier to 'Unassigned'.
CREATE OR REPLACE VIEW v_customer_sales AS
SELECT c.customer_id,
       c.customer_name,
       DECODE(c.tier, 'G', 'Gold', 'S', 'Silver', NULL, 'Unassigned', 'Standard') AS tier_label,
       COUNT(t.order_id)          AS order_count,
       NVL(SUM(t.order_total), 0) AS total_sales
  FROM customers c
  LEFT JOIN orders o
    ON o.customer_id = c.customer_id
   AND NVL(o.status, 'DRAFT') <> 'CANCELLED'
  LEFT JOIN v_order_totals t
    ON t.order_id = o.order_id
 GROUP BY c.customer_id, c.customer_name, c.tier;

-- Category hierarchy (two roots), depth-first with siblings sorted by name.
CREATE OR REPLACE VIEW category_tree AS
SELECT category_id,
       parent_id,
       category_name,
       LEVEL                                  AS depth,
       SYS_CONNECT_BY_PATH(category_name, '/') AS category_path,
       CONNECT_BY_ROOT category_name          AS root_name,
       CONNECT_BY_ISLEAF                      AS is_leaf
  FROM product_categories
 START WITH parent_id IS NULL
CONNECT BY PRIOR category_id = parent_id
 ORDER SIBLINGS BY category_name;
