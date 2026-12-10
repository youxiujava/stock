import requests
import calendar
import os
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

# ================= 配置区 =================
WEBHOOK_URL = os.getenv("FEISHU_WEBHOOK", "")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
}

# 币安行情接口列表（优先使用无地区限制的币安官方公共数据节点，主站与美站作备用）
BINANCE_ENDPOINTS = [
    ("Binance Vision 公共行情节点", "https://" + "data-api.binance.vision" + "/api/v3/klines"),
    ("Binance 主站节点", "https://" + "https://binance.com" + "/api/v3/klines"),
    ("Binance US 备用节点", "https://" + "api.binance.us" + "/api/v3/klines")
]

# 主流加密新闻 RSS 源（分段拼接防止超链接截断）
RSS_FEEDS = [
    ("CoinDesk", "https://" + "https://coindesk.com"),
    ("Cointelegraph", "https://" + "https://cointelegraph.com"),
    ("Decrypt", "https://" + "decrypt.co/feed")
]

# 新闻多空情绪词典
BULLISH_WORDS = {
    "surge", "soar", "rally", "bull", "bullish", "etf inflow", "inflows", "buy",
    "accumulate", "adoption", "approve", "approval", "cut rates", "rate cut",
    "breakout", "record high", "ath", "institutional", "support", "gain", "rise"
}
BEARISH_WORDS = {
    "crash", "plunge", "drop", "fall", "bear", "bearish", "outflow", "outflows",
    "sell", "dump", "hack", "ban", "lawsuit", "sec", "rate hike", "hike rates",
    "inflation", "liquidation", "liquidations", "fear", "slump", "decline", "sink"
}
# ==========================================

def get_monthly_btc_candles_binance():
    """
    通过币安 1d 日线接口获取当月所有交易日数据（严格对应 UTC 00:00:00 开盘 -> UTC 23:59:59 收盘）
    """
    now_utc = datetime.now(timezone.utc)
    month_start = datetime(now_utc.year, now_utc.month, 1, 0, 0, 0, tzinfo=timezone.utc)
    start_ms = int(month_start.timestamp() * 1000)

    for source_name, url in BINANCE_ENDPOINTS:
        try:
            # Binance US 的交易对为 BTCUSD，主站与 Vision 为 BTCUSDT
            symbol = "BTCUSD" if "binance.us" in url else "BTCUSDT"
            params = {
                "symbol": symbol,
                "interval": "1d",
                "startTime": start_ms,
                "limit": 35
            }
            resp = requests.get(url, params=params, headers=HEADERS, timeout=15)
            resp.raise_for_status()
            data = resp.json()

            # 币安 K 线格式: [开盘时间ms, 开盘价, 最高价, 最低价, 收盘价, 成交量, 收盘时间ms, ...]
            if isinstance(data, list) and len(data) > 0:
                candles = []
                for row in data:
                    open_time_s = int(row[0]) / 1000
                    dt = datetime.fromtimestamp(open_time_s, tz=timezone.utc)
                    if dt.year == now_utc.year and dt.month == now_utc.month:
                        candles.append({
                            "date": dt.strftime("%Y-%m-%d"),
                            "open": float(row[1]),
                            "close": float(row[4])
                        })
                if candles:
                    print(f"✅ 成功从 {source_name} ({symbol}) 获取 {len(candles)} 天 UTC 日线数据！")
                    return candles, source_name
        except Exception as e:
            print(f"⚠️ {source_name} 获取失败 ({e})，尝试下一个节点...")

    return [], ""

def fetch_top_btc_news(limit=5):
    """抓取当前全网关于 BTC 最重要的新闻头条并计算情绪倾向分"""
    news_items = []
    seen_titles = set()

    for source_name, feed_url in RSS_FEEDS:
        try:
            resp = requests.get(feed_url, headers=HEADERS, timeout=12)
            resp.raise_for_status()
            root = ET.fromstring(resp.content)

            for item in root.findall(".//item"):
                title_el = item.find("title")
                link_el = item.find("link")
                if title_el is None or not title_el.text:
                    continue

                title = title_el.text.strip()
                link = link_el.text.strip() if (link_el is not None and link_el.text) else ""

                if not re.search(r"\b(bitcoin|btc|etf|fed|fomc|powell|microstrategy|strategy|crypto)\b", title, re.IGNORECASE):
                    continue

                norm_title = title.lower()
                if norm_title in seen_titles:
                    continue
                seen_titles.add(norm_title)

                score = 0
                for w in BULLISH_WORDS:
                    if w in norm_title:
                        score += 1
                for w in BEARISH_WORDS:
                    if w in norm_title:
                        score -= 1

                sentiment_tag = "🟢偏多" if score > 0 else ("🔴偏空" if score < 0 else "⚪中性")
                news_items.append({
                    "source": source_name,
                    "title": title,
                    "link": link,
                    "score": score,
                    "tag": sentiment_tag
                })

                if len(news_items) >= limit:
                    break
        except Exception as e:
            print(f"⚠️ 抓取 {source_name} RSS 失败: {e}")

        if len(news_items) >= limit:
            break

    return news_items

def calculate_next_day_probability(up_days, down_days, total_days_in_month, news_items):
    """结合【强制规则：月度一半涨一半跌】与【新闻面情绪】推演次日涨跌概率"""
    target_half = total_days_in_month / 2.0
    elapsed_days = up_days + down_days
    remaining_days = max(1, total_days_in_month - elapsed_days)

    needed_up = max(0.0, target_half - up_days)
    needed_down = max(0.0, target_half - down_days)

    if (needed_up + needed_down) > 0:
        rule_up_prob = needed_up / (needed_up + needed_down)
    else:
        rule_up_prob = 0.50

    rule_up_prob = max(0.20, min(0.80, rule_up_prob))

    raw_news_score = sum(item["score"] for item in news_items)
    news_adjustment = max(-0.15, min(0.15, raw_news_score * 0.03))

    final_up_prob = rule_up_prob + news_adjustment
    final_up_prob = round(max(0.10, min(0.90, final_up_prob)) * 100, 1)
    final_down_prob = round(100.0 - final_up_prob, 1)

    return final_up_prob, final_down_prob, round(rule_up_prob * 100, 1), round(news_adjustment * 100, 1), remaining_days

def send_feishu_alert(full_text):
    print(f"\n[准备推送飞书]\n{full_text}\n")
    if not WEBHOOK_URL:
        print("❌ 未检测到 FEISHU_WEBHOOK 环境变量，跳过推送！")
        return

    payload = {
        "msg_type": "text",
        "content": {
            "text": full_text
        }
    }
    try:
        resp = requests.post(
            WEBHOOK_URL,
            headers={"Content-Type": "application/json; charset=utf-8"},
            json=payload,
            timeout=10
        )
        res_json = resp.json()
        if res_json.get("code") == 0:
            print("✅ 飞书推送成功！")
        else:
            print(f"⚠️ 飞书返回异常: {res_json}")
    except Exception as e:
        print(f"❌ 飞书请求失败: {e}")

if __name__ == "__main__":
    now_utc = datetime.now(timezone.utc)
    print(f"🚀 [{now_utc.strftime('%Y-%m-%d %H:%M:%S')} UTC] 开始执行币安 BTC 每日收盘统计与次日概率推演...")

    candles, data_source = get_monthly_btc_candles_binance()
    if not candles:
        send_feishu_alert("⚠️ BTC 每日统计失败：所有币安行情节点均未获取到数据，请检查运行日志。")
        exit(1)

    up_days = 0
    down_days = 0
    for c in candles:
        if c["open"] > c["close"]:
            c["status"] = "跌 📉"
            down_days += 1
        else:
            c["status"] = "涨 📈"
            up_days += 1

    today_candle = candles[-1]
    pct_change = ((today_candle["close"] - today_candle["open"]) / today_candle["open"]) * 100
    total_days_in_month = calendar.monthrange(now_utc.year, now_utc.month)[1]

    news_items = fetch_top_btc_news(limit=5)
    up_prob, down_prob, rule_prob, news_adj, rem_days = calculate_next_day_probability(
        up_days, down_days, total_days_in_month, news_items
    )

    if news_items:
        news_lines = []
        for idx, item in enumerate(news_items, 1):
            news_lines.append(f"{idx}. [{item['tag']}] {item['title']} ({item['source']})")
        news_summary = "\n".join(news_lines)
    else:
        news_summary = "暂无最新重大头条新闻"

    report = (
        f"📊【BTC 每日 UTC 收盘复盘与次日概率推演】\n"
        f"📅 统计日期: {today_candle['date']} (UTC) | 数据源: {data_source}\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"1️⃣ 今日日线表现（判定规则：开盘 > 收盘为跌）\n"
        f"• UTC 00:00 开盘价: ${today_candle['open']:,.2f}\n"
        f"• UTC 23:59 收盘价: ${today_candle['close']:,.2f}\n"
        f"• 今日最终标记: 【{today_candle['status']}】 ({pct_change:+.2f}%)\n\n"
        f"2️⃣ 本月涨跌平衡统计（强制规则：月内半涨半跌）\n"
        f"• {now_utc.month}月总天数: {total_days_in_month} 天（基准目标: 涨/跌各约 {total_days_in_month/2:.1f} 天）\n"
        f"• 截至今日累计: 涨 {up_days} 天 | 跌 {down_days} 天（本月剩余 {rem_days} 天）\n\n"
        f"3️⃣ 当前 BTC 最重要头条新闻\n"
        f"{news_summary}\n\n"
        f"4️⃣ 明日（下一 UTC 交易日）涨跌概率预测\n"
        f"• 🟢 明日上涨概率: {up_prob}%\n"
        f"• 🔴 明日下跌概率: {down_prob}%\n"
        f"• 推演拆解: 月度均值回归基准占 {rule_prob}%，新闻面情绪修正 {news_adj:+.1f}%"
    )

    send_feishu_alert(report)
