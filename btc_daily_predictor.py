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

# 主流加密新闻 RSS 源（分段拼接防止超链接截断）
RSS_FEEDS = [
    ("CoinDesk", "https://" + "https://coindesk.com"),
    ("Cointelegraph", "https://" + "https://cointelegraph.com"),
    ("Decrypt", "https://" + "decrypt.co/feed")
]

# 新闻多空情绪词典（用于辅助量化新闻面情绪）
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

def get_monthly_btc_candles():
    """
    获取当前 UTC 月份的所有日线 K 线数据（UTC 00:00:00 开盘 -> UTC 23:59:59 收盘）
    内置 Coinbase 与 Kraken 双源自动切换，确保高可用
    """
    now_utc = datetime.now(timezone.utc)
    month_start = datetime(now_utc.year, now_utc.month, 1, 0, 0, 0, tzinfo=timezone.utc)
    start_ts = int(month_start.timestamp())

    # 源 1: Coinbase Exchange 公开日线接口 (granularity=86400 严格对应 UTC 00:00:00)
    try:
        cb_host = "https://" + "https://coinbase.com"
        cb_url = f"{cb_host}/products/BTC-USD/candles"
        params = {
            "start": month_start.isoformat(),
            "end": now_utc.isoformat(),
            "granularity": 86400
        }
        resp = requests.get(cb_url, params=params, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        data = resp.json()
        # Coinbase 返回格式: [time, low, high, open, close, volume]，按时间倒序排列
        if isinstance(data, list) and len(data) > 0:
            candles = []
            for row in sorted(data, key=lambda x: x[0]):
                dt = datetime.fromtimestamp(row[0], tz=timezone.utc)
                if dt.year == now_utc.year and dt.month == now_utc.month:
                    candles.append({
                        "date": dt.strftime("%Y-%m-%d"),
                        "open": float(row[3]),
                        "close": float(row[4])
                    })
            if candles:
                print("✅ 成功从 Coinbase 获取 UTC 日线 K 线数据。")
                return candles
    except Exception as e:
        print(f"⚠️ Coinbase 接口获取失败，切换备用源: {e}")

    # 源 2: Kraken 公开日线接口 (interval=1440 严格对应 UTC 00:00:00)
    try:
        kr_host = "https://" + "https://kraken.com"
        kr_url = f"{kr_host}/0/public/OHLC"
        resp = requests.get(kr_url, params={"pair": "XBTUSD", "interval": 1440, "since": start_ts}, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        res = resp.json().get("result", {})
        pair_key = [k for k in res.keys() if k != "last"][0]
        candles = []
        for row in res[pair_key]:
            dt = datetime.fromtimestamp(int(row[0]), tz=timezone.utc)
            if dt.year == now_utc.year and dt.month == now_utc.month:
                candles.append({
                    "date": dt.strftime("%Y-%m-%d"),
                    "open": float(row[1]),
                    "close": float(row[4])
                })
        if candles:
            print("✅ 成功从 Kraken 获取 UTC 日线 K 线数据。")
            return candles
    except Exception as e:
        print(f"❌ Kraken 备用接口也获取失败: {e}")

    return []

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

                # 过滤出与比特币/宏观核心相关的重磅新闻
                if not re.search(r"\b(bitcoin|btc|etf|fed|fomc|powell|microstrategy|strategy|crypto)\b", title, re.IGNORECASE):
                    continue

                norm_title = title.lower()
                if norm_title in seen_titles:
                    continue
                seen_titles.add(norm_title)

                # 计算单条新闻多空得分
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
    """
    结合【强制规则：月度一半涨一半跌】与【新闻面情绪】推演次日涨跌概率
    """
    target_half = total_days_in_month / 2.0
    elapsed_days = up_days + down_days
    remaining_days = max(1, total_days_in_month - elapsed_days)

    # 1. 强制规则基础概率（占 70% 核心权重）
    # 距离目标“一半天数”还缺多少天
    needed_up = max(0.0, target_half - up_days)
    needed_down = max(0.0, target_half - down_days)

    if (needed_up + needed_down) > 0:
        rule_up_prob = needed_up / (needed_up + needed_down)
    else:
        rule_up_prob = 0.50

    # 限制极端值，防止单边过于绝对，保留市场随机性区间 [20%, 80%]
    rule_up_prob = max(0.20, min(0.80, rule_up_prob))

    # 2. 新闻面情绪修正（占 30% 辅助权重，最高影响 ±15% 概率）
    raw_news_score = sum(item["score"] for item in news_items)
    # 将新闻净得分映射到 [-0.15, +0.15] 区间
    news_adjustment = max(-0.15, min(0.15, raw_news_score * 0.03))

    # 3. 合成最终次日上涨与下跌概率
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
    print(f"🚀 [{now_utc.strftime('%Y-%m-%d %H:%M:%S')} UTC] 开始执行 BTC 每日收盘统计与次日概率推演...")

    candles = get_monthly_btc_candles()
    if not candles:
        send_feishu_alert("⚠️ BTC 每日统计失败：未能获取到行情数据，请检查运行日志。")
        exit(1)

    # 统计本月每天的涨跌（严格遵守：开盘价 > 收盘价 -> 跌，否则 -> 涨）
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

    # 获取当前月份总天数（如 12 月为 31 天，理论目标涨跌各约 15.5 天）
    total_days_in_month = calendar.monthrange(now_utc.year, now_utc.month)[1]

    # 抓取全网 BTC 核心头条新闻
    news_items = fetch_top_btc_news(limit=5)

    # 计算次日涨跌概率
    up_prob, down_prob, rule_prob, news_adj, rem_days = calculate_next_day_probability(
        up_days, down_days, total_days_in_month, news_items
    )

    # 组装新闻摘要文本
    if news_items:
        news_lines = []
        for idx, item in enumerate(news_items, 1):
            news_lines.append(f"{idx}. [{item['tag']}] {item['title']} ({item['source']})")
        news_summary = "\n".join(news_lines)
    else:
        news_summary = "暂无最新重大头条新闻"

    # 组装最终推送报告
    report = (
        f"📊【BTC 每日 UTC 收盘复盘与次日概率推演】\n"
        f"📅 统计日期: {today_candle['date']} (UTC)\n"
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
