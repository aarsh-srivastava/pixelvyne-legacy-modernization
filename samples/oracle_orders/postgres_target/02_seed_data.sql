-- The rows of samples/oracle_orders/02_seed_data.sql, as they would arrive after copying them
-- out of Oracle. One difference in text, none in data: order 5003's promo code is written NULL,
-- because Oracle stored the '' of its seed script as NULL (EXPECTED.md, os-03).

INSERT INTO product_categories VALUES (9,  NULL, 'Clearance');
INSERT INTO product_categories VALUES (1,  NULL, 'All Products');
INSERT INTO product_categories VALUES (3,  1,    'Home');
INSERT INTO product_categories VALUES (2,  1,    'Electronics');
INSERT INTO product_categories VALUES (4,  2,    'Phones');
INSERT INTO product_categories VALUES (5,  2,    'Laptops');
INSERT INTO product_categories VALUES (6,  3,    'Kitchen');
INSERT INTO product_categories VALUES (7,  3,    'Furniture');
INSERT INTO product_categories VALUES (8,  4,    'Phone Cases');
INSERT INTO product_categories VALUES (10, 9,    'Refurbished');

INSERT INTO products VALUES (201, 'PH-1001', 4,  'Aurora Phone',     24999.00, 'A');
INSERT INTO products VALUES (202, 'PH-1002', 4,  'Nimbus Phone',     18999.50, 'A');
INSERT INTO products VALUES (203, 'LP-2001', 5,  'Zephyr Laptop',    65999.00, 'A');
INSERT INTO products VALUES (204, 'KT-3001', 6,  'Chef Knife Set',    2499.99, 'A');
INSERT INTO products VALUES (205, 'KT-3002', 6,  'Steel Kettle',      1299.00, 'A');
INSERT INTO products VALUES (206, 'PC-4001', 8,  'Clear Phone Case',   499.00, 'D');
INSERT INTO products VALUES (207, 'RF-9001', 10, 'Refurb Tablet',     9999.00, 'A');

INSERT INTO customers VALUES (301, 'Kavya Traders', 'G',  500000);
INSERT INTO customers VALUES (302, 'Mohan Stores',  'S',  200000);
INSERT INTO customers VALUES (303, 'Lata Retail',   NULL, 50000);
INSERT INTO customers VALUES (304, 'Ravi Mart',     'B',  25000);

INSERT INTO orders VALUES (5001, 301, DATE '2026-10-01', 'SHIPPED',   'BLR', 'DIWALI10');
INSERT INTO orders VALUES (5002, 301, DATE '2026-10-05', 'NEW',       'BLR', NULL);
INSERT INTO orders VALUES (5003, 302, DATE '2026-10-07', 'NEW',       'DEL', NULL);    -- '' in the Oracle seed
INSERT INTO orders VALUES (5004, 303, DATE '2026-10-09', NULL,        'DEL', NULL);
INSERT INTO orders VALUES (5005, 304, DATE '2026-10-11', 'CANCELLED', 'DEL', NULL);

INSERT INTO order_lines VALUES (5001, 1, 201, 1, 24999.00, 10);
INSERT INTO order_lines VALUES (5001, 2, 206, 2,   499.00, NULL);
INSERT INTO order_lines VALUES (5002, 1, 203, 1, 65999.00, NULL);
INSERT INTO order_lines VALUES (5002, 2, 204, 3,  2499.99, 5);
INSERT INTO order_lines VALUES (5003, 1, 202, 2, 18999.50, NULL);
INSERT INTO order_lines VALUES (5003, 2, 205, 1,  1299.00, 0);
INSERT INTO order_lines VALUES (5004, 1, 205, 3,  1299.00, 12.5);
INSERT INTO order_lines VALUES (5005, 1, 207, 1,  9999.00, NULL);

INSERT INTO inventory VALUES ('BLR', 201, 10, 5, DATE '2026-09-30');
INSERT INTO inventory VALUES ('BLR', 203,  2, 1, DATE '2026-09-30');
INSERT INTO inventory VALUES ('BLR', 204,  5, 2, DATE '2026-09-30');
INSERT INTO inventory VALUES ('BLR', 206,  3, 0, DATE '2026-09-30');
INSERT INTO inventory VALUES ('DEL', 202,  1, 2, DATE '2026-09-30');
INSERT INTO inventory VALUES ('DEL', 205, 20, 5, DATE '2026-09-30');
INSERT INTO inventory VALUES ('DEL', 207,  1, 0, DATE '2026-09-30');

INSERT INTO inventory_counts VALUES ('BLR', 201, 8, DATE '2026-10-15');
INSERT INTO inventory_counts VALUES ('BLR', 206, 0, DATE '2026-10-15');
INSERT INTO inventory_counts VALUES ('BLR', 205, 6, DATE '2026-10-15');
INSERT INTO inventory_counts VALUES ('BLR', 202, 0, DATE '2026-10-15');
INSERT INTO inventory_counts VALUES ('DEL', 202, 5, DATE '2026-10-16');

INSERT INTO stock_movements VALUES (900000, 'BLR', 201, -1, 'RESERVE', 5001, DATE '2026-10-01');
INSERT INTO stock_movements VALUES (899999, 'BLR', 206, -2, 'RESERVE', 5001, DATE '2026-10-01');
