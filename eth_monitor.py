#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ETH 一小时波动监控器（Gate.io 永续合约版）

监控 ETH_USDT 永续合约，滚动 60 分钟涨跌幅（绝对值）超过阈值时，发 QQ 邮件告警。

背景：
- 数据源用 Gate.io 公开行情接口（免费、无需 key），因为币安 fapi 会屏蔽美国 IP（GitHub Actions 在美国）。
- ticker 接口只有 24h 涨跌幅，算不了"一小时"，所以用 1m K 线（limit=61）取当前价 vs 60 分钟前价。

特性：
- 标的：ETH（ETH_USDT 永续），24/7 全天候，无需区分盘前盘后。
- 指标：滚动 60 分钟涨跌幅绝对值 >= 阈值（默认 0.7%），涨跌都报，邮件注明方向。
- 冷却：同一方向 30 分钟内不重复告警（可配置），冷却状态会 commit 回仓库跨 run 持久化。
- 零第三方依赖：仅用 Python 标准库。

用法：
  python eth_monitor.py            正常监控
  python eth_monitor.py --check    忽略冷却，强制取价打印诊断（不发邮件）
  python eth_monitor.py --test     取价 + 发一封测试邮件

配置：eth_config.json（阈值、冷却、收件人）
密钥：环境变量 SMTP_USER / SMTP_PASSWORD（QQ 邮箱授权码）
"""

import json
import os
import sys
import time
import ssl
import smtplib
from datetime import datetime
from email.header import Header
from email.mime.text import MIMEText
from urllib import request
from urllib.error import URLError, HTTPError

try:
    from zoneinfo import ZoneInfo
    BJ_TZ = ZoneInfo("Asia/Shanghai")
except Exception:  # noqa: BLE001
    from datetime import timezone, timedelta
    BJ_TZ = timezone(timedelta(hours=8))

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "eth_config.json")
STATE_PATH = os.path.join(BASE_DIR, "state", "eth_alerts.json")

API_KLINES = "https://api.gateio.ws/api/v4/futures/usdt/candlesticks"


# --------------------------------------------------------------------------
# 基础工具
# --------------------------------------------------------------------------

def http_get_json(url, timeout=20):
    req = request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    with request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fnum(v):
    try:
        if v is None or v == "":
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def load_json(path, default):
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            return default
    return default


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def load_config():
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


# --------------------------------------------------------------------------
# 取一小时涨跌幅（滚动 60 分钟，用 1m K 线）
# --------------------------------------------------------------------------

def fetch_1h_change(contract):
    """返回 (change_pct, last_price, prev_price, kline_count)。"""
    url = "%s?contract=%s&interval=1m&limit=61" % (API_KLINES, contract)
    klines = http_get_json(url)
    if not isinstance(klines, list) or len(klines) < 2:
        return None, None, None, len(klines) if isinstance(klines, list) else 0
    last = fnum(klines[-1].get("c"))
    prev = fnum(klines[0].get("c"))
    if not last or not prev or prev <= 0:
        return None, last, prev, len(klines)
    change = (last - prev) / prev * 100.0
    return change, last, prev, len(klines)


# --------------------------------------------------------------------------
# 邮件
# --------------------------------------------------------------------------

def send_email(cfg, subject, body):
    smtp = cfg.get("smtp", {})
    user = os.environ.get("SMTP_USER") or smtp.get("user", "")
    password = os.environ.get("SMTP_PASSWORD") or smtp.get("password", "")
    to_raw = os.environ.get("EMAIL_TO") or cfg.get("email", {}).get("to", [])
    if isinstance(to_raw, str):
        to_list = [x.strip() for x in to_raw.split(",") if x.strip()]
    else:
        to_list = [str(x) for x in to_raw]

    if not user or not password:
        print("[邮件] 未配置 SMTP 账号/授权码，跳过发送。")
        return False
    if not to_list:
        print("[邮件] 未配置收件人，跳过发送。")
        return False

    host = smtp.get("host", "smtp.qq.com")
    port = int(smtp.get("port", 465))

    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"] = Header(subject, "utf-8")
    msg["From"] = user
    msg["To"] = ", ".join(to_list)

    ctx = ssl.create_default_context()
    with smtplib.SMTP_SSL(host, port, context=ctx, timeout=30) as server:
        server.login(user, password)
        server.sendmail(user, to_list, msg.as_string())
    print("[邮件] 已发送 -> %s" % ", ".join(to_list))
    return True


def build_body(change, last, prev, threshold, now_bj):
    direction = "上涨" if change >= 0 else "下跌"
    lines = [
        "ETH 一小时波动告警（Gate 永续）",
        "=" * 28,
        "",
        "北京时间：%s" % now_bj.strftime("%Y-%m-%d %H:%M:%S"),
        "",
        "ETH 现价：%.2f USDT" % last,
        "1小时涨跌幅：%+.2f%%（%s）" % (change, direction),
        "1小时前价格：%.2f USDT" % prev,
        "",
        "触发阈值：±%.2f%%" % threshold,
        "-" * 28,
        "数据源：Gate.io ETH_USDT 永续合约。本邮件由 GitHub Actions 自动发送，请勿直接回复。",
    ]
    return "\n".join(lines)


# --------------------------------------------------------------------------
# 核心流程
# --------------------------------------------------------------------------

def run_monitor():
    cfg = load_config()
    contract = cfg.get("contract", "ETH_USDT")
    threshold = float(cfg.get("threshold_pct", 0.7))
    cooldown = int(cfg.get("cooldown_minutes", 30))
    now_bj = datetime.now(BJ_TZ)

    try:
        change, last, prev, kcount = fetch_1h_change(contract)
    except (URLError, HTTPError, OSError, ValueError) as e:
        print("[错误] 获取 Gate 行情失败：%s" % str(e)[:120])
        return

    print("[数据] ETH 现价=%s 1小时涨跌=%s K线=%d 根"
          % (("" if last is None else "%.2f" % last),
             ("" if change is None else "%+.2f%%" % change), kcount))

    if change is None or last is None or prev is None:
        print("[提示] 数据不足，跳过。")
        return

    if abs(change) < threshold:
        print("[未触发] 1小时涨跌幅 %+.2f%% 未达阈值 ±%.2f%%。" % (change, threshold))
        return

    direction = "up" if change >= 0 else "down"
    state = load_json(STATE_PATH, {})
    now = time.time()
    last_t = state.get("last_alert_t", 0)
    last_dir = state.get("last_direction", "")

    if (now - last_t) < cooldown * 60 and last_dir == direction:
        print("[冷却] 同方向（%s）仍在 %d 分钟冷却期内，已抑制。" % (direction, cooldown))
        return

    subject = "【ETH告警】1小时%s %.2f%%（%s）" % (
        "上涨" if direction == "up" else "下跌", abs(change),
        now_bj.strftime("%H:%M"))
    body = build_body(change, last, prev, threshold, now_bj)
    sent = send_email(cfg, subject, body)
    if sent:
        save_json(STATE_PATH, {"last_alert_t": int(now), "last_direction": direction,
                               "change_pct": change, "price": last})
        print("[告警] 已发送并记录冷却。")
    else:
        print("[告警] 邮件发送失败，未记录冷却（下次仍会重试）。")


def run_check():
    cfg = load_config()
    contract = cfg.get("contract", "ETH_USDT")
    threshold = float(cfg.get("threshold_pct", 0.7))
    now_bj = datetime.now(BJ_TZ)
    try:
        change, last, prev, kcount = fetch_1h_change(contract)
    except (URLError, HTTPError, OSError, ValueError) as e:
        print("[错误] 获取 Gate 行情失败：%s" % str(e)[:120])
        return
    print("== ETH 监控自检 @ %s ==" % now_bj.strftime("%Y-%m-%d %H:%M:%S"))
    print("合约：%s | 阈值：±%.2f%% | K线根数：%d" % (contract, threshold, kcount))
    print("现价：%s USDT" % ("%.2f" % last if last else "-"))
    print("1小时前价格：%s USDT" % ("%.2f" % prev if prev else "-"))
    print("1小时涨跌幅：%s" % ("%+.2f%%" % change if change is not None else "-"))
    if change is not None:
        hit = abs(change) >= threshold
        print("是否触发：%s" % ("是（超阈值）" if hit else "否（未超阈值）"))
    state = load_json(STATE_PATH, {})
    print("冷却状态：%s" % (json.dumps(state, ensure_ascii=False) if state else "无记录"))


def run_test():
    cfg = load_config()
    contract = cfg.get("contract", "ETH_USDT")
    threshold = float(cfg.get("threshold_pct", 0.7))
    now_bj = datetime.now(BJ_TZ)
    try:
        change, last, prev, kcount = fetch_1h_change(contract)
    except (URLError, HTTPError, OSError, ValueError) as e:
        print("[错误] 获取 Gate 行情失败：%s" % str(e)[:120])
        return
    body = "ETH 监控测试邮件（Gate 永续）\n" + "=" * 28 + "\n\n" \
           "北京时间：%s\n\n" % now_bj.strftime("%Y-%m-%d %H:%M:%S") + \
           "现价：%s USDT\n" % ("%.2f" % last if last else "-") + \
           "1小时涨跌幅：%s\n" % ("%+.2f%%" % change if change is not None else "-") + \
           "阈值：±%.2f%%\n\n" % threshold + \
           "收到此邮件 = 取价 + 发信链路已打通。"
    print(body)
    sent = send_email(cfg, "【ETH监控】链路测试（Gate）", body)
    print("[测试] 邮件发送：%s" % ("成功" if sent else "未发送（缺 SMTP 配置）"))


def main():
    if "--check" in sys.argv:
        run_check()
    elif "--test" in sys.argv:
        run_test()
    else:
        run_monitor()


if __name__ == "__main__":
    main()
