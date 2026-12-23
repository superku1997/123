"""
Jeepay 轻量压测脚本（零依赖，只用标准库）

只压查询接口 /api/pay/query：纯本地查库，不触碰支付宝，可安全反复跑。

用法：
  python scripts/perf/bench.py                     # 默认 20 并发 30 秒
  python scripts/perf/bench.py -c 50 -d 60         # 50 并发 60 秒
  python scripts/perf/bench.py -c 5 -d 5           # 冒烟：先小规模验证

前置：先执行 seed.sql 造 10 万条 PFT 开头的订单。
"""
import argparse
import hashlib
import http.client
import random
import threading
import time

MCH_NO = "M1796954881"
APP_ID = "6b1b5b02bd89f79beb013fa3"
APP_SECRET = (
    "YP2D5XiNi7stFdluzKITgcwOrDB1QvSZJ8xKMoMfOA0aF0BqAUVQbfWmY0RZIEw4Xh0"
    "vmrtsdWTzKHtz4HEDfatOt9a12UZMlKWWb9S78yoa0t3uJGDZGW04VVNwXbeI"
)
TOTAL_ORDERS = 100000


def build_sign(params: dict) -> str:
    items = sorted(
        (k, v) for k, v in params.items() if v not in (None, "") and k != "sign"
    )
    raw = "&".join(f"{k}={v}" for k, v in items) + f"&key={APP_SECRET}"
    return hashlib.md5(raw.encode("utf-8")).hexdigest().upper()


def worker(host, port, stop_at, latencies, errors, lock):
    conn = http.client.HTTPConnection(host, port, timeout=10)
    while time.time() < stop_at:
        n = random.randint(1, TOTAL_ORDERS)
        params = {
            "mchNo": MCH_NO,
            "appId": APP_ID,
            "payOrderId": "PFT" + str(n).zfill(15),
            "signType": "MD5",
            "version": "1.0",
            "reqTime": str(int(time.time() * 1000)),
        }
        params["sign"] = build_sign(params)
        body = "&".join(f"{k}={v}" for k, v in params.items())

        t0 = time.perf_counter()
        try:
            conn.request(
                "POST",
                "/api/pay/query",
                body,
                {"Content-Type": "application/x-www-form-urlencoded"},
            )
            resp = conn.getresponse()
            data = resp.read()
            cost = time.perf_counter() - t0
            if resp.status != 200 or b'"code":0' not in data.replace(b" ", b""):
                with lock:
                    errors.append(f"HTTP {resp.status} {data[:80]!r}")
            else:
                with lock:
                    latencies.append(cost)
        except Exception as exc:  # 连接异常后重建连接
            with lock:
                errors.append(f"{type(exc).__name__}: {exc}")
            try:
                conn.close()
            except Exception:
                pass
            conn = http.client.HTTPConnection(host, port, timeout=10)


def pct(values, p):
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(int(len(ordered) * p / 100), len(ordered) - 1)
    return ordered[idx] * 1000  # 转毫秒


def main():
    ap = argparse.ArgumentParser(description="Jeepay 查询接口轻量压测")
    ap.add_argument("-c", "--concurrency", type=int, default=20)
    ap.add_argument("-d", "--duration", type=int, default=30)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9217)
    args = ap.parse_args()

    latencies, errors = [], []
    lock = threading.Lock()
    stop_at = time.time() + args.duration

    print(
        f"开始压测 /api/pay/query  并发={args.concurrency}  时长={args.duration}s  "
        f"目标={args.host}:{args.port}"
    )
    threads = [
        threading.Thread(
            target=worker,
            args=(args.host, args.port, stop_at, latencies, errors, lock),
            daemon=True,
        )
        for _ in range(args.concurrency)
    ]
    started = time.time()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    elapsed = time.time() - started

    total = len(latencies) + len(errors)
    print("\n========== 压测结果 ==========")
    print(f"总请求     : {total}")
    print(f"成功 / 失败: {len(latencies)} / {len(errors)}")
    print(f"实际耗时   : {elapsed:.1f}s")
    print(f"吞吐 TPS   : {total / elapsed:.1f}")
    if latencies:
        print(f"平均延迟   : {pct(latencies, 50):.1f} ms (P50)")
        print(f"P95 / P99  : {pct(latencies, 95):.1f} / {pct(latencies, 99):.1f} ms")
        print(f"最大延迟   : {max(latencies) * 1000:.1f} ms")
    if errors:
        print(f"错误率     : {len(errors) / total * 100:.2f}%")
        print("错误样例   :")
        for e in errors[:5]:
            print(f"  - {e}")
    print("==============================")


if __name__ == "__main__":
    main()
