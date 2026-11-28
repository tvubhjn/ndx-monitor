#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
自选监控器（28 品种 · Gate.io 永续合约版）

监控范围：用户自选的 28 个品种，全部在 Gate.io USDT 永续合约上架——
  商品（黄金/白银/原油）、加密（ETH/HYPE）、杠杆ETF（SOXL）、
  美股七姐妹 + 美股个股、韩股（三星/海力士）、A股（源杰/中芯/长鑫）。

特性：
- 数据源：Gate.io 公开行情接口，免费、无需 key，一次调用拿全量 ticker
- 信号：24h 涨跌幅 或 最近 1 小时振幅 超阈值（每个品种独立阈值，见 watchlist_config.json）
- 邮件：涨跌分组（涨前跌后、涨红跌绿），标注流动性，HTML 格式
- 全天候：Gate 合约 24/7 交易，无需美股时段判断
- 零第三方依赖：仅用 Python 标准库

用法：
  python watchlist_monitor.py            正常监控（仅超阈值才发邮件）
  python watchlist_monitor.py --check    忽略阈值，打印全部 28 品种行情诊断
  python watchlist_monitor.py --test     取价 + 发一封测试邮件（含波动排行）

配置：watchlist_config.json（品种、阈值、收件人）
密钥：环境变量 SMTP_USER / SMTP_PASSWORD（QQ 邮箱授权码，勿写入任何文件）
"""

import json
import os
import sys
import ssl
import smtplib
from datetime import datetime
from email.header import Header
from email.mime.text import MIMEText
from urllib import request
from urllib.error import URLError, HTTPError
from concurrent.futures import ThreadPoolExecutor

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "watchlist_config.json")

try:
    from zoneinfo import ZoneInfo
    BJ_TZ = ZoneInfo("Asia/Shanghai")
except Exception:  # noqa: BLE001
    from datetime import timezone, timedelta
    BJ_TZ = timezone(timedelta(hours=8))

API_TICKERS = "https://api.gateio.ws/api/v4/futures/usdt/tickers"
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


def load_config():
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def fetch_tickers():
    arr = http_get_json(API_TICKERS)
    out = {}
    for t in arr:
        if isinstance(t, dict):
            out[t.get("contract", "")] = t
    return out


def fetch_1h_amp(contract):
    """拉 1m K 线算最近 60 分钟振幅（%），失败返回 None。"""
    url = "%s?contract=%s&interval=1m&limit=61" % (API_KLINES, contract)
    try:
        klines = http_get_json(url)
    except (URLError, HTTPError, OSError, ValueError):
        return None
    if not isinstance(klines, list) or len(klines) < 10:
        return None
    highs = [fnum(k.get("h")) for k in klines if isinstance(k, dict)]
    lows = [fnum(k.get("l")) for k in klines if isinstance(k, dict)]
    highs = [x for x in highs if x]
    lows = [x for x in lows if x]
    if not highs or not lows:
        return None
    prev = fnum(klines[0].get("c"))
    if not prev or prev <= 0:
        return None
    return (max(highs) - min(lows)) / prev * 100.0


def fmt_volume(v):
    """成交额格式化：返回中文单位字符串。v 单位为 USDT。"""
    if v is None:
        return "-"
    if v >= 1e8:
        return "%.2f亿U" % (v / 1e8)
    if v >= 1e4:
        return "%.0f万U" % (v / 1e4)
    return "%.0fU" % v


# --------------------------------------------------------------------------
# 告警判定
# --------------------------------------------------------------------------

def evaluate(item, tk, amp_1h):
    sym = item["symbol"]
    name = item.get("name", sym)
    grp = item.get("group", "")
    change_thr = item.get("change_pct", 3.0)
    amp_thr = item.get("amp_pct", 2.5)

    last = fnum(tk.get("last"))
    chg = fnum(tk.get("change_percentage"))
    vol = fnum(tk.get("volume_24h_quote"))

    if last is None or last <= 0 or chg is None:
        return None

    amp = amp_1h  # 最近 60 分钟振幅（%）

    direction = None
    if chg >= change_thr:
        direction = "up"
    elif chg <= -change_thr:
        direction = "down"

    amp_hit = amp is not None and amp >= amp_thr

    if not direction and not amp_hit:
        return None

    return {
        "symbol": sym,
        "name": name,
        "group": grp,
        "price": last,
        "change_pct": chg,
        "amplitude_pct": amp,
        "volume": vol,
        "direction": direction,
        "amp_hit": amp_hit,
    }


# --------------------------------------------------------------------------
# 邮件
# --------------------------------------------------------------------------

def price_str(p):
    if p is None:
        return "-"
    if p >= 1000:
        return "%.1f" % p
    if p >= 100:
        return "%.2f" % p
    if p >= 1:
        return "%.3f" % p
    return "%.4f" % p


def build_html(events, now_bj, watched, checked):
    ups = sorted([e for e in events if e.get("direction") == "up"],
                 key=lambda e: -(e.get("change_pct") or 0))
    downs = sorted([e for e in events if e.get("direction") == "down"],
                   key=lambda e: e.get("change_pct") or 0)
    amps = [e for e in events if e.get("direction") not in ("up", "down")]

    red = "#d93025"
    green = "#188038"
    gray = "#5f6368"

    def row(e, color):
        sym = e["symbol"]
        name = e["name"]
        grp = e["group"]
        chg = e["change_pct"]
        amp = e["amplitude_pct"]
        vol = e["volume"]
        liq = ""
        if vol is not None and vol < 1e6:
            liq = ' <span style="color:#b06000;font-size:12px;">⚠低流动性</span>'
        amp_txt = ("%.2f%%" % amp) if amp is not None else "-"
        chg_txt = ("%+.2f%%" % chg) if chg is not None else "-"
        return ('<tr>'
                '<td style="padding:6px 10px;border-bottom:1px solid #eee;">%s'
                '<span style="color:#999;font-size:12px;"> %s · %s</span></td>'
                '<td style="padding:6px 10px;border-bottom:1px solid #eee;text-align:right;">%s</td>'
                '<td style="padding:6px 10px;border-bottom:1px solid #eee;text-align:right;color:%s;font-weight:600;">%s</td>'
                '<td style="padding:6px 10px;border-bottom:1px solid #eee;text-align:right;">%s</td>'
                '<td style="padding:6px 10px;border-bottom:1px solid #eee;text-align:right;color:#999;">%s%s</td>'
                '</tr>') % (name, grp, sym, price_str(e["price"]), color, chg_txt, amp_txt, fmt_volume(vol), liq)

    def block(title, arr, color):
        if not arr:
            return ""
        rows = "".join(row(e, color) for e in arr)
        return ('<h3 style="margin:18px 0 6px;color:%s;font-size:15px;">%s（%d）</h3>'
                '<table style="border-collapse:collapse;width:100%%;font-size:13px;">'
                '<tr style="color:#999;font-size:12px;">'
                '<th style="text-align:left;padding:4px 10px;border-bottom:1px solid #ccc;">品种</th>'
                '<th style="text-align:right;padding:4px 10px;border-bottom:1px solid #ccc;">现价</th>'
                '<th style="text-align:right;padding:4px 10px;border-bottom:1px solid #ccc;">24h涨跌</th>'
                '<th style="text-align:right;padding:4px 10px;border-bottom:1px solid #ccc;">1h振幅</th>'
                '<th style="text-align:right;padding:4px 10px;border-bottom:1px solid #ccc;">成交额</th>'
                '</tr>%s</table>') % (color, title, len(arr), rows)

    body = (
        '<div style="font-family:Segoe UI,Microsoft YaHei,Arial,sans-serif;max-width:640px;margin:0 auto;color:#222;">'
        '<h2 style="margin:0 0 4px;font-size:18px;">📊 自选监控 · 28 品种异动提醒</h2>'
        '<div style="color:%s;font-size:12px;margin-bottom:12px;">北京时间 %s · 监控 %d 个 · 有行情 %d 个</div>'
        % (gray, now_bj.strftime("%Y-%m-%d %H:%M:%S"), watched, checked)
    )

    if events:
        body += block("🔴 上涨", ups, red)
        body += block("🟢 下跌", downs, green)
        body += block("🟡 大幅震荡（仅振幅触发）", amps, gray)
    else:
        body += '<div style="color:%s;padding:20px 0;">本轮无品种触发阈值。</div>' % gray

    body += (
        '<div style="margin-top:18px;padding-top:10px;border-top:1px solid #eee;color:#999;font-size:11px;line-height:1.6;">'
        '触发规则：24h 涨跌幅 或 最近1小时振幅 超过各自阈值（见 watchlist_config.json）。<br>'
        '数据源：Gate.io USDT 永续合约（24/7）。⚠低流动性 = 24h 成交额 &lt; 100 万 U，下单注意滑点。<br>'
        '本邮件由 GitHub Actions 自动发送，请勿直接回复。'
        '</div></div>'
    )
    return body


def send_email(cfg, subject, html):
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

    msg = MIMEText(html, "html", "utf-8")
    msg["Subject"] = Header(subject, "utf-8")
    msg["From"] = user
    msg["To"] = ", ".join(to_list)

    ctx = ssl.create_default_context()
    with smtplib.SMTP_SSL(host, port, context=ctx, timeout=30) as server:
        server.login(user, password)
        server.sendmail(user, to_list, msg.as_string())
    print("[邮件] 已发送 -> %s" % ", ".join(to_list))
    return True


# --------------------------------------------------------------------------
# 核心流程
# --------------------------------------------------------------------------

def collect(cfg, verbose=False):
    items = cfg.get("symbols", [])
    try:
        tickers = fetch_tickers()
    except (URLError, HTTPError, OSError, ValueError) as e:
        print("[错误] 获取 Gate 行情失败：%s" % str(e)[:120])
        raise

    events = []
    rows = []      # (item, tk, ev, amp_1h)
    missing = []

    # 并行拉 1 小时振幅
    contracts = [item["symbol"] for item in items]
    with ThreadPoolExecutor(max_workers=10) as ex:
        amps = list(ex.map(fetch_1h_amp, contracts))
    amp_map = dict(zip(contracts, amps))

    for item in items:
        tk = tickers.get(item["symbol"])
        amp_1h = amp_map.get(item["symbol"])
        if not tk:
            missing.append(item["symbol"])
            continue
        ev = evaluate(item, tk, amp_1h)
        rows.append((item, tk, ev, amp_1h))
        if ev:
            events.append(ev)
        elif verbose:
            print("  [静默] %-14s %-6s 现价=%s 24h=%+.2f%%" % (
                item["symbol"], item.get("name", ""),
                price_str(fnum(tk.get("last"))), fnum(tk.get("change_percentage")) or 0))
    return items, events, rows, missing, tickers


def run_monitor():
    cfg = load_config()
    now_bj = datetime.now(BJ_TZ)
    items, events, rows, missing, _ = collect(cfg)
    checked = len(rows)

    print("== 自选监控运行 @ %s == 品种 %d 个，有行情 %d 个，触发 %d 个 =="
          % (now_bj.strftime("%Y-%m-%d %H:%M:%S"), len(items), checked, len(events)))
    if missing:
        print("[提示] 无行情：%s" % " ".join(missing))

    if events:
        subject = "【自选监控】%d 个品种异动（%s）" % (len(events), now_bj.strftime("%m-%d %H:%M"))
        send_email(cfg, subject, build_html(events, now_bj, len(items), checked))
    else:
        print("本轮无品种触发阈值，不发送邮件。")


def run_check():
    cfg = load_config()
    now_bj = datetime.now(BJ_TZ)
    items, events, rows, missing, _ = collect(cfg, verbose=False)

    print("== 自检 @ %s == 品种 %d 个，有行情 %d 个 =="
          % (now_bj.strftime("%Y-%m-%d %H:%M:%S"), len(items), len(rows)))
    if missing:
        print("[提示] 无行情：%s" % " ".join(missing))

    rows.sort(key=lambda r: abs((r[2]["change_pct"] if r[2] else fnum(r[1].get("change_percentage"))) or 0), reverse=True)
    print("%-16s%-12s%-10s%-10s%-10s%-10s%-12s" % ("合约", "名称", "现价", "24h涨跌", "1h振幅", "阈值涨跌", "成交额"))
    for item, tk, ev, amp_1h in rows:
        last = fnum(tk.get("last"))
        chg = fnum(tk.get("change_percentage"))
        amp = amp_1h
        hit = "★" if ev else ""
        print("%-16s%-12s%-10s%-9s%-9s%-9s%-11s%s" % (
            item["symbol"], item.get("name", ""),
            price_str(last),
            ("%+.2f%%" % chg) if chg is not None else "-",
            ("%.2f%%" % amp) if amp is not None else "-",
            ("±%.1f%%" % item.get("change_pct", 0)),
            fmt_volume(fnum(tk.get("volume_24h_quote"))), hit))
    print("== 触发阈值的有 %d 个（★标记）==" % len(events))


def run_test():
    cfg = load_config()
    now_bj = datetime.now(BJ_TZ)
    items, events, rows, missing, _ = collect(cfg)

    print("== 测试邮件 @ %s == 品种 %d 个，有行情 %d 个，当前触发 %d 个 =="
          % (now_bj.strftime("%Y-%m-%d %H:%M:%S"), len(items), len(rows), len(events)))
    if missing:
        print("[提示] 无行情：%s" % " ".join(missing))

    # 测试邮件：若超阈值，用真实事件；否则列出波动最大的 10 个样本说明链路
    test_events = list(events)
    if not test_events:
        rows.sort(key=lambda r: abs(fnum(r[1].get("change_percentage")) or 0), reverse=True)
        for item, tk, _, amp_1h in rows[:10]:
            chg = fnum(tk.get("change_percentage"))
            amp = amp_1h
            test_events.append({
                "symbol": item["symbol"], "name": item.get("name", ""), "group": item.get("group", ""),
                "price": fnum(tk.get("last")), "change_pct": chg, "amplitude_pct": amp,
                "volume": fnum(tk.get("volume_24h_quote")), "direction": "up" if chg >= 0 else "down", "amp_hit": False,
            })

    html = build_html(test_events, now_bj, len(items), len(rows))
    # 测试邮件标题固定带「测试」前缀，并额外说明
    test_note = '<div style="color:#b06000;font-size:13px;margin:8px 0;">【链路测试】收到此邮件 = 取价 + 发信已打通。下方为当前%s。</div>' % ("触发品种" if events else "波动最大的 10 个样本")
    html = html.replace('<div style="color:#5f6368;font-size:12px;margin-bottom:12px;">', test_note + '<div style="color:#5f6368;font-size:12px;margin-bottom:12px;">')
    sent = send_email(cfg, "【自选监控】链路测试（Gate 28品种）", html)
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
