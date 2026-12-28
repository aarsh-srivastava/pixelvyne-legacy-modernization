-- File 4 of 6: standalone procedures. Each PL/SQL block ends with a line containing only '/'.

-- Merge one warehouse's stock count (inventory_counts) into inventory:
--   * product already stocked  -> quantity and count date updated;
--     if the new quantity is 0, the inventory row is then removed (MERGE ... DELETE WHERE);
--   * product not yet stocked  -> a new inventory row, but only when the count is above 0.
-- Other warehouses' counts are ignored.
CREATE OR REPLACE PROCEDURE sync_inventory_count (p_warehouse IN VARCHAR2) AS
BEGIN
  MERGE INTO inventory i
  USING (SELECT warehouse_code, product_id, counted_qty, counted_on
           FROM inventory_counts
          WHERE warehouse_code = p_warehouse) c
     ON (i.warehouse_code = c.warehouse_code AND i.product_id = c.product_id)
  WHEN MATCHED THEN
    UPDATE SET i.qty_on_hand  = c.counted_qty,
               i.last_counted = c.counted_on
    DELETE WHERE i.qty_on_hand = 0
  WHEN NOT MATCHED THEN
    INSERT (warehouse_code, product_id, qty_on_hand, reorder_level, last_counted)
    VALUES (c.warehouse_code, c.product_id, c.counted_qty, 0, c.counted_on)
    WHERE c.counted_qty > 0;
END sync_inventory_count;
/

-- Reserve stock for a NEW order at its ship warehouse.
-- All lines are checked first; if any line lacks stock, nothing changes and
-- ORA-20011 is raised. Otherwise stock is reduced, one stock_movements row is written
-- per line (ids from the descending movement_seq, in line order; moved_on = SYSDATE), the order becomes
-- RESERVED, and p_lines returns the number of lines.
-- Not NEW (including a NULL/draft status) -> ORA-20010. Unknown order -> ORA-01403.
CREATE OR REPLACE PROCEDURE reserve_order (
  p_order_id IN  NUMBER,
  p_lines    OUT NUMBER
) AS
  CURSOR c_lines (cp_order_id NUMBER) IS
    SELECT product_id, qty
      FROM order_lines
     WHERE order_id = cp_order_id
     ORDER BY line_no;

  TYPE t_product_ids IS TABLE OF order_lines.product_id%TYPE;
  TYPE t_qtys        IS TABLE OF order_lines.qty%TYPE;
  v_product_ids t_product_ids;
  v_qtys        t_qtys;

  v_warehouse orders.ship_warehouse%TYPE;
  v_status    orders.status%TYPE;
  v_have      inventory.qty_on_hand%TYPE;
BEGIN
  SELECT ship_warehouse, status
    INTO v_warehouse, v_status
    FROM orders
   WHERE order_id = p_order_id
     FOR UPDATE;

  IF v_status IS NULL OR v_status <> 'NEW' THEN
    RAISE_APPLICATION_ERROR(-20010, 'Order ' || p_order_id || ' is not NEW');
  END IF;

  OPEN c_lines(p_order_id);
  FETCH c_lines BULK COLLECT INTO v_product_ids, v_qtys;
  CLOSE c_lines;

  FOR i IN 1 .. v_product_ids.COUNT LOOP
    BEGIN
      SELECT qty_on_hand
        INTO v_have
        FROM inventory
       WHERE warehouse_code = v_warehouse
         AND product_id = v_product_ids(i)
         FOR UPDATE;
    EXCEPTION
      WHEN NO_DATA_FOUND THEN
        v_have := 0;
    END;
    IF v_have < v_qtys(i) THEN
      RAISE_APPLICATION_ERROR(-20011, 'Not enough stock for product ' || v_product_ids(i));
    END IF;
  END LOOP;

  FORALL i IN 1 .. v_product_ids.COUNT
    UPDATE inventory
       SET qty_on_hand = qty_on_hand - v_qtys(i)
     WHERE warehouse_code = v_warehouse
       AND product_id = v_product_ids(i);

  FORALL i IN 1 .. v_product_ids.COUNT
    INSERT INTO stock_movements (movement_id, warehouse_code, product_id, qty_delta, reason, order_id, moved_on)
    VALUES (movement_seq.NEXTVAL, v_warehouse, v_product_ids(i), -v_qtys(i), 'RESERVE', p_order_id, SYSDATE);

  UPDATE orders
     SET status = 'RESERVED'
   WHERE order_id = p_order_id;

  p_lines := v_product_ids.COUNT;
END reserve_order;
/
