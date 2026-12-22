import requests
import time
import json
import os
import re
from datetime import datetime
from bs4 import BeautifulSoup

# ================= 配置区1 =================
HEADERS = {
    "User-Agent": "PersonalResearchTracker linghuadeya@gmail.com",
    "Accept-Encoding": "gzip, deflate"
}

TARGETS = {
    "MSTR (Strategy)": "0001050446",
    "ASST (Strive)": "0001920406"
}

WATCH_FORMS = {"424B5", "S-3ASR", "S-3", "8-K"}

# 从 GitHub Secrets 环境变量中读取飞书 Webhook
WEBHOOK_URL = os.getenv("FEISHU_WEBHOOK", "")
STATE_FILE = "seen_sec_filings.json"
# ==========================================

def load_seen():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                return set(json.load(f))
        except Exception as e:
            print(f"读取历史状态失败，将重新初始化: {e}")
    return set()

def save_seen(seen_set):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(sorted(list(seen_set)), f, indent=2)

def send_feishu_alert(title, message, doc_url=None):
    full_text = f"{title}\n{message}"
    if doc_url:
        full_text += f"\n📄 查看 SEC 原文: {doc_url}"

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

def parse_8k_details(doc_url):
    """抓取 8-K 正文并自动提取 ATM 增发股数、融资金额与买入 BTC 数量"""
    try:
        time.sleep(0.3)
        resp = requests.get(doc_url, headers=HEADERS, timeout=20)
        resp.raise_for_status()

        soup = BeautifulSoup(resp.text, "html.parser")
        text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))

        extracted = []

        # 1. 提取 ATM 卖出股数
        shares_patterns = [
            r"(?:sold|issued and sold)\s+(?:an aggregate of\s+)?([\d,]+)\s+(?:shares|Class A common stock|common stock)",
            r"([\d,]+)\s+(?:Class A\s+)?common\s+shares\s+(?:were\s+)?sold"
        ]
        for pat in shares_patterns:
            m = re.search(pat, text, re.IGNORECASE)
            if m:
                extracted.append(f"📉 ATM 增发股数: {m.group(1)} 股")
                break

        # 2. 提取 ATM 融资金额
        proceeds_patterns = [
            r"(?:aggregate\s+)?(?:net|gross)\s+proceeds\s+(?:to\s+the\s+Company\s+)?of\s+(?:approximately\s+)?(\$[\d,.]+\s*(?:million|billion)?)",
            r"for\s+(?:aggregate\s+)?(?:net|gross)\s+proceeds\s+of\s+(?:approximately\s+)?(\$[\d,.]+\s*(?:million|billion)?)"
        ]
        for pat in proceeds_patterns:
            m = re.search(pat, text, re.IGNORECASE)
            if m:
                extracted.append(f"💰 ATM 融资金额: {m.group(1)}")
                break

        # 3. 提取本期买入比特币数量及花费
        btc_buy_patterns = [
            r"acquired\s+(?:approximately\s+)?([\d,]+(?:\.\d+)?)\s+bitcoins?\s+for\s+(?:approximately\s+)?(\$[\d,.]+\s*(?:million|billion)?)",
            r"purchased\s+(?:approximately\s+)?([\d,]+(?:\.\d+)?)\s+bitcoins?"
        ]
        for pat in btc_buy_patterns:
            m = re.search(pat, text, re.IGNORECASE)
            if m:
                if len(m.groups()) >= 2 and m.group(2):
                    extracted.append(f"₿ 本期增持 BTC: {m.group(1)} 枚 (花费 {m.group(2)})")
                else:
                    extracted.append(f"₿ 本期增持 BTC: {m.group(1)} 枚")
                break

        # 4. 提取最新累计 BTC 总持仓
        total_btc_patterns = [
            r"held\s+(?:an aggregate of\s+)?(?:approximately\s+)?([\d,]+(?:\.\d+)?)\s+bitcoins?",
            r"aggregate\s+bitcoin\s+holdings\s+of\s+(?:approximately\s+)?([\d,]+(?:\.\d+)?)"
        ]
        for pat in total_btc_patterns:
            m = re.search(pat, text, re.IGNORECASE)
            if m:
                extracted.append(f"🏦 累计总持仓: {m.group(1)} 枚 BTC")
                break

        if extracted:
            return "\n".join(extracted)
        else:
            if "bitcoin" not in text.lower() and "at-the-market" not in text.lower():
                return "ℹ️ 正文未提及 BTC 购买或 ATM 增发（可能为常规公司治理/业务公告）"
            return "ℹ️ 检测到 BTC/ATM 相关词汇，但格式非标准，请点击下方链接查看原文明细。"

    except Exception as e:
        return f"⚠️ 自动解析 8-K 正文失败 ({e})，请点击原文链接查看。"

def check_company(name, cik, seen_set, is_first_run):
    # 采用分段拼接，防止网址在复制时被自动截断
    api_host = "https://" + "data.sec.gov"
    api_url = f"{api_host}/submissions/CIK{cik}.json"
    print(f"正在请求接口: {api_url}")

    try:
        resp = requests.get(api_url, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        data = resp.json()

        recent = data["filings"]["recent"]
        count = 0
        for i in range(min(15, len(recent["accessionNumber"]))):
            acc_num = recent["accessionNumber"][i]
            form = recent["form"][i]
            filing_date = recent["filingDate"][i]
            primary_doc = recent["primaryDocument"][i]
            description = recent["primaryDocDescription"][i] or "无额外描述"

            unique_id = f"{cik}_{acc_num}"
            if unique_id in seen_set:
                continue

            seen_set.add(unique_id)
            count += 1

            # 首次运行仅记录历史基线，不刷屏推送旧文件
            if is_first_run:
                continue

            if form in WATCH_FORMS:
                acc_no_hyphen = acc_num.replace("-", "")
                cik_int = str(int(cik))
                doc_host = "https://" + "www.sec.gov"
                doc_url = f"{doc_host}/Archives/edgar/data/{cik_int}/{acc_no_hyphen}/{primary_doc}"

                if form in {"424B5", "S-3ASR"}:
                    title = f"🔴【最高级 ATM 增发预警】{name} 提交了 {form}"
                    msg = (
                        f"📅 提交日期: {filing_date}\n"
                        f"📝 文件说明: {description}\n"
                        f"⚠️ 交易提示: 新 ATM 增发额度已生效，投行随时可能在盘中出售股票！"
                    )
                elif form == "8-K":
                    title = f"🟡【SEC 8-K 公告解析】{name}"
                    parsed_summary = parse_8k_details(doc_url)
                    msg = (
                        f"📅 提交日期: {filing_date}\n"
                        f"📝 文件说明: {description}\n"
                        f"📊 核心数据自动提取:\n{parsed_summary}"
                    )
                else:
                    title = f"🔵【SEC 公告】{name} 提交了 {form}"
                    msg = f"📅 提交日期: {filing_date}\n📝 文件说明: {description}"

                send_feishu_alert(title, msg, doc_url)

        print(f"✅ {name} 扫描成功，本轮新增记录 {count} 条。")

    except Exception as e:
        print(f"❌ 查询 {name} 出错: {e}")

if __name__ == "__main__":
    print(f"🚀 [{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')} UTC] 开始单次 SEC 扫描...")
    seen = load_seen()
    is_first_run = len(seen) == 0

    for company_name, company_cik in TARGETS.items():
        check_company(company_name, company_cik, seen, is_first_run)
        time.sleep(0.5)

    save_seen(seen)

    if is_first_run and len(seen) > 0:
        print(f"✅ 首次运行已完成历史基线同步（共记录 {len(seen)} 条历史文件）！")
        send_feishu_alert(
            "✅ GitHub Actions SEC 监控雷达（含 8-K 自动解析版）已启动",
            f"监控标的: Strategy (MSTR) & Strive (ASST)\n已成功同步 {len(seen)} 条历史公告记录，后续有新提交将立即解析并推送。"
        )
    elif len(seen) == 0:
        print("⚠️ 警告：未能获取到任何 SEC 数据，请检查上方打印的报错信息！")
    else:
        print(f"✅ 本轮扫描结束，当前累计已记录 {len(seen)} 条文件。")
