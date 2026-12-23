-- Jeepay 轻量压测：造 10 万条已支付订单
-- 特征：pay_order_id 以 PFT 开头，mch_order_no 以 PERF_ 开头，state=2
-- 用途：让查询接口有足够数据量，压测结果才有意义
-- 清理：执行 cleanup.sql

USE jeepay;
SET SESSION cte_max_recursion_depth = 20001;

INSERT INTO t_pay_order
  (pay_order_id, mch_no, app_id, mch_name, mch_type, mch_order_no,
   way_code, amount, mch_fee_rate, mch_fee_amount, subject, body, state)
WITH RECURSIVE seq(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM seq WHERE n < 20000)
SELECT CONCAT('PFT', LPAD(n, 15, '0')), 'M1796954881', '6b1b5b02bd89f79beb013fa3', '压测商户', 1,
       CONCAT('PERF_', n), 'ALI_PC', 100, 0.006000, 1, '压测订单', '压测订单', 2
FROM seq;

INSERT INTO t_pay_order
  (pay_order_id, mch_no, app_id, mch_name, mch_type, mch_order_no,
   way_code, amount, mch_fee_rate, mch_fee_amount, subject, body, state)
WITH RECURSIVE seq(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM seq WHERE n < 20000)
SELECT CONCAT('PFT', LPAD(n + 20000, 15, '0')), 'M1796954881', '6b1b5b02bd89f79beb013fa3', '压测商户', 1,
       CONCAT('PERF_', n + 20000), 'ALI_PC', 100, 0.006000, 1, '压测订单', '压测订单', 2
FROM seq;

INSERT INTO t_pay_order
  (pay_order_id, mch_no, app_id, mch_name, mch_type, mch_order_no,
   way_code, amount, mch_fee_rate, mch_fee_amount, subject, body, state)
WITH RECURSIVE seq(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM seq WHERE n < 20000)
SELECT CONCAT('PFT', LPAD(n + 40000, 15, '0')), 'M1796954881', '6b1b5b02bd89f79beb013fa3', '压测商户', 1,
       CONCAT('PERF_', n + 40000), 'ALI_PC', 100, 0.006000, 1, '压测订单', '压测订单', 2
FROM seq;

INSERT INTO t_pay_order
  (pay_order_id, mch_no, app_id, mch_name, mch_type, mch_order_no,
   way_code, amount, mch_fee_rate, mch_fee_amount, subject, body, state)
WITH RECURSIVE seq(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM seq WHERE n < 20000)
SELECT CONCAT('PFT', LPAD(n + 60000, 15, '0')), 'M1796954881', '6b1b5b02bd89f79beb013fa3', '压测商户', 1,
       CONCAT('PERF_', n + 60000), 'ALI_PC', 100, 0.006000, 1, '压测订单', '压测订单', 2
FROM seq;

INSERT INTO t_pay_order
  (pay_order_id, mch_no, app_id, mch_name, mch_type, mch_order_no,
   way_code, amount, mch_fee_rate, mch_fee_amount, subject, body, state)
WITH RECURSIVE seq(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM seq WHERE n < 20000)
SELECT CONCAT('PFT', LPAD(n + 80000, 15, '0')), 'M1796954881', '6b1b5b02bd89f79beb013fa3', '压测商户', 1,
       CONCAT('PERF_', n + 80000), 'ALI_PC', 100, 0.006000, 1, '压测订单', '压测订单', 2
FROM seq;

SELECT COUNT(*) AS 压测订单数 FROM t_pay_order WHERE pay_order_id LIKE 'PFT%';
