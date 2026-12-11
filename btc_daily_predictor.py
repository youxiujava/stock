import requests
import calendar
import math
import csv
import os
from datetime import datetime, timezone, timedelta

# ================= 配置区 =================
WEBHOOK_URL = os.getenv("FEISHU_WEBHOOK", "")
BINANCE_API_KEY = os.getenv("BINANCE_API_KEY", "")
HISTORY_CSV = "btc_prediction_history.csv"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
}

# 币安现货行情接口列表（纯字符串拆分拼接，防截断）
BINANCE_SPOT_ENDPOINTS = [
    ("Binance Vision 公共行情节点", "https://" + "data-api.binance" + ".vision/api/v3/klines"),
    ("Binance 主站节点", "https://" + "api.binance" + ".com/api/v3/klines"),
    ("Binance US 备用节点", "https://" + "api.binance" + ".us/api/v3/klines")
]

# MSTR 与 ASST 财库基准参数（锚定 2026 年 12 月最新 SEC 披露）
TREASURY_CONFIG = {
    "MSTR": {
        "name": "Strategy (MSTR)",
        "binance_perp": "MSTRUSDT",
        "btc_holdings": 853000.0,
        "shares_m": 434.28,
        "debt_pref_m": 18654.0,
        "cash_m": 4510.0
    },
    "ASST": {
        "name": "Strive (ASST)",
        "binance_perp": None,
        "btc_holdings": 44210.2,
        "shares_m": 127.85,
        "debt_pref_m": 1400.0,
        "cash_m": 498.17
    }
}
# ==========================================

def get_btc_klines_210d():
    """获取最近 210 天的币安日线 K 线数据"""
    for source_name, url in BINANCE_SPOT_ENDPOINTS:
        try:
            symbol = "BTCUSD" if "binance.us" in url else "BTCUSDT"
            params = {
                "symbol": symbol,
                "interval": "1d",
                "limit": 210
            }
            resp = requests.get(url, params=params, headers=HEADERS, timeout=15)
            resp.raise_for_status()
            data = resp.json()

            if isinstance(data, list) and len(data) >= 200:
                candles = []
                for row in data:
                    open_time_s = int(row[0]) / 1000
                    dt = datetime.fromtimestamp(open_time_s, tz=timezone.utc)
                    candles.append({
                        "dt": dt,
                        "date": dt.strftime("%Y-%m-%d"),
                        "day_str": dt.strftime("%d日"),
                        "open": float(row[1]),
                        "close": float(row[4])
                    })
                print(f"✅ 成功从 {source_name} ({symbol}) 获取 {len(candles)} 天日线数据！")
                return candles, source_name
        except Exception as e:
            print(f"⚠️ {source_name} 获取失败 ({e})，尝试下一个节点...")

    return [], ""

def get_stock_quote_binance_first(ticker, perp_symbol=None):
    """优先使用币安接口获取美股收盘价，失败自动切换备用源"""
    # 通道 1: 币安官方美股交易行情接口
    if BINANCE_API_KEY:
        try:
            bn_url = "https://" + "api.binance" + ".com/sapi/v1/equity/market/quote"
            eq_headers = {**HEADERS, "X-MBX-APIKEY": BINANCE_API_KEY}
            resp = requests.get(bn_url, params={"symbol": ticker}, headers=eq_headers, timeout=10)
            resp.raise_for_status()
            data = resp.json()
            if data and ("price" in data or "lastPrice" in data):
                last_price = float(data.get("lastPrice") or data.get("price"))
                prev_close = float(data.get("prevClosePrice") or last_price)
                pct_change = ((last_price - prev_close) / prev_close) * 100 if prev_close else 0.0
                trade_date = datetime.now(timezone.utc).strftime("%m-%d")
                return last_price, pct_change, trade_date, "币安美股接口"
        except Exception as e:
            print(f"⚠️ 币安美股接口获取 {ticker} 失败 ({e})，尝试币安合约接口...")

    # 通道 2: 币安 U 本位合约公开日线接口
    if perp_symbol:
        try:
            fapi_url = "https://" + "fapi.binance" + ".com/fapi/v1/klines"
            resp = requests.get(fapi_url, params={"symbol": perp_symbol, "interval": "1d", "limit": 3}, headers=HEADERS, timeout=10)
            resp.raise_for_status()
            rows = resp.json()
            if isinstance(rows, list) and len(rows) >= 2:
                last_price = float(rows[-1][4])
                prev_close = float(rows[-2][4])
                pct_change = ((last_price - prev_close) / prev_close) * 100 if prev_close else 0.0
                trade_date = datetime.fromtimestamp(int(rows[-1][0]) / 1000, tz=timezone.utc).strftime("%m-%d")
                return last_price, pct_change, trade_date, f"币安合约({perp_symbol})"
        except Exception as e:
            print(f"⚠️ 币安合约接口获取 {perp_symbol} 失败 ({e})，切换海外公共美股源...")

    # 通道 3: Yahoo Finance 备用源
    try:
        yf_url = "https://" + "query1.finance.yahoo" + f".com/v8/finance/chart/{ticker}"
        resp = requests.get(yf_url, params={"interval": "1d", "range": "5d"}, headers=HEADERS, timeout=12)
        resp.raise_for_status()
        res = resp.json()["chart"]["result"][0]
        meta = res["meta"]
        closes = [c for c in res["indicators"]["quote"][0]["close"] if c is not None]
        timestamps = res["timestamp"]

        last_price = float(closes[-1]) if closes else float(meta["regularMarketPrice"])
        prev_close = float(closes[-2]) if len(closes) >= 2 else float(meta.get("chartPreviousClose", last_price))
        pct_change = ((last_price - prev_close) / prev_close) * 100 if prev_close else 0.0
        trade_date = datetime.fromtimestamp(timestamps[-1], tz=timezone.utc).strftime("%m-%d")
        return last_price, pct_change, trade_date, "美股备用源"
    except Exception as e:
        print(f"⚠️ Yahoo 备用源获取 {ticker} 失败 ({e})，尝试 Stooq...")

    # 通道 4: Stooq 备用源
    try:
        stooq_url = "https://" + "stooq" + ".com/q/d/l/"
        resp = requests.get(stooq_url, params={"s": f"{ticker.lower()}.us", "i": "d"}, headers=HEADERS, timeout=12)
        resp.raise_for_status()
        lines = [line.strip().split(",") for line in resp.text.strip().splitlines() if line.strip()]
        if len(lines) >= 3:
            last_price = float(lines[-1][4])
            prev_close = float(lines[-2][4])
            pct_change = ((last_price - prev_close) / prev_close) * 100
            trade_date = lines[-1][0][5:]
            return last_price, pct_change, trade_date, "Stooq备用源"
    except Exception as e:
        print(f"❌ 所有数据源获取 {ticker} 均失败: {e}")

    return None, 0.0, "", ""

def build_treasury_stocks_section(btc_price):
    """计算 MSTR 与 ASST 的收盘价、市值及双口径 mNAV 溢价率"""
    lines = []
    for ticker, cfg in TREASURY_CONFIG.items():
        price, pct, trade_date, quote_src = get_stock_quote_binance_first(ticker, cfg.get("binance_perp"))
        if price is None:
            lines.append(f"• {cfg['name']}: 行情接口暂时超时，未能获取收盘价")
            continue

        market_cap_m = price * cfg["shares_m"]
        btc_val_m = (cfg["btc_holdings"] * btc_price) / 1e6

        equity_mnav = market_cap_m / btc_val_m if btc_val_m > 0 else 0.0
        ev_m = market_cap_m + cfg["debt_pref_m"] - cfg["cash_m"]
        ev_mnav = ev_m / btc_val_m if btc_val_m > 0 else 0.0

        status_tag = "🟢折价区(<1x)" if equity_mnav < 1.0 else ("🟡温和溢价" if equity_mnav <= 1.5 else "🔴高溢价(警惕ATM)")
        lines.append(
            f"• {cfg['name']} ({trade_date} · {quote_src}): ${price:,.2f} ({pct:+.2f}%)\n"
            f"   └ 股权mNAV: {equity_mnav:.2f}x | 含债EV mNAV: {ev_mnav:.2f}x · {status_tag}"
        )
    return "\n".join(lines)

def calculate_ahr999(candles):
    """计算经典 Ahr999 囤币指标"""
    recent_200 = candles[-200:]
    current_price = recent_200[-1]["close"]

    log_sum = sum(math.log(c["close"]) for c in recent_200)
    cost_200d = math.exp(log_sum / 200.0)

    genesis_dt = datetime(2009, 1, 3, 0, 0, 0, tzinfo=timezone.utc)
    now_dt = recent_200[-1]["dt"]
    coin_age_days = (now_dt - genesis_dt).days
    exp_valuation = 10 ** (5.84 * math.log10(coin_age_days) - 17.01)

    ahr999_val = (current_price / cost_200d) * (current_price / exp_valuation)
    return round(ahr999_val, 3), round(cost_200d, 2), round(exp_valuation, 2)

def get_fear_and_greed_index(current_price, cost_200d):
    """获取加密市场恐慌与贪婪指数（0-100）"""
    try:
        fng_url = "https://" + "api.alternative" + ".me/fng/"
        resp = requests.get(fng_url, params={"limit": 1}, headers=HEADERS, timeout=10)
        resp.raise_for_status()
        item = resp.json()["data"][0]
        val = int(item["value"])
        classification = item["value_classification"]
        zh_map = {
            "Extreme Fear": "极度恐慌",
            "Fear": "恐慌",
            "Neutral": "中性",
            "Greed": "贪婪",
            "Extreme Greed": "极度贪婪"
        }
        return val, zh_map.get(classification, classification), "全网/机构情绪指数"
    except Exception as e:
        print(f"⚠️ 外部恐慌指数接口超时，启用本地乖离率模型计算: {e}")
        ratio = current_price / cost_200d
        est_val = int(max(5, min(95, 50 + (ratio - 1.0) * 100)))
        label = "极度恐慌" if est_val <= 25 else ("恐慌" if est_val <= 45 else ("中性" if est_val <= 55 else "贪婪"))
        return est_val, label, "本地乖离率推演"

def get_strategy_conclusion(ahr999_val, fng_val):
    """综合 Ahr999 与恐慌指数给出【抄底 / 定投 / 观望】明确结论"""
    if ahr999_val < 0.45:
        if fng_val <= 25:
            return "🔥【强烈建议：分批抄底】", "Ahr999 已跌破 0.45 抄底线，且市场处于极度恐慌（机构与散户踩踏出清），历史赔率极高。"
        else:
            return "🟢【建议：进入抄底区间】", "Ahr999 低于 0.45 抄底红线，价格已低于 200 日定投成本与长期增长估值，适合分批建仓。"
    elif ahr999_val <= 1.20:
        if fng_val <= 25:
            return "🟡【建议：加大定投力度】", "Ahr999 处于 0.45–1.2 定投区间，叠加市场极度恐慌情绪，适合在常规定投基础上适当加倍吸筹。"
        else:
            return "🔵【建议：按计划常规定投】", "Ahr999 位于 0.45–1.2 合理定投带，情绪平稳，维持固定周期定投即可。"
    else:
        return "⚪【建议：暂停定投 / 观望】", "Ahr999 高于 1.20，当前价格偏离长期均线较远，不建议追高，耐心等待回调。"

def calculate_next_day_probability(up_days, down_days, total_days_in_month):
    """基于【强制规则：月度一半涨一半跌】推演次日涨跌概率"""
    target_half = total_days_in_month / 2.0
    elapsed_days = up_days + down_days
    remaining_days = max(1, total_days_in_month - elapsed_days)

    needed_up = max(0.0, target_half - up_days)
    needed_down = max(0.0, target_half - down_days)

    if (needed_up + needed_down) > 0:
        rule_up_prob = needed_up / (needed_up + needed_down)
    else:
        rule_up_prob = 0.50

