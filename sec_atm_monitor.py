import requests
import time
import json
import os
from datetime import datetime

# ================= 配置区 =================
HEADERS = {
    "User-Agent": "PersonalResearchTracker linghuadeya@gmail.com",
    "Accept-Encoding": "gzip, deflate",
    "Host": "data.sec.gov"
}

TARGETS = {
    "MSTR (Strategy)": "0001050446",
    "ASST (Strive)": "0001920406"
}

WATCH_FORMS = {"424B5", "S-3ASR", "S-3", "8-K"}

# 从 GitHub Secrets 环境变量中安全读取飞书 Webhook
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

def check_company(name, cik, seen_set, is_first_run):
    api_url = f"https://sec.gov{cik}.json"
    try:
        resp = requests.get(api_url, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        data = resp.json()

        recent = data["filings"]["recent"]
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

            # 首次初始化只记录历史基线，避免旧文件刷屏
            if is_first_run:
                continue

            if form in WATCH_FORMS:
                acc_no_hyphen = acc_num.replace("-", "")
                cik_int = str(int(cik))
                doc_url = f"https://sec.gov{cik_int}/{acc_no_hyphen}/{primary_doc}"

                priority = "🔴【最高级 ATM 增发预警】" if form in {"424B5", "S-3ASR"} else "🟡【SEC 重大事件 8-K】"
                title = f"{priority} {name} 提交了 {form}"
                msg = (
                    f"📅 提交日期: {filing_date}\n"
                    f"📝 文件说明: {description}\n"
                    f"⚠️ 交易提示: 若为 424B5/S-3ASR，代表新 ATM 增发额度已生效，投行随时可能在盘中出售股票。"
                )
                send_feishu_alert(title, msg, doc_url)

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

    if is_first_run:
        print("✅ 首次运行已完成历史基线同步！")
        send_feishu_alert(
            "✅ GitHub Actions SEC 监控雷达初始化成功",
            "监控标的: Strategy (MSTR) & Strive (ASST)\n监控表单: 424B5, S-3ASR, S-3, 8-K\n状态: 已同步历史记录，后续有新公告将自动推送。"
        )
    else:
        print("✅ 本轮扫描结束。")
