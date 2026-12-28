-- File 3 of 6: standalone functions. Each PL/SQL block ends with a line containing only '/'.

-- Display label for a product: '<sku>|<name>|<length of sku>'.
-- sku is CHAR(10), so Oracle keeps its blank padding when concatenating and counts it in LENGTH.
CREATE OR REPLACE FUNCTION product_label (p_product_id IN NUMBER) RETURN VARCHAR2 AS
  v_sku  products.sku%TYPE;
  v_name products.product_name%TYPE;
BEGIN
  SELECT sku, product_name
    INTO v_sku, v_name
    FROM products
   WHERE product_id = p_product_id;

  RETURN v_sku || '|' || v_name || '|' || LENGTH(v_sku);
EXCEPTION
  WHEN NO_DATA_FOUND THEN
    RETURN NULL;
END product_label;
/

-- Human-readable order status, plus the promo code when there is one.
-- DECODE matches NULL to NULL (a NULL status is a draft). Unknown order -> NULL.
CREATE OR REPLACE FUNCTION order_status_label (p_order_id IN NUMBER) RETURN VARCHAR2 AS
  v_label VARCHAR2(60);
  v_promo orders.promo_code%TYPE;
BEGIN
  SELECT DECODE(status,
                'NEW',      'Awaiting stock',
                'RESERVED', 'Reserved',
                'SHIPPED',  'Shipped',
                NULL,       'Draft',
                            'Unknown'),
         promo_code
    INTO v_label, v_promo
    FROM orders
   WHERE order_id = p_order_id;

  RETURN v_label || NVL2(v_promo, ' (promo ' || v_promo || ')', '');
EXCEPTION
  WHEN NO_DATA_FOUND THEN
    RETURN NULL;
END order_status_label;
/

-- A customer's orders, newest first, as a REF cursor (SYS_REFCURSOR).
-- Unknown customer -> an open cursor with no rows (not an error).
CREATE OR REPLACE FUNCTION orders_for_customer (p_customer_id IN NUMBER) RETURN SYS_REFCURSOR AS
  v_rc SYS_REFCURSOR;
BEGIN
  OPEN v_rc FOR
    SELECT order_id, order_date, status
      FROM orders
     WHERE customer_id = p_customer_id
     ORDER BY order_date DESC, order_id;
  RETURN v_rc;
END orders_for_customer;
/
