-- File 5 of 6: triggers. Each PL/SQL block ends with a line containing only '/'.

-- An order line inserted without a price takes the product's current list price.
-- A line inserted with a price keeps it. Unknown product -> ORA-01403 from the trigger
-- (raised before the foreign key on product_id is checked).
CREATE OR REPLACE TRIGGER order_lines_price_trg
BEFORE INSERT ON order_lines
FOR EACH ROW
WHEN (NEW.unit_price IS NULL)
BEGIN
  SELECT unit_price
    INTO :NEW.unit_price
    FROM products
   WHERE product_id = :NEW.product_id;
END order_lines_price_trg;
/
