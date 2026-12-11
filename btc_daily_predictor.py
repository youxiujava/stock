import requests
import calendar
import math
import os
from datetime import datetime, timezone

# ================= 配置区 =================
WEBHOOK_URL = os.getenv("FEISHU_WEBHOOK", "")
MY_BTC_HOLDINGS = 2.39  # 你的个人 BTC 持仓数量
USD_TO_CNY = 7.25       # 固定人民币参考汇率

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
}

# 币安行情接口列表（分段拼接防止超链接截断）
BINANCE_ENDPOINTS = [
    ("Binance Vision 公共行情节点", "https://" + "data-api.binance" + ".vision/api/v3/klines"),
    ("Binance 主站节点", "https://" + "api.binance" + ".com/api/v3/klines"),
    ("Binance US 备用节点", "https://" + "api.binance" + ".us/api/v3/klines")
]
# ==========================================

def get_btc_klines_210d():
    """获取最近 210 天的币安日线 K 线数据（用于计算 200日定投成本 + 当月涨跌统计）"""
    for source_name, url in BINANCE_ENDPOINTS:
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

def calculate_fair_price(target_dt, current_price):
    """
    计算 BTC 公允价格模型
    公式: P = 10^-17 * D^5.8 (D = 2009-01-03 到目标日期的总天数)
    """
    genesis_dt = datetime(2009, 1, 3, 0, 0, 0, tzinfo=timezone.utc)
    days_d = (target_dt - genesis_dt).days
    fair_price = (10 ** -17) * (days_d ** 5.8)
    diff_pct = ((current_price - fair_price) / fair_price) * 100
    return round(fair_price, 2), days_d, round(diff_pct, 2)

def get_fear_and_greed_index(current_price, cost_200d):
    """获取加密市场恐慌与贪婪指数（0-100），失败时启用均线乖离率模型兜底"""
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
    """基于【强制规则：月度一半涨一半跌】纯数学均值回归推演次日涨跌概率"""
    target_half = total_days_in_month / 2.0
    elapsed_days = up_days + down_days
    remaining_days = max(1, total_days_in_month - elapsed_days)

    needed_up = max(0.0, target_half - up_days)
    needed_down = max(0.0, target_half - down_days)

    if (needed_up + needed_down) > 0:
        rule_up_prob = needed_up / (needed_up + needed_down)
    else:
        rule_up_prob = 0.50

    final_up_prob = round(max(0.15, min(0.85, rule_up_prob)) * 100, 1)
    final_down_prob = round(100.0 - final_up_prob, 1)

    return final_up_prob, final_down_prob, remaining_days

def format_daily_breakdown(month_candles):
    """将当月每天的涨跌格式化为紧凑易读的多行明细（每行 5 天）"""
    tags = []
    for c in month_candles:
        short_flag = "跌📉" if c["open"] > c["close"] else "涨📈"
        tags.append(f"{c['day_str']}{short_flag}")

    lines = []
    for i in range(0, len(tags), 5):
        lines.append("   └ " + " | ".join(tags[i:i+5]))
    return "\n".join(lines)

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
    print(f"🚀 [{now_utc.strftime('%Y-%m-%d %H:%M:%S')} UTC] 开始执行币安 BTC 每日收盘统计、估值与资产核算...")

    candles, data_source = get_btc_klines_210d()
    if not candles:
        send_feishu_alert("⚠️ BTC 每日统计失败：所有币安行情节点均未获取到数据，请检查运行日志。")
        exit(1)

    month_candles = [c for c in candles if c["dt"].year == now_utc.year and c["dt"].month == now_utc.month]
    up_days = 0
    down_days = 0
    for c in month_candles:
        if c["open"] > c["close"]:
            c["status"] = "跌 📉"
            down_days += 1
        else:
            c["status"] = "涨 📈"
            up_days += 1

    today_candle = month_candles[-1]
    pct_change = ((today_candle["close"] - today_candle["open"]) / today_candle["open"]) * 100
    total_days_in_month = calendar.monthrange(now_utc.year, now_utc.month)[1]

    daily_breakdown_text = format_daily_breakdown(month_candles)
    up_prob, down_prob, rem_days = calculate_next_day_probability(
        up_days, down_days, total_days_in_month
    )

    ahr999_val, cost_200d, exp_val = calculate_ahr999(candles)
    fng_val, fng_label, fng_src = get_fear_and_greed_index(today_candle["close"], cost_200d)
    action_title, action_desc = get_strategy_conclusion(ahr999_val, fng_val)

    fair_price, days_d, fair_diff_pct = calculate_fair_price(today_candle["dt"], today_candle["close"])
    fair_status = f"🟢低于公允价 {abs(fair_diff_pct):.2f}%（低估区）" if fair_diff_pct < 0 else f"🔴高于公允价 {fair_diff_pct:.2f}%（高估区）"

    # 按 7.25 固定汇率核算个人美元与人民币资产
    my_total_usd = MY_BTC_HOLDINGS * today_candle["close"]
    my_total_cny = my_total_usd * USD_TO_CNY

    my_daily_pnl_usd = MY_BTC_HOLDINGS * (today_candle["close"] - today_candle["open"])
    my_daily_pnl_cny = my_daily_pnl_usd * USD_TO_CNY

    my_fair_usd = MY_BTC_HOLDINGS * fair_price
    my_fair_cny = my_fair_usd * USD_TO_CNY

    report = (
        f"📊【BTC 每日 UTC 收盘复盘与定投抄底指南】\n"
        f"📅 统计日期: {today_candle['date']} (UTC) | 数据源: {data_source}\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"1️⃣ 今日日线表现（判定规则：开盘 > 收盘为跌）\n"
        f"• UTC 00:00 开盘价: ${today_candle['open']:,.2f}\n"
        f"• UTC 23:59 收盘价: ${today_candle['close']:,.2f}\n"
        f"• 今日最终标记: 【{today_candle['status']}】 ({pct_change:+.2f}%)\n\n"
        f"2️⃣ 本月涨跌平衡统计（强制规则：月内半涨半跌）\n"
        f"• {now_utc.month}月总天数: {total_days_in_month} 天（基准目标: 涨/跌各约 {total_days_in_month/2:.1f} 天）\n"
        f"• 截至今日累计: 涨 {up_days} 天 | 跌 {down_days} 天（本月剩余 {rem_days} 天）\n"
        f"• 当月逐日明细:\n{daily_breakdown_text}\n\n"
        f"3️⃣ 核心估值与市场恐慌指标\n"
        f"• 📐 Ahr999 指标: {ahr999_val}（<0.45抄底 | 0.45~1.2定投）\n"
        f"   └ 200日定投成本: ${cost_200d:,.2f} | 拟合估值: ${exp_val:,.2f}\n"
        f"• 😱 恐慌贪婪指数: {fng_val} / 100（{fng_label} · {fng_src}）\n"
        f"• 💡 综合操作结论: {action_title}\n"
        f"   └ {action_desc}\n\n"
        f"4️⃣ 明日（下一 UTC 交易日）涨跌概率预测\n"
        f"• 🟢 明日上涨概率: {up_prob}%\n"
        f"• 🔴 明日下跌概率: {down_prob}%\n\n"
        f"5️⃣ BTC 幂律公允价格模型（P = 10^-17 × D^5.8）\n"
        f"• ⏳ 创世至今总天数 (D): {days_d} 天（自 2009-01-03 起）\n"
        f"• ⚖️ 今日公允价格 (P): ${fair_price:,.2f}\n"
        f"• 📍 当前偏离度评估: {fair_status}\n\n"
        f"6️⃣ 我的持仓资产核算（{MY_BTC_HOLDINGS} BTC · 汇率 1 USD = {USD_TO_CNY} CNY）\n"
        f"• 💰 当前剩余总资产: ${my_total_usd:,.2f} ≈ ¥{my_total_cny:,.2f}\n"
        f"• 📈 今日资产浮动: ${my_daily_pnl_usd:+,.2f} ≈ ¥{my_daily_pnl_cny:+,.2f}\n"
        f"• 🎯 按今日公允价估值: ${my_fair_usd:,.2f} ≈ ¥{my_fair_cny:,.2f}"
    )

    send_feishu_alert(report)
