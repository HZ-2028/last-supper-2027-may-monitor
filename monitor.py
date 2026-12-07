import asyncio
import json
import os
import re

import requests
from playwright.async_api import async_playwright

SENDKEY = os.environ["SERVERCHAN_SENDKEY"]
TARGET_DATE = "2026-12-09"  # 目标日期，用于日志和推送标题
STATE_FILE = "last_state.json"

# Vivaticket 日历页面的目标 URL
# 如果直接打开根域名不行，脚本会等待页面上的“日历”组件加载
URL = "https://cenacolovinciano.vivaticket.it/"


async def check_availability() -> bool:
    """
    加载页面，判断目标日期是否处于“可预订”状态。
    返回 True 表示检测到可用，False 表示不可用或页面还没加载出目标月份。
    出现异常时向外抛出，由 main 处理，不在这里吞掉。
    """
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page()

        # 用更宽松的等待策略，避免 Cloudflare 或慢加载导致直接超时
        await page.goto(URL, wait_until="domcontentloaded", timeout=60000)

        # 等待日历区域出现。Vivaticket 的日历通常带有 “calendar” 相关的
        # class 或 aria-label，这里用组合选择器兜底。
        try:
            await page.wait_for_selector(
                "div[class*='calendar'], [aria-label*='calendar' i], table",
                timeout=45000,
            )
        except Exception:
            # 如果日历没加载出来，说明页面可能被拦截或结构变化，
            # 视为“本次无法判断”，返回 False，但不推送噪音。
            await browser.close()
            return False

        # 策略一：尝试定位带有目标日期的元素
        # 日期可能以 data-date、aria-label、title 或文本形式出现
        candidates = [
            f'[data-date="{TARGET_DATE}"]',
            f'[aria-label*="{TARGET_DATE}"]',
            f'[title*="{TARGET_DATE}"]',
        ]

        target_element = None
        for selector in candidates:
            locator = page.locator(selector).first
            if await locator.count() > 0:
                target_element = locator
                break

        # 策略二：如果以上选择器都没命中，用文本方式查找目标日期
        # 页面上的日期可能显示为 “07/05/2027” 或 “7 May 2027” 等
        if target_element is None:
            # 依次尝试几种常见的日期格式
            for text_pattern in [
                "07/05/2027",
                "7/5/2027",
                "2027-05-07",
                "May 7, 2027",
                "7 May 2027",
            ]:
                locator = page.get_by_text(text_pattern, exact=False).first
                if await locator.count() > 0:
                    target_element = locator
                    break

        if target_element is None:
            # 目标日期尚未出现在日历上（票还没放到那个月），
            # 这在放票之前是完全正常的，返回 False。
            await browser.close()
            return False

        # 判断目标元素是否“可用”
        # Vivaticket 通常用 class 或 aria-disabled 表示禁用/售罄
        class_attr = (await target_element.get_attribute("class")) or ""
        aria_disabled = (await target_element.get_attribute("aria-disabled")) or ""
        style_attr = (await target_element.get_attribute("style")) or ""

        # 如果元素带有 disabled / sold-out / unavailable 类名，视为不可用
        negative_keywords = [
            "disabled", "sold", "unavailable", "no-availability",
            "grey", "gray", "inactive",
        ]
        class_lower = class_attr.lower()
        if any(kw in class_lower for kw in negative_keywords):
            await browser.close()
            return False

        if aria_disabled.lower() == "true":
            await browser.close()
            return False

        # 如果元素看起来是可点击的，且没有明确的禁用信号，视为可用
        is_clickable = await target_element.is_enabled()
        if is_clickable:
            await browser.close()
            return True

        # 兜底：如果以上都没命中，但元素确实存在于页面上且不是明显禁用，
        # 返回 True 让用户去人工确认，而不是漏报。
        await browser.close()
        return True


def load_last_state() -> dict:
    if os.path.exists(STATE_FILE):
        try:
            return json.load(open(STATE_FILE, encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_state(state: dict):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def push(title: str, desp: str):
    url = f"https://sctapi.ftqq.com/{SENDKEY}.send"
    resp = requests.post(
        url,
        data={"title": title, "desp": desp},
        timeout=15,
    )
    # 把返回结果打印到 Actions 日志里，方便排查“为什么没收到推送”
    print(f"ServerChan response: {resp.status_code} {resp.text[:300]}")


async def main():
    try:
        current = await check_availability()
    except Exception as e:
        # 检查失败（反爬波动、网络超时等）不推送，避免制造噪音
        print(f"[SKIP] check failed: {type(e).__name__}: {e}")
        return

    last = load_last_state()
    was_available = last.get(TARGET_DATE, False)

    print(f"[INFO] current={current}, last={was_available}")

    if current and not was_available:
        push(
            f"🎫 《最后的晚餐》{TARGET_DATE} 出现可预订状态",
            (
                f"目标日期：{TARGET_DATE}\n"
                f"购票页：{URL}\n\n"
                "⚠️ 票面记名，购买后不可退改。\n"
                "每人每年限购 5 张。\n"
                "收到通知后请尽快打开页面完成下单。"
            ),
        )
        print("[PUSH] sent availability alert.")

    # 每次运行都保存状态，确保跨次运行知道上次是否已经报过
    save_state({TARGET_DATE: current})


if __name__ == "__main__":
    asyncio.run(main())
