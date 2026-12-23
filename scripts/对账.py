#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Jeepay 本地对账脚本（支付宝沙箱）

功能：
  1. 从 Jeepay 数据库导出指定日期的平台成功订单（t_pay_order）
  2. 自动调用支付宝「对账单下载」接口，下载当日交易账单并解压
  3. 以「支付订单号 == 支付宝商户订单号(out_trade_no)」进行逐笔对账
  4. 输出差异明细 CSV，并打印汇总

用法：
  python 对账.py                          # 对账昨天
  python 对账.py --date 2026-12-10        # 对账指定日期
  python 对账.py --skip-alipay            # 只导出平台流水，不下载支付宝账单
  python 对账.py --out D:\\对账数据        # 指定输出目录

依赖：
  pip install requests cryptography
  本机需可执行 mysql.exe（默认使用 MySQL 8.0 安装路径，可用 --mysql 指定）
"""

import argparse
import base64
import csv
import datetime
import io
import json
import os
import subprocess
import sys
import time
import zipfile
from decimal import Decimal

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

DEFAULT_MYSQL = r"C:\Program Files\MySQL\MySQL Server 8.0\bin\mysql.exe"

STATE_NAME = {0: "生成", 1: "待支付", 2: "支付成功", 3: "支付失败", 4: "已撤销", 5: "已退款", 6: "已关闭"}


# ----------------------------- 数据库 -----------------------------
def run_sql(args, sql):
    cmd = [
        args.mysql, "-h", args.db_host, "-P", str(args.db_port),
        "-u", args.db_user, ("-p" + args.db_password),
        "--default-character-set=utf8mb4", "-B", "-N", args.db_name,
        "-e", sql,
    ]
    p = subprocess.run(cmd, capture_output=True)
    if p.returncode != 0:
        raise RuntimeError("MySQL 查询失败: " + p.stderr.decode("utf-8", "ignore"))
    return p.stdout.decode("utf-8", "ignore")


def load_platform_orders(args, bill_date):
    sql = (
        "SELECT pay_order_id, mch_order_no, IFNULL(channel_order_no,''), amount, state, "
        "IFNULL(DATE_FORMAT(success_time,'%%Y-%%m-%%d %%H:%%i:%%s'),'') "
        "FROM t_pay_order WHERE mch_no='%s' AND state IN (2,5) "
        "AND DATE(success_time)='%s' ORDER BY success_time"
    ) % (args.mch_no, bill_date)
    rows = []
    for line in run_sql(args, sql).splitlines():
        cols = line.split("\t")
        if len(cols) < 6:
            continue
        rows.append({
            "pay_order_id": cols[0],
            "mch_order_no": cols[1],
            "channel_order_no": cols[2],
            "amount": Decimal(cols[3]) / Decimal(100),
            "state": int(cols[4]),
            "success_time": cols[5],
        })
    return rows


def load_alipay_params(args):
    sql = (
        "SELECT if_params FROM t_pay_interface_config "
        "WHERE info_id='%s' AND if_code='alipay' LIMIT 1"
    ) % args.app_id
    out = run_sql(args, sql).strip()
    if not out:
        raise RuntimeError("未在 t_pay_interface_config 找到 appId=%s 的支付宝参数，请先在运营平台配置" % args.app_id)
    return json.loads(out)


# ----------------------------- 支付宝 -----------------------------
def rsa2_sign(private_key_b64, content):
    key = serialization.load_der_private_key(base64.b64decode(private_key_b64), password=None)
    sig = key.sign(content.encode("utf-8"), padding.PKCS1v15(), hashes.SHA256())
    return base64.b64encode(sig).decode()


def alipay_query_bill_url(params, bill_date, timeout=20):
    sandbox = str(params.get("sandbox", "0")) in ("1", "True", "true")
    gateway = ("https://openapi-sandbox.dl.alipaydev.com/gateway.do" if sandbox
               else "https://openapi.alipay.com/gateway.do")

    req = {
        "app_id": params["appId"],
        "method": "alipay.data.dataservice.bill.downloadurl.query",
        "format": "JSON",
        "charset": "utf-8",
        "sign_type": "RSA2",
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "version": "1.0",
        "biz_content": json.dumps({"bill_type": "trade", "bill_date": bill_date},
                                  separators=(",", ":")),
    }
    content = "&".join("%s=%s" % (k, req[k]) for k in sorted(req) if req[k] != "")
    req["sign"] = rsa2_sign(params["privateKey"], content)

    resp = requests.post(gateway, data=req, timeout=timeout)
    body = resp.json()
    node = body.get("alipay_data_dataservice_bill_downloadurl_query_response", {})
    if node.get("code") != "10000":
        raise RuntimeError("支付宝账单接口返回失败: %s %s" % (node.get("code"), node.get("sub_msg") or node.get("msg")))
    return node["bill_download_url"], sandbox


def download_bill(url, out_dir, bill_date):
    os.makedirs(out_dir, exist_ok=True)
    zip_path = os.path.join(out_dir, "支付宝账单_%s.csv.zip" % bill_date)
    r = requests.get(url, timeout=60)
    r.raise_for_status()
    with open(zip_path, "wb") as f:
        f.write(r.content)

    csv_path = None
    try:
        with zipfile.ZipFile(zip_path) as z:
            for name in z.namelist():
                if name.lower().endswith(".csv"):
                    target = os.path.join(out_dir, os.path.basename(name))
                    with open(target, "wb") as f:
                        f.write(z.read(name))
                    csv_path = target
                    break
    except zipfile.BadZipFile:
        # 直接就是 csv
        csv_path = zip_path.replace(".zip", "")
        os.rename(zip_path, csv_path)
    if not csv_path:
        raise RuntimeError("账单压缩包中未找到 CSV 文件")
    return csv_path


def parse_bill(csv_path):
    raw = open(csv_path, "rb").read()
    text = None
    for enc in ("utf-8-sig", "gb18030"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise RuntimeError("无法识别账单文件编码")

    lines = text.splitlines()
    header_idx = -1
    for i, line in enumerate(lines):
        if "支付宝交易号" in line and "商户订单号" in line:
            header_idx = i
            break
    if header_idx < 0:
        return []

    reader = csv.reader(io.StringIO("\n".join(lines[header_idx:])))
    header = [h.strip().strip('"') for h in next(reader)]

    def col(*names):
        for n in names:
            for i, h in enumerate(header):
                if n in h:
                    return i
        return -1

    i_trade = col("支付宝交易号")
    i_out = col("商户订单号")
    i_amt = col("订单金额")
    i_time = col("完成时间")
    i_type = col("业务类型")
    if min(i_trade, i_out, i_amt) < 0:
        return []

    rows = []
    for r in reader:
        if len(r) <= max(i_trade, i_out, i_amt):
            continue
        business = (r[i_type].strip() if i_type >= 0 else "")
        if business and "退款" in business:
            continue  # 退款流水不参与正向交易对账
        out_trade_no = r[i_out].strip()
        if not out_trade_no:
            continue
        try:
            amount = Decimal(r[i_amt].strip().replace(",", "") or "0")
        except Exception:
            continue
        rows.append({
            "trade_no": r[i_trade].strip(),
            "out_trade_no": out_trade_no,
            "amount": amount,
            "time": r[i_time].strip() if i_time >= 0 else "",
            "business": business,
        })
    return rows


# ----------------------------- 对账 -----------------------------
def reconcile(platform, bill):
    p_map = {o["pay_order_id"]: o for o in platform}
    b_map = {b["out_trade_no"]: b for b in bill}

    matched, platform_only, bill_only, amount_diff = [], [], [], []
    for key, order in p_map.items():
        b = b_map.get(key)
        if b is None:
            platform_only.append(order)
        elif b["amount"] != order["amount"]:
            amount_diff.append((order, b))
        else:
            matched.append((order, b))
    for key, b in b_map.items():
        if key not in p_map:
            bill_only.append(b)
    return matched, platform_only, bill_only, amount_diff


def write_csv(path, header, rows):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description="Jeepay 本地对账（支付宝沙箱）")
    yesterday = (datetime.date.today() - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
    parser.add_argument("--date", default=yesterday, help="账单日期 YYYY-MM-DD，默认昨天")
    parser.add_argument("--mch-no", default="M1796954881")
    parser.add_argument("--app-id", default="6b1b5b02bd89f79beb013fa3")
    parser.add_argument("--out", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "对账单"))
    parser.add_argument("--skip-alipay", action="store_true", help="只导出平台流水，不下载支付宝账单")
    parser.add_argument("--mysql", default=DEFAULT_MYSQL)
    parser.add_argument("--db-host", default="127.0.0.1")
    parser.add_argument("--db-port", type=int, default=3306)
    parser.add_argument("--db-user", default="root")
    parser.add_argument("--db-password", default="970302")
    parser.add_argument("--db-name", default="jeepay")
    args = parser.parse_args()

    bill_date = args.date
    os.makedirs(args.out, exist_ok=True)

    print("=" * 64)
    print("Jeepay 对账  |  商户: %s  日期: %s" % (args.mch_no, bill_date))
    print("=" * 64)

    platform = load_platform_orders(args, bill_date)
    platform_total = sum((o["amount"] for o in platform), Decimal("0"))
    print("[平台] 成功/已退款订单 %d 笔，金额合计 %.2f 元" % (len(platform), platform_total))

    platform_csv = os.path.join(args.out, "平台流水_%s.csv" % bill_date)
    write_csv(
        platform_csv,
        ["支付订单号", "商户订单号", "支付宝交易号", "金额(元)", "状态", "成功时间"],
        [[o["pay_order_id"], o["mch_order_no"], o["channel_order_no"],
          "%.2f" % o["amount"], STATE_NAME.get(o["state"], o["state"]), o["success_time"]]
         for o in platform],
    )
    print("[输出] 平台流水: %s" % platform_csv)

    if args.skip_alipay:
        print("[跳过] 未下载支付宝账单（--skip-alipay）")
        return 0

    try:
        params = load_alipay_params(args)
        bill_url, sandbox = alipay_query_bill_url(params, bill_date)
        print("[支付宝] %s环境，账单下载地址已获取" % ("沙箱" if sandbox else "生产"))
        csv_path = download_bill(bill_url, args.out, bill_date)
        bill = parse_bill(csv_path)
    except Exception as e:
        msg = str(e)
        if "40004" in msg or "账单不存在" in msg:
            print("[提示] 支付宝当日账单尚未生成（对账单为 T+1，次日出账），本次已导出平台流水。")
            print("       如需对账，请把日期改为昨天或更早。")
            return 0
        print("[错误] 支付宝账单获取/解析失败: %s" % msg)
        print("       可先用 --skip-alipay 导出平台流水，或到支付宝开放平台手动下载账单")
        return 2

    bill_total = sum((b["amount"] for b in bill), Decimal("0"))
    print("[支付宝] 账单交易 %d 笔，金额合计 %.2f 元" % (len(bill), bill_total))

    matched, platform_only, bill_only, amount_diff = reconcile(platform, bill)
    print("")
    print("对账结果：")
    print("  一致          : %d 笔" % len(matched))
    print("  平台有/账单无 : %d 笔" % len(platform_only))
    print("  账单有/平台无 : %d 笔" % len(bill_only))
    print("  金额不一致    : %d 笔" % len(amount_diff))

    diff_rows = []
    for o in platform_only:
        diff_rows.append(["平台有/账单无", o["pay_order_id"], o["channel_order_no"],
                          "%.2f" % o["amount"], "", "平台显示成功，支付宝账单无此交易"])
    for b in bill_only:
        diff_rows.append(["账单有/平台无", b["out_trade_no"], b["trade_no"],
                          "", "%.2f" % b["amount"], "支付宝有交易，平台未记录"])
    for o, b in amount_diff:
        diff_rows.append(["金额不一致", o["pay_order_id"], b["trade_no"],
                          "%.2f" % o["amount"], "%.2f" % b["amount"], "金额存在差异"])

    diff_csv = os.path.join(args.out, "对账差异_%s.csv" % bill_date)
    write_csv(diff_csv, ["差异类型", "支付订单号", "支付宝交易号", "平台金额(元)", "账单金额(元)", "说明"], diff_rows)
    print("[输出] 差异明细: %s" % diff_csv)

    if not diff_rows:
        print("")
        print("结论：账平 ✓")
        return 0
    print("")
    print("结论：存在 %d 笔差异，请核对上方 CSV" % len(diff_rows))
    return 1


if __name__ == "__main__":
    sys.exit(main())
