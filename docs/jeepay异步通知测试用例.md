# jeepay 异步通知测试用例（补充）

> 依据源码：`PayMchNotifyService`（组装通知）、`PayOrderMchNotifyMQReceiver`（发送/重试）、`t_mch_notify_record`（通知记录）。
> 关键机制：HTTP POST，超时 20s；商户响应体等于 `success`（忽略大小写）才算成功；失败按 30/60/90/120/150 秒延迟重试，最多 6 次；记录表 `t_mch_notify_record` 对 (order_id, order_type) 唯一。

## 异步通知（商户回调）

### 一、前置条件与测试方法

- 测试环境准备
  - 在商户应用配置中把 `notifyUrl` 指到可控的本地接收服务（如 `http://127.0.0.1:9999/notify`），不要依赖外网
  - 起一个 Python 接收器，能按需返回 `success` / 其他内容 / HTTP 500 / 延迟 20s 以上，并打印收到的参数
  - 数据观察点：`t_mch_notify_record`（notify_count、notify_count_limit、state、last_notify_time、res_result）、`t_pay_order.notify_state`
  - 日志观察点：payment 服务日志中的「接收商户通知MQ」「已达到最大发送次数」
- 触发方式
  - 正常链路：沙箱真实支付成功 → 补单/回调置 state=2 → 触发通知
  - 快速构造：手工把订单置为成功（造数 SQL）后调用补单/通知入口，或直接构造通知记录观察重试

### 二、支付成功通知

- 触发条件
  - NT-P-01 支付成功触发通知（P0）
    - 前置：订单支付成功，state=2，notifyUrl 可访问且返回 success
    - 步骤：完成支付，等待通知发出
    - 预期：收到 POST 通知；`t_mch_notify_record` 新增 1 条记录，order_type=1、state=2、notify_count=1、res_result=SUCCESS
  - NT-P-02 非成功状态不触发（P0）
    - 前置：订单为 state=0/1/3/6
    - 预期：不产生通知记录，商户收不到通知
  - NT-P-03 首次通知更新已通知标记（P1）
    - 预期：首次通知（notify_count 由 0→1）后 `t_pay_order.notify_state=1`
- 通知报文
  - NT-P-04 报文字段完整性（P0）
    - 预期：包含 payOrderId、mchOrderNo、mchNo、appId、amount、currency、wayCode、ifCode、state、subject、body、channelOrderNo、clientIp、createdAt、successTime、reqTime、sign
  - NT-P-05 报文取值正确性（P0）
    - 预期：payOrderId/mchOrderNo/amount(分)/state 与库中订单一致；state=2；successTime 为支付成功时间
  - NT-P-06 签名可校验（P0）
    - 步骤：剔除 sign 与空值，按 key 字典序拼接 `&key=appSecret` 做 MD5 后大写
    - 预期：与报文 sign 一致；篡改任一字段后验签失败
  - NT-P-07 通知地址带原有 query 参数（P1）
    - 前置：notifyUrl 本身含 `?a=1`
    - 预期：业务参数正确追加，商户能解析到全部参数

### 三、商户响应处理

- NT-P-08 返回 success 判定成功（P0）
  - 步骤：商户返回 `success`
  - 预期：记录 state=2，res_result=SUCCESS，不再重试
- NT-P-09 大小写不敏感（P1）
  - 步骤：商户返回 `SUCCESS` / `Success`
  - 预期：同样判定成功（源码为 equalsIgnoreCase）
- NT-P-10 返回非 success 判定失败并重试（P0）
  - 步骤：商户返回 `ok` / 空字符串 / HTML 页面
  - 预期：记录仍为 state=1，notify_count+1，last_notify_time 更新，按 30s 后重试
- NT-P-11 HTTP 5xx / 404（P1）
  - 预期：视为失败，进入重试，res_result 记录响应内容
- NT-P-12 响应超时 20s（P1）
  - 步骤：接收端 sleep 25s 再返回
  - 预期：本次判定失败，res_result 记录超时/异常信息，进入重试
- NT-P-13 连接不可达（P1）
  - 前置：notifyUrl 指向未监听端口
  - 预期：res_result 记录「连接异常」，进入重试

### 四、重试机制

- NT-R-01 重试间隔与次数（P0）
  - 预期：第 1 次立即；后续分别在 +30s、+60s、+90s、+120s、+150s 重试，累计 6 次
  - 校验：每次 notify_count 递增，last_notify_time 与间隔吻合
- NT-R-02 达到上限置失败（P0）
  - 预期：第 6 次仍非 success，记录 state=3，不再发送
- NT-R-03 重试中途恢复（P1）
  - 步骤：前 2 次失败，第 3 次起接收端改为返回 success
  - 预期：第 3 次后 state=2，重试停止
- NT-R-04 通知次数上限可配置（P2）
  - 步骤：把 notify_count_limit 改为 2
  - 预期：第 2 次失败后即置 state=3

### 五、幂等与并发

- NT-I-01 同一订单只建一条通知记录（P0）
  - 步骤：对已生成通知记录的订单重复触发通知
  - 预期：不新增记录、不重复发送（唯一键 order_id+order_type，且存在即返回）
- NT-I-02 已成功不再发送（P1）
  - 预期：state=2 的记录不会被再次消费处理
- NT-I-03 MQ 重复消费（P1）
  - 步骤：重复投递同一 notifyId 消息
  - 预期：状态非「通知中」时直接跳过，不重复请求商户
- NT-I-04 商户侧重复通知幂等（P1）
  - 步骤：手工把记录改回 state=1 再触发
  - 预期：商户按 payOrderId 幂等处理，订单只入账一次

### 六、退款通知

- NT-F-01 退款成功触发退款通知（P0）
  - 前置：退款单 state=2，退款请求传了 notifyUrl
  - 预期：新增通知记录 order_type=2，报文字段含 refundOrderId、payOrderId、mchRefundNo、refundAmount、payAmount、state、successTime、reqTime、sign
- NT-F-02 退款失败/关闭不通知（P0）
  - 前置：退款单 state=3/4
  - 预期：不产生退款通知
- NT-F-03 退款 notifyUrl 为空不通知（P0）
  - 前置：退款请求未传 notifyUrl（库中 t_refund_order.notify_url 为 NULL）
  - 预期：代码直接返回，不建通知记录、不发送
- NT-F-04 支付/退款通知互不覆盖（P1）
  - 预期：同一笔订单的支付通知与退款通知是两条独立记录，互不影响

### 七、异常与边界

- NT-E-01 通知报文被篡改（P1）
  - 预期：商户验签失败，拒绝处理；Jeepay 侧不感知（仍按商户响应判定）
- NT-E-02 notifyUrl 为 http 非 https（P2）
  - 预期：正常发送（本地联调可接受），生产需评估安全
- NT-E-03 通知延迟到达（P1）
  - 步骤：接收端延迟消费，商户侧按 mchOrderNo+state 幂等处理
  - 预期：不重复入账，账务一致
- NT-E-04 后台可查通知记录（P2）
  - 步骤：运营后台订单详情查看商户通知记录
  - 预期：能看到通知次数、状态、最后通知时间、响应结果

## 附：本地通知接收器（可选）
```python
# 保存为 scripts\notify_server.py，python scripts\notify_server.py 启动，监听 9999
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse, parse_qs
import sys

MODE = sys.argv[1] if len(sys.argv) > 1 else 'success'  # success / fail / 500 / slow

class H(BaseHTTPRequestHandler):
    def do_POST(self):
        q = parse_qs(urlparse(self.path).query)
        print('收到通知:', {k: v[0] for k, v in q.items()}, flush=True)
        if MODE == 'slow':
            import time; time.sleep(25)
        code = 500 if MODE == '500' else 200
        body = b'success' if MODE == 'success' else b'fail'
        self.send_response(code)
        self.send_header('Content-Type', 'text/plain')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

HTTPServer(('127.0.0.1', 9999), H).serve_forever()
```

## 附：观察 SQL
```sql
-- 通知记录总览
SELECT notify_id, order_id, order_type, notify_count, notify_count_limit,
       state, last_notify_time, LEFT(res_result, 60) AS res_result
FROM t_mch_notify_record ORDER BY notify_id DESC;

-- 某订单通知详情
SELECT * FROM t_mch_notify_record WHERE order_id = 'P...';

-- 支付单是否已通知
SELECT pay_order_id, state, notify_state FROM t_pay_order WHERE pay_order_id = 'P...';
```
