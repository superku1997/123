#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Jeepay 本地测试平台（零第三方依赖，只用 Python 标准库）

功能：
  1. 上传 CSV 测试用例
  2. 按用例逐条调用 Jeepay 支付网关，自动 MD5 签名
  3. 校验响应 code / 字段，汇总成功、失败、跳过与通过率
  4. 报告落 SQLite，可随时回看历史报告

启动：  python app.py        然后浏览器打开  http://127.0.0.1:9300
"""

import base64
import csv
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
DATA_DIR = os.path.join(BASE_DIR, "data")
SAMPLE_FILE = os.path.join(BASE_DIR, "samples", "cases.csv")
DB_PATH = os.path.join(DATA_DIR, "platform.db")

HOST = "127.0.0.1"
PORT = 9300

# ---------------- 本地测试商户配置（统一取仓库根目录的 jeepay_sign.py） ----------------
sys.path.insert(0, os.path.dirname(BASE_DIR))
from jeepay_sign import APP_ID, GATEWAY, MCH_NO  # noqa: E402

DEFAULT_GATEWAY = GATEWAY

# 接口类型 -> 网关路径
API_PATHS = {
    "query": "/api/pay/query",
    "unifiedOrder": "/api/pay/unifiedOrder",
    "refund": "/api/refund/refundOrder",
    "refundQuery": "/api/refund/query",
    "notify": "/api/pay/notify/alipay",
    "refundNotify": "/api/refund/notify/alipay",
}
# 回调是「渠道 -> 平台」，报文签名由渠道 RSA 完成，平台不代签，请求参数原样发送
CALLBACK_APIS = {"notify", "refundNotify"}
API_ALIAS = {
    "查询": "query", "查单": "query", "query": "query",
    "下单": "unifiedOrder", "统一下单": "unifiedOrder", "unifiedorder": "unifiedOrder",
    "退款": "refund", "refund": "refund",
    "退款查询": "refundQuery", "查退款": "refundQuery", "refundquery": "refundQuery",
    "页面": "page", "页面校验": "page", "page": "page",
    "回调": "notify", "支付回调": "notify", "异步回调": "notify", "notify": "notify",
    "退款回调": "refundNotify", "refundnotify": "refundNotify", "refund_notify": "refundNotify",
}

# 本地 MySQL（仅用于「自动取一条真实订单号」这个可选功能）
MYSQL_EXE_CANDIDATES = [
    r"C:\Program Files\MySQL\MySQL Server 8.0\bin\mysql.exe",
    r"C:\Program Files\MySQL\MySQL Server 5.7\bin\mysql.exe",
    "mysql.exe",
]
MYSQL_USER, MYSQL_PASSWORD, MYSQL_HOST, MYSQL_PORT, MYSQL_DB = (
    "root", "970302", "127.0.0.1", "3306", "jeepay",
)

STATE = {"running": False, "done": 0, "total": 0, "message": ""}
STATE_LOCK = threading.Lock()


# ============================ 数据库 ============================
SCHEMA = """
CREATE TABLE IF NOT EXISTS case_set (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    filename    TEXT,
    created_at  TEXT,
    total       INTEGER,
    enabled     INTEGER,
    cases_json  TEXT,
    is_active   INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS report (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT,
    gateway     TEXT,
    filename    TEXT,
    total       INTEGER,
    passed      INTEGER,
    failed      INTEGER,
    skipped     INTEGER,
    pass_rate   REAL,
    duration_ms INTEGER,
    started_at  TEXT
);
CREATE TABLE IF NOT EXISTS report_item (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id     INTEGER,
    seq           INTEGER,
    case_id       TEXT,
    case_name     TEXT,
    api           TEXT,
    status        TEXT,
    expected      TEXT,
    actual_code   TEXT,
    actual_msg    TEXT,
    http_status   INTEGER,
    cost_ms       INTEGER,
    detail        TEXT,
    request_body  TEXT,
    response_body TEXT,
    url           TEXT
);
CREATE INDEX IF NOT EXISTS idx_item_report ON report_item(report_id);
"""


def db():
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = db()
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


# ============================ 签名 / 请求 ============================
from jeepay_sign import build_sign  # noqa: E402


def http_post(url, form, timeout=30):
    body = urllib.parse.urlencode(form, encoding="utf-8").encode("utf-8")
    req = urllib.request.Request(
        url, data=body, method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            text = resp.read().decode("utf-8", "replace")
            cost = int((time.perf_counter() - started) * 1000)
            return resp.status, text, cost, None
    except urllib.error.HTTPError as exc:
        text = exc.read().decode("utf-8", "replace")
        cost = int((time.perf_counter() - started) * 1000)
        return exc.code, text, cost, None
    except Exception as exc:  # 连接被拒 / 超时
        cost = int((time.perf_counter() - started) * 1000)
        return None, "", cost, "%s: %s" % (type(exc).__name__, exc)


# 每条用例单独取一次时间戳：${reqTime} 既当公共参数 reqTime，也常被用来拼 mchOrderNo，
# 一轮里只取一次会导致后面几条撞「商户订单已存在」。
REQ_TIME_LOCK = threading.Lock()
REQ_TIME_LAST = [0]


def next_req_time():
    with REQ_TIME_LOCK:
        value = int(time.time() * 1000)
        if value <= REQ_TIME_LAST[0]:
            value = REQ_TIME_LAST[0] + 1
        REQ_TIME_LAST[0] = value
        return value


# ============================ 用例解析 ============================
HEADER_ALIASES = {
    "用例id": "case_id", "用例编号": "case_id", "id": "case_id", "case_id": "case_id",
    "用例名称": "name", "名称": "name", "name": "name",
    "接口": "api", "接口类型": "api", "api": "api",
    "请求参数": "params", "参数": "params", "params": "params",
    "期望code": "expect_code", "期望响应码": "expect_code", "expect_code": "expect_code",
    "期望字段": "expect_fields", "字段校验": "expect_fields", "expect_fields": "expect_fields",
    "签名": "sign_mode", "签名方式": "sign_mode", "sign_mode": "sign_mode",
    "启用": "enabled", "是否启用": "enabled", "enabled": "enabled",
    "备注": "remark", "remark": "remark",
}

YES_WORDS = {"是", "y", "yes", "true", "1", "启用", "开"}
REQUIRED_HEADERS = ["case_id", "name", "api", "params"]


def _norm_header(text):
    text = (text or "").replace("\ufeff", "").replace(" ", "").replace("\u3000", "")
    return HEADER_ALIASES.get(text.lower(), "")


def decode_bytes(raw):
    for enc in ("utf-8-sig", "utf-8", "gbk"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace"), "utf-8(有乱码)"


def _build_case(raw, ref, errors):
    """把一条原始字段校验成标准用例；有问题记进 errors 并返回 None。"""
    api_raw = (raw.get("api") or "").strip()
    api = API_ALIAS.get(api_raw.lower()) or API_ALIAS.get(api_raw)
    if not api:
        errors.append("%s：接口「%s」无法识别（可选 query/查单、unifiedOrder/下单、refund/退款、"
                      "refundQuery/退款查询、notify/回调、refundNotify/退款回调、page/页面）"
                      % (ref, api_raw))
        return None

    params_raw = (raw.get("params_raw") or "").strip()
    try:
        params = json.loads(params_raw)
        if not isinstance(params, dict):
            raise ValueError("必须是 JSON 对象")
    except Exception as exc:
        errors.append("%s：请求参数不是合法 JSON 对象（%s）" % (ref, exc))
        return None

    expect_fields = {}
    expect_fields_raw = (raw.get("expect_fields_raw") or "").strip()
    if expect_fields_raw:
        try:
            expect_fields = json.loads(expect_fields_raw)
            if not isinstance(expect_fields, dict):
                raise ValueError("必须是 JSON 对象")
        except Exception as exc:
            errors.append("%s：期望字段不是合法 JSON 对象（%s）" % (ref, exc))
            return None

    sign_mode = (raw.get("sign_mode") or "").strip() or "正确"
    if sign_mode not in ("正确", "错误", "缺失"):
        errors.append("%s：签名只能是 正确/错误/缺失，当前是「%s」" % (ref, sign_mode))
        return None

    enabled_word = ((raw.get("enabled") or "").strip() or "是").lower()
    return {
        "case_id": (raw.get("case_id") or "").strip() or raw["auto_id"],
        "name": (raw.get("name") or "").strip() or raw["auto_id"],
        "api": api,
        "params": params,
        "params_raw": params_raw,
        "expect_code": (raw.get("expect_code") or "").strip(),
        "expect_fields": expect_fields,
        "sign_mode": sign_mode,
        "enabled": enabled_word in YES_WORDS,
        "remark": (raw.get("remark") or "").strip(),
    }


def _raise_case_errors(cases, errors, empty_msg):
    if errors:
        more = "（共 %d 处错误）" % len(errors) if len(errors) > 8 else ""
        raise ValueError("；".join(errors[:8]) + more)
    if not cases:
        raise ValueError(empty_msg)


def parse_cases(text):
    """CSV 文本 -> 用例列表；有错直接抛 ValueError，不带病执行。"""
    reader = csv.reader(io.StringIO(text))
    try:
        header_row = next(reader)
    except StopIteration:
        raise ValueError("文件是空的")

    mapping = {}
    for idx, cell in enumerate(header_row):
        key = _norm_header(cell)
        if key and key not in mapping:
            mapping[key] = idx
    missing = [h for h in REQUIRED_HEADERS if h not in mapping]
    if missing:
        cn = {"case_id": "用例ID", "name": "用例名称", "api": "接口", "params": "请求参数"}
        raise ValueError("表头缺少列：" + "、".join(cn[m] for m in missing)
                         + "。请参照「下载样例」的表头。")

    cases, errors = [], []
    for line_no, row in enumerate(reader, start=2):
        if not any((c or "").strip() for c in row):
            continue

        def pick(key, default=""):
            idx = mapping.get(key)
            if idx is None or idx >= len(row):
                return default
            return (row[idx] or "").strip()

        raw = {
            "auto_id": "C%03d" % (len(cases) + 1),
            "case_id": pick("case_id"),
            "name": pick("name") or pick("case_id"),
            "api": pick("api"),
            "params_raw": pick("params"),
            "expect_code": pick("expect_code"),
            "expect_fields_raw": pick("expect_fields"),
            "sign_mode": pick("sign_mode"),
            "enabled": pick("enabled"),
            "remark": pick("remark"),
        }
        case = _build_case(raw, "第 %d 行" % line_no, errors)
        if case:
            cases.append(case)

    _raise_case_errors(cases, errors, "没有解析到任何用例")
    return cases


# ---------------------- XMind ----------------------
# .xmind 就是个 zip：XMind Zen / 2020+ 存 content.json，XMind 8 存 content.xml。
# 约定：某个节点下面挂了「接口」「请求参数」等字段子节点，这个节点就是一条用例，
#       否则它就只是个分组（模块），继续往下找用例。
def _local_name(tag):
    return tag.split("}", 1)[1] if "}" in tag else tag


def _xml_child(el, name):
    for child in el:
        if _local_name(child.tag) == name:
            return child
    return None


def _xmind_json_topic(topic):
    if isinstance(topic, list):
        topic = topic[0] if topic else {}
    title = (topic.get("title") or "").strip()
    kids = []
    children = topic.get("children") or {}
    if isinstance(children, dict):
        for group in children.values():
            for kid in group or []:
                kids.append(_xmind_json_topic(kid))
    return {"title": title, "children": kids}


def _xmind_xml_topic(el):
    title_el = _xml_child(el, "title")
    title = (title_el.text or "").strip() if title_el is not None else ""
    kids = []
    children = _xml_child(el, "children")
    if children is not None:
        for topics_el in children:
            if _local_name(topics_el.tag) != "topics":
                continue
            for topic_el in topics_el:
                if _local_name(topic_el.tag) == "topic":
                    kids.append(_xmind_xml_topic(topic_el))
    return {"title": title, "children": kids}


def _xmind_roots(raw):
    """返回每个画布的根节点。"""
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile:
        raise ValueError("这个文件不是有效的 .xmind（本质是 zip，当前无法打开）")

    with zf:
        names = set(zf.namelist())
        if "content.json" in names:
            data = json.loads(zf.read("content.json").decode("utf-8-sig"))
            sheets = data if isinstance(data, list) else (data.get("sheets") or [])
            return [_xmind_json_topic(s.get("rootTopic") or {}) for s in sheets if isinstance(s, dict)]
        if "content.xml" in names:
            root_el = ET.fromstring(zf.read("content.xml"))
            roots = []
            for sheet in root_el:
                if _local_name(sheet.tag) != "sheet":
                    continue
                topic_el = _xml_child(sheet, "topic")
                if topic_el is not None:
                    roots.append(_xmind_xml_topic(topic_el))
            return roots
    raise ValueError("这个 .xmind 里既没有 content.json 也没有 content.xml，无法识别")


def _split_field(title):
    """把「接口：query」这种子节点标题拆成（字段名, 值）。"""
    for sep in ("：", ":", "=", "＝"):
        idx = title.find(sep)
        if idx > 0:
            field = _norm_header(title[:idx])
            if field:
                return field, title[idx + 1:].strip()
    return None, None


def _xmind_collect(node, rows):
    fields, sub_topics = {}, []
    for child in node["children"]:
        field, value = _split_field(child["title"])
        if field:
            fields.setdefault(field, value)
        else:
            sub_topics.append(child)
    if fields:
        rows.append((node, fields))
    for child in sub_topics:
        _xmind_collect(child, rows)


def parse_xmind(raw):
    """XMind 文件（bytes）-> 用例列表。"""
    roots = _xmind_roots(raw)
    rows = []
    for root in roots:
        _xmind_collect(root, rows)

    cases, errors = [], []
    for idx, (node, fields) in enumerate(rows, start=1):
        raw_case = {
            "auto_id": "X%03d" % idx,
            "case_id": fields.get("case_id", ""),
            "name": node["title"] or fields.get("name", ""),
            "api": fields.get("api", ""),
            "params_raw": fields.get("params", ""),
            "expect_code": fields.get("expect_code", ""),
            "expect_fields_raw": fields.get("expect_fields", ""),
            "sign_mode": fields.get("sign_mode", ""),
            "enabled": fields.get("enabled", ""),
            "remark": fields.get("remark", ""),
        }
        case = _build_case(raw_case, "节点「%s」" % (node["title"] or raw_case["auto_id"]), errors)
        if case:
            cases.append(case)

    _raise_case_errors(cases, errors,
                       "没在脑图里找到用例：用例节点下需要有「接口」「请求参数」等子节点，可参考样例 xmind")
    return cases


# ============================ 变量替换 ============================
VAR_RE = re.compile(r"\$\{([A-Za-z0-9_]+)\}")


def substitute(text, variables):
    missing = []

    def repl(match):
        key = match.group(1)
        value = variables.get(key)
        if value is None or str(value) == "":
            if key not in missing:
                missing.append(key)
            return ""
        return str(value)

    return VAR_RE.sub(repl, text), missing


# ============================ 断言 ============================
def _resolve(obj, path):
    cur = obj
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return False, None
    return True, cur


def _as_text(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return ""
    return str(value)


def check_field(path, rule, payload):
    exists, actual = _resolve(payload, path)
    rule_text = _as_text(rule).strip()

    if rule_text == "exists":
        return (True, "") if exists else (False, "字段 %s 不存在" % path)
    if rule_text == "notnull":
        if not exists:
            return False, "字段 %s 不存在" % path
        return (True, "") if actual is not None else (False, "字段 %s 为 null" % path)
    if rule_text == "null":
        if not exists:
            return False, "字段 %s 不存在" % path
        return (True, "") if actual is None else (False, "字段 %s 期望 null，实际 %s" % (path, _as_text(actual)))
    if rule_text.startswith("contains:"):
        keywords = [k for k in rule_text[len("contains:"):].split("|") if k != ""]
        if not exists:
            return False, "字段 %s 不存在" % path
        text = _as_text(actual)
        for kw in keywords:
            if kw in text:
                return True, ""
        return False, "字段 %s 期望包含「%s」，实际「%s」" % (path, " 或 ".join(keywords), text)

    if not exists:
        return False, "字段 %s 不存在" % path
    if _as_text(actual) == rule_text:
        return True, ""
    return False, "字段 %s 期望「%s」，实际「%s」" % (path, rule_text, _as_text(actual))


def check_code(expect_code, actual_code):
    expect = _as_text(expect_code).strip()
    if expect in ("", "*"):
        return True, ""
    if expect.startswith("!"):
        if _as_text(actual_code) == expect[1:].strip():
            return False, "code 期望不等于 %s，实际就是 %s" % (expect[1:].strip(), _as_text(actual_code))
        return True, ""
    if _as_text(actual_code) == expect:
        return True, ""
    return False, "code 期望 %s，实际 %s" % (expect, _as_text(actual_code))


# ============================ 执行引擎 ============================
def execute_case(case, gateway, variables):
    """跑一条用例，返回报告明细 dict。"""
    if case["api"] == "page":
        return execute_page_case(case, variables)
    item = {
        "case_id": case["case_id"], "case_name": case["name"], "api": case["api"],
        "status": "ERROR", "expected": "", "actual_code": "", "actual_msg": "",
        "http_status": None, "cost_ms": 0, "detail": [], "request_body": "",
        "response_body": "", "url": gateway.rstrip("/") + API_PATHS[case["api"]],
    }
    expects = []
    if _as_text(case["expect_code"]).strip() not in ("", "*"):
        expects.append("code=%s" % case["expect_code"])
    for path, rule in case["expect_fields"].items():
        expects.append("%s %s" % (path, _as_text(rule)))
    item["expected"] = "；".join(expects) if expects else "不校验"

    # 1. 变量替换（reqTime / random 按「每条用例」重新取，避免同一轮里订单号重复）
    stamp = next_req_time()
    case_vars = dict(variables)
    case_vars.update({"reqTime": str(stamp), "timestamp": str(stamp), "random": str(stamp)[-6:]})
    params_raw, missing = substitute(case["params_raw"], case_vars)
    if missing:
        item["status"] = "SKIP"
        item["detail"] = ["变量未提供：%s（可在执行配置里填写）" % "、".join(missing)]
        return item

    try:
        params = json.loads(params_raw)
    except Exception as exc:
        item["detail"] = ["变量替换后请求参数不再是合法 JSON：%s" % exc]
        return item

    # 2. 签名（回调接口不代签：签名由渠道 RSA 生成，报文按用例原样发送）
    if case["api"] in CALLBACK_APIS:
        pass
    elif case["sign_mode"] == "正确":
        params["sign"] = build_sign(params)
    elif case["sign_mode"] == "错误":
        params["sign"] = "0" * 32
    else:
        params.pop("sign", None)

    item["request_body"] = urllib.parse.urlencode(params, encoding="utf-8")

    # 3. 发请求
    status, text, cost, err = http_post(item["url"], params)
    item["http_status"] = status
    item["cost_ms"] = cost
    item["response_body"] = text

    if err:
        item["detail"] = ["请求失败：%s" % err,
                          "排查：确认支付网关 %s 已启动（一键启动.bat）" % gateway]
        return item
    if status != 200:
        item["detail"] = ["HTTP 状态码 %s，期望 200" % status]
        return item

    try:
        payload = json.loads(text)
    except Exception:
        # 渠道回调响应是纯文本（如 order not exists / ERROR / SUCCESS），
        # 装进 _raw 后照样能用「期望字段」做包含判断
        payload = {"_raw": text.strip()}

    apply_assertions(item, case, payload)
    return item


def apply_assertions(item, case, payload):
    """统一的断言：先比 code，再按「期望字段」逐条比。"""
    plain = "code" not in payload and "_raw" in payload
    if plain:
        item["actual_code"] = ""
        item["actual_msg"] = _as_text(payload.get("_raw")).strip()
    else:
        item["actual_code"] = _as_text(payload.get("code"))
        item["actual_msg"] = _as_text(payload.get("msg"))
    problems = []
    ok, msg = check_code(case["expect_code"], payload.get("code"))
    if not ok:
        problems.append(msg)
    for path, rule in case["expect_fields"].items():
        ok, msg = check_field(path, rule, payload)
        if not ok:
            problems.append(msg)
    if problems:
        item["status"] = "FAIL"
        item["detail"] = problems
    else:
        item["status"] = "PASS"
        if plain:
            item["detail"] = ["HTTP %s，响应文本「%s」" % (item["http_status"], item["actual_msg"][:200])]
        else:
            item["detail"] = ["code=%s，信息「%s」" % (item["actual_code"], item["actual_msg"])]


# ---------------------- 页面校验 ----------------------
# 用系统自带 Edge/Chrome 的无头模式渲染页面，再对标题 / 可见文案 / 控件属性做断言。
# 说明：验的是「页面能正常渲染、关键文案和控件还在」，不是点击输入这类交互操作。
BROWSER_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]


def find_browser():
    for path in BROWSER_CANDIDATES:
        if os.path.exists(path):
            return path
    return None


class _PageParser(HTMLParser):
    """从渲染后的 HTML 抽标题、可见文本、表单控件摘要。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.parts = []
        self.controls = []
        self._in_title = False
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in ("script", "style"):
            self._skip += 1
            return
        if tag == "title":
            self._in_title = True
        if tag in ("input", "select", "button", "textarea"):
            desc = tag + ("#" + attrs["id"] if attrs.get("id") else "")
            for key in ("type", "min", "max", "value", "placeholder"):
                if attrs.get(key):
                    desc += " %s=%s" % (key, attrs[key])
            self.controls.append(desc)
        if tag == "option" and attrs.get("value"):
            self.controls.append("option value=" + attrs["value"])
        if tag in ("br", "div", "p", "li", "tr", "h1", "h2", "h3", "button", "label"):
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1
        if tag == "title":
            self._in_title = False
        if tag in ("div", "p", "li", "tr", "h1", "h2", "h3", "button", "label"):
            self.parts.append(" ")

    def handle_data(self, data):
        if self._skip:
            return
        text = data.strip()
        if not text:
            return
        if self._in_title:
            self.title += text
        else:
            self.parts.append(text)

    def text(self):
        return " ".join(" ".join(self.parts).split())


def load_page(url, wait_ms=3000):
    """无头渲染页面，返回 (payload, error)；payload 和接口响应同结构，方便复用断言。"""
    exe = find_browser()
    if not exe:
        return None, "没找到 Edge/Chrome，页面用例无法执行"
    with tempfile.TemporaryDirectory() as profile:
        cmd = [exe, "--headless=new", "--disable-gpu", "--no-first-run",
               "--no-default-browser-check", "--disable-extensions",
               "--user-data-dir=" + profile,
               "--virtual-time-budget=%d" % wait_ms, "--dump-dom", url]
        try:
            out = subprocess.run(cmd, capture_output=True, timeout=60)
        except Exception as exc:
            return None, "调用浏览器失败：%s" % exc

    html = out.stdout.decode("utf-8", "replace")
    if not html.strip():
        err = out.stderr.decode("utf-8", "replace").strip()
        return None, "页面没有渲染出内容：%s" % (err[:200] or "未知原因")

    parser = _PageParser()
    parser.feed(html)
    return {
        "code": 0,
        "msg": "页面打开成功",
        "title": parser.title.strip(),
        "text": parser.text(),
        "controls": " | ".join(parser.controls),
        "html": html,
        "htmlLen": len(html),
    }, None


def execute_page_case(case, variables):
    item = {
        "case_id": case["case_id"], "case_name": case["name"], "api": "page",
        "status": "ERROR", "expected": "", "actual_code": "", "actual_msg": "",
        "http_status": None, "cost_ms": 0, "detail": [], "request_body": "",
        "response_body": "", "url": "",
    }
    expects = []
    if _as_text(case["expect_code"]).strip() not in ("", "*"):
        expects.append("code=%s" % case["expect_code"])
    for path, rule in case["expect_fields"].items():
        expects.append("%s %s" % (path, _as_text(rule)))
    item["expected"] = "；".join(expects) if expects else "不校验"

    params = case["params"]
    url = (params.get("url") or "").strip()
    if not url:
        item["detail"] = ["请求参数里缺少 url"]
        return item
    if "${" in url:
        url, missing = substitute(url, variables)
        if missing:
            item["status"] = "SKIP"
            item["detail"] = ["变量未提供：%s" % "、".join(missing)]
            return item

    item["url"] = url
    item["request_body"] = url
    started = time.perf_counter()
    payload, err = load_page(url, int(params.get("waitMs") or 3000))
    item["cost_ms"] = int((time.perf_counter() - started) * 1000)

    if err:
        item["detail"] = [err]
        return item

    item["http_status"] = 200
    item["response_body"] = "title: %s\n\n可见文本(前 1200 字)：\n%s\n\nHTML 长度：%s" % (
        payload["title"], payload["text"][:1200], payload["htmlLen"])
    apply_assertions(item, case, payload)
    return item


def run_report(cases, gateway, variables, report_name, filename):
    targets = [c for c in cases if c["enabled"]]
    with STATE_LOCK:
        STATE.update({"running": True, "done": 0, "total": len(targets), "message": "执行中"})

    started_at = time.strftime("%Y-%m-%d %H:%M:%S")
    t0 = time.perf_counter()
    items = []
    for case in targets:
        items.append(execute_case(case, gateway, variables))
        with STATE_LOCK:
            STATE["done"] = len(items)
    duration = int((time.perf_counter() - t0) * 1000)

    passed = sum(1 for i in items if i["status"] == "PASS")
    skipped = sum(1 for i in items if i["status"] == "SKIP")
    failed = len(items) - passed - skipped
    executed = passed + failed
    rate = round(passed / executed * 100, 1) if executed else 0.0

    conn = db()
    try:
        cur = conn.cursor()
        cur.execute(
            """INSERT INTO report(name, gateway, filename, total, passed, failed, skipped,
                                  pass_rate, duration_ms, started_at)
               VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (report_name, gateway, filename, len(items), passed, failed, skipped,
             rate, duration, started_at),
        )
        report_id = cur.lastrowid
        for seq, item in enumerate(items, start=1):
            cur.execute(
                """INSERT INTO report_item(report_id, seq, case_id, case_name, api, status,
                                           expected, actual_code, actual_msg, http_status,
                                           cost_ms, detail, request_body, response_body, url)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (report_id, seq, item["case_id"], item["case_name"], item["api"], item["status"],
                 item["expected"], item["actual_code"], item["actual_msg"], item["http_status"],
                 item["cost_ms"], "\n".join(item["detail"]), item["request_body"],
                 item["response_body"], item["url"]),
            )
        conn.commit()
    finally:
        conn.close()

    with STATE_LOCK:
        STATE.update({"running": False, "done": len(items), "message": "已完成"})

    return {
        "id": report_id, "name": report_name, "total": len(items), "passed": passed,
        "failed": failed, "skipped": skipped, "pass_rate": rate,
        "duration_ms": duration, "started_at": started_at,
    }


# ============================ 报告 / 用例集读取 ============================
def row_to_dict(row):
    return {k: row[k] for k in row.keys()}


def active_case_set():
    conn = db()
    try:
        row = conn.execute(
            "SELECT * FROM case_set WHERE is_active=1 ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return row_to_dict(row) if row else None
    finally:
        conn.close()


def list_reports(limit=50):
    conn = db()
    try:
        rows = conn.execute(
            "SELECT * FROM report ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [row_to_dict(r) for r in rows]
    finally:
        conn.close()


def get_report(report_id):
    conn = db()
    try:
        head = conn.execute("SELECT * FROM report WHERE id=?", (report_id,)).fetchone()
        if not head:
            return None
        items = conn.execute(
            "SELECT * FROM report_item WHERE report_id=? ORDER BY seq", (report_id,)
        ).fetchall()
        data = row_to_dict(head)
        data["items"] = [row_to_dict(i) for i in items]
        return data
    finally:
        conn.close()


def delete_report(report_id):
    conn = db()
    try:
        conn.execute("DELETE FROM report_item WHERE report_id=?", (report_id,))
        conn.execute("DELETE FROM report WHERE id=?", (report_id,))
        conn.commit()
    finally:
        conn.close()


# ============================ 可选：从本地库取真实订单号 ============================
def latest_order_from_db(mch_no):
    exe = None
    for cand in MYSQL_EXE_CANDIDATES:
        if os.path.sep in cand:
            if os.path.exists(cand):
                exe = cand
                break
        else:
            exe = cand
            break
    if not exe:
        return {"ok": False, "msg": "没找到 mysql.exe，请手动填写订单号"}

    sql = ("SELECT pay_order_id, mch_order_no FROM t_pay_order WHERE mch_no='%s' "
           "ORDER BY created_at DESC LIMIT 1;"
           "SELECT refund_order_id, mch_refund_no FROM t_refund_order WHERE mch_no='%s' "
           "ORDER BY created_at DESC LIMIT 1;" % (mch_no.replace("'", ""), mch_no.replace("'", "")))
    cmd = [exe, "--user=" + MYSQL_USER, "--password=" + MYSQL_PASSWORD,
           "--host=" + MYSQL_HOST, "--port=" + MYSQL_PORT, "-N", "-e", sql, MYSQL_DB]
    try:
        out = subprocess.run(cmd, capture_output=True, timeout=15)
    except Exception as exc:
        return {"ok": False, "msg": "调用 mysql 失败：%s" % exc}
    if out.returncode != 0:
        err = out.stderr.decode("utf-8", "replace").strip()
        return {"ok": False, "msg": "查询失败：" + (err[:160] or "未知错误")}
    lines = [l for l in out.stdout.decode("utf-8", "replace").splitlines() if l.strip()]
    if not lines:
        return {"ok": False, "msg": "该商户下还没有订单，可先跑一笔下单或直接留空"}
    pay = lines[0].split("\t")
    result = {"ok": True, "payOrderId": pay[0], "mchOrderNo": pay[1] if len(pay) > 1 else "",
              "refundOrderId": "", "mchRefundNo": ""}
    if len(lines) > 1:
        ref = lines[1].split("\t")
        result["refundOrderId"] = ref[0]
        result["mchRefundNo"] = ref[1] if len(ref) > 1 else ""
    return result


# ============================ HTTP 服务 ============================
MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
}


class Handler(BaseHTTPRequestHandler):
    server_version = "JeepayTestPlatform/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stdout.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), fmt % args))

    # ---------- 工具 ----------
    def send_json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_text(self, text, status=200, mime="text/plain; charset=utf-8", extra=None):
        body = text.encode("utf-8") if isinstance(text, str) else text
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def read_json_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        if not raw:
            return {}
        return json.loads(raw.decode("utf-8"))

    def serve_static(self, rel):
        rel = rel.lstrip("/")
        full = os.path.normpath(os.path.join(STATIC_DIR, rel))
        if not full.startswith(os.path.normpath(STATIC_DIR)) or not os.path.isfile(full):
            self.send_json({"ok": False, "msg": "文件不存在"}, 404)
            return
        with open(full, "rb") as fh:
            content = fh.read()
        mime = MIME.get(os.path.splitext(full)[1].lower(), "application/octet-stream")
        self.send_text(content, 200, mime)

    # ---------- GET ----------
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)

        try:
            if path == "/" or path == "/index.html":
                self.serve_static("index.html")
            elif path.startswith("/static/"):
                self.serve_static(path[len("/static/"):])
            elif path == "/api/cases":
                current = active_case_set()
                if not current:
                    self.send_json({"ok": True, "exists": False})
                    return
                cases = json.loads(current["cases_json"])
                self.send_json({
                    "ok": True, "exists": True,
                    "filename": current["filename"], "created_at": current["created_at"],
                    "total": current["total"], "enabled": current["enabled"],
                    "cases": [{"case_id": c["case_id"], "name": c["name"],
                               "api": c["api"], "enabled": c["enabled"],
                               "remark": c.get("remark", "")} for c in cases],
                })
            elif path == "/api/reports":
                self.send_json({"ok": True, "reports": list_reports()})
            elif path == "/api/report":
                rid = (query.get("id") or [""])[0]
                if not rid.isdigit():
                    self.send_json({"ok": False, "msg": "缺少报告 id"}, 400)
                    return
                data = get_report(int(rid))
                if not data:
                    self.send_json({"ok": False, "msg": "报告不存在"}, 404)
                    return
                self.send_json({"ok": True, "report": data})
            elif path == "/api/progress":
                with STATE_LOCK:
                    self.send_json(dict(STATE))
            elif path == "/api/ping":
                gateway = (query.get("gateway") or [DEFAULT_GATEWAY])[0].rstrip("/")
                url = gateway + API_PATHS["query"]
                started = time.perf_counter()
                try:
                    with urllib.request.urlopen(url, timeout=3) as resp:
                        text = resp.read().decode("utf-8", "replace")
                    cost = int((time.perf_counter() - started) * 1000)
                    alive = '"code"' in text.replace(" ", "")
                    self.send_json({"ok": alive, "cost_ms": cost,
                                    "msg": "网关在线" if alive else "端口通了但返回不是标准 JSON",
                                    "sample": text[:120]})
                except Exception as exc:
                    self.send_json({"ok": False, "msg": "连不上网关：%s" % exc})
            elif path == "/api/sample.csv":
                if not os.path.isfile(SAMPLE_FILE):
                    self.send_json({"ok": False, "msg": "样例文件缺失"}, 404)
                    return
                with open(SAMPLE_FILE, "rb") as fh:
                    content = fh.read()
                self.send_text(content, 200, "text/csv; charset=utf-8", {
                    "Content-Disposition": "attachment; filename=\"cases-sample.csv\""
                })
            elif path == "/api/sample.xmind":
                sample = os.path.join(BASE_DIR, "samples", "cases.xmind")
                if not os.path.isfile(sample):
                    self.send_json({"ok": False, "msg": "样例文件缺失"}, 404)
                    return
                with open(sample, "rb") as fh:
                    content = fh.read()
                self.send_text(content, 200, "application/octet-stream", {
                    "Content-Disposition": "attachment; filename=\"cases-sample.xmind\""
                })
            elif path == "/api/db/latest-order":
                mch_no = (query.get("mchNo") or [MCH_NO])[0]
                self.send_json(latest_order_from_db(mch_no))
            else:
                self.send_json({"ok": False, "msg": "接口不存在"}, 404)
        except Exception as exc:  # 兜底，避免把服务打挂
            self.send_json({"ok": False, "msg": "服务内部错误：%s" % exc}, 500)

    # ---------- POST ----------
    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            if path == "/api/upload":
                payload = self.read_json_body()
                filename = (payload.get("filename") or "cases.csv").strip()
                content = payload.get("content") or ""
                content_b64 = payload.get("contentBase64") or ""
                is_xmind = bool(content_b64) or filename.lower().endswith(".xmind")
                try:
                    if is_xmind:
                        if not content_b64:
                            raise ValueError("这个 .xmind 没有以二进制方式上传，请重新选择文件")
                        cases = parse_xmind(base64.b64decode(content_b64))
                    else:
                        if not content.strip():
                            raise ValueError("文件内容为空")
                        cases = parse_cases(content)
                except ValueError as exc:
                    self.send_json({"ok": False, "msg": str(exc)}, 400)
                    return

                conn = db()
                try:
                    conn.execute("UPDATE case_set SET is_active=0")
                    conn.execute(
                        """INSERT INTO case_set(filename, created_at, total, enabled, cases_json, is_active)
                           VALUES(?,?,?,?,?,1)""",
                        (filename, time.strftime("%Y-%m-%d %H:%M:%S"), len(cases),
                         sum(1 for c in cases if c["enabled"]),
                         json.dumps(cases, ensure_ascii=False)),
                    )
                    conn.commit()
                finally:
                    conn.close()
                self.send_json({"ok": True, "total": len(cases),
                                "enabled": sum(1 for c in cases if c["enabled"]),
                                "filename": filename})
            elif path == "/api/run":
                with STATE_LOCK:
                    if STATE["running"]:
                        self.send_json({"ok": False, "msg": "上一轮还在执行，请稍候"}, 409)
                        return
                payload = self.read_json_body()
                current = active_case_set()
                if not current:
                    self.send_json({"ok": False, "msg": "还没有用例集，请先上传 CSV"}, 400)
                    return
                cases = json.loads(current["cases_json"])
                gateway = (payload.get("gateway") or DEFAULT_GATEWAY).strip().rstrip("/")

                variables = {
                    "reqTime": str(int(time.time() * 1000)),
                    "timestamp": str(int(time.time() * 1000)),
                    "random": str(int(time.time() * 1000))[-6:],
                    "mchNo": MCH_NO,
                    "appId": APP_ID,
                }
                for key, value in (payload.get("vars") or {}).items():
                    if str(value).strip() != "":
                        variables[key] = str(value).strip()

                report_name = (payload.get("name") or "").strip() or (
                    "用例执行 " + time.strftime("%m-%d %H:%M:%S"))
                summary = run_report(cases, gateway, variables, report_name, current["filename"])
                self.send_json({"ok": True, "summary": summary})
            else:
                self.send_json({"ok": False, "msg": "接口不存在"}, 404)
        except Exception as exc:
            with STATE_LOCK:
                STATE.update({"running": False, "message": "异常中断：%s" % exc})
            self.send_json({"ok": False, "msg": "服务内部错误：%s" % exc}, 500)

    # ---------- DELETE ----------
    def do_DELETE(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/report":
            rid = (urllib.parse.parse_qs(parsed.query).get("id") or [""])[0]
            if not rid.isdigit():
                self.send_json({"ok": False, "msg": "缺少报告 id"}, 400)
                return
            delete_report(int(rid))
            self.send_json({"ok": True})
            return
        self.send_json({"ok": False, "msg": "接口不存在"}, 404)


def main():
    init_db()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print("=" * 52)
    print(" Jeepay 本地测试平台已启动")
    print(" 浏览器打开： http://%s:%s" % (HOST, PORT))
    print(" 用例样例：   %s" % SAMPLE_FILE)
    print(" 数据文件：   %s" % DB_PATH)
    print(" 按 Ctrl+C 停止")
    print("=" * 52)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
