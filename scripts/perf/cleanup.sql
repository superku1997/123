-- 清理压测数据
USE jeepay;
DELETE FROM t_pay_order WHERE pay_order_id LIKE 'PFT%';
SELECT COUNT(*) AS 剩余压测订单 FROM t_pay_order WHERE pay_order_id LIKE 'PFT%';
