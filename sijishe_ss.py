import cloudscraper
import re
import time
from serverchan_sdk import sc_send
import html
import sys
import os
import json

# ================= 配置区域 =================
def load_accounts():
    raw = os.getenv("SIJISHE_ACCOUNTS_JSON", "").strip()
    if raw:
        return json.loads(raw)
    # 本地或定时任务也可改为直接填入，但切勿提交真实 Cookie 到公开仓库：
    # return [{"name": "account1", "cookies": {"dzddd0718a8dac_2132_saltkey": "...", "dzddd0718a8dac_2132_auth": "..."}}]
    return []


ACCOUNTS = load_accounts()

# Server酱配置
SEND_KEY = os.getenv("SERVERCHAN_SEND_KEY", "").strip()

USER_AGENT = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36'

BASE_URL = "https://sjs66.net"
FALLBACK_BASE_URLS = ["https://xsijishe.net"]
BASE_URLS = [BASE_URL, *FALLBACK_BASE_URLS]


def build_urls(base_url):
    base_url = base_url.rstrip("/")
    return (
        f"{base_url}/k_misign-sign.html",
        f"{base_url}/plugin.php?id=k_misign:sign&operation=qiandao",
        f"{base_url}/home.php?mod=spacecp&ac=credit&op=base",
    )
# ===========================================


def text_only(fragment):
    return html.unescape(re.sub(r"<[^>]+>", "", fragment)).strip()


def get_formhash(page):
    sign_form = re.search(r"<form[^>]*data-sign-form[^>]*>(.*?)</form>", page, re.I | re.S)
    if sign_form:
        match = re.search(
            r'<input[^>]+name=["\']formhash["\'][^>]+value=["\']([^"\']+)',
            sign_form.group(1),
            re.I,
        ) or re.search(
            r'<input[^>]+value=["\']([^"\']+)["\'][^>]+name=["\']formhash["\']',
            sign_form.group(1),
            re.I,
        )
        if match:
            return match.group(1)

    patterns = (
        r'<input[^>]+name=["\']formhash["\'][^>]+data-sign-token[^>]+value=["\']([^"\']+)',
        r'<input[^>]+data-sign-token[^>]+name=["\']formhash["\'][^>]+value=["\']([^"\']+)',
        r'<input[^>]+value=["\']([^"\']+)["\'][^>]+name=["\']formhash["\'][^>]+data-sign-token',
        r'<input[^>]+name=["\']formhash["\'][^>]+value=["\']([^"\']+)',
        r"formhash=([a-zA-Z0-9]+)",
    )
    for pattern in patterns:
        match = re.search(pattern, page, re.I)
        if match:
            return match.group(1)
    return None


def get_rank(page):
    old_match = re.search(r"您的签到排名[：:]?\s*(\d+)", page)
    if old_match:
        return old_match.group(1)

    # 新版未签到页面在 data-sign-result 上带有 hidden 属性（内含历史占位排名），必须排除
    done_tag = re.search(r'<[^>]*data-sign-state=["\']done["\'][^>]*>', page, re.I)
    if done_tag:
        m = re.search(r"今日第\s*(\d+)\s*名", done_tag.group(0))
        if m:
            return m.group(1)

    for m in re.finditer(r"<a([^>]*data-sign-result[^>]*)>(.*?)</a>", page, re.I | re.S):
        attrs, body = m.group(1), m.group(2)
        if re.search(r"\bhidden\b", attrs, re.I):
            continue
        rm = re.search(r"第\s*(\d+)\s*名", text_only(body))
        if rm:
            return rm.group(1)
    return None


def is_already_signed(page):
    if get_rank(page):
        return True
    if re.search(r'data-sign-state=["\']done["\']', page, re.I):
        return True
    return False


def get_username(page):
    patterns = (
        r'<strong[^>]*class=["\'][^"\']*\bvwmy\b[^"\']*["\'][^>]*>(.*?)</strong>',
        r'<a[^>]*class=["\'][^"\']*\bnexvwmy\b[^"\']*["\'][^>]*>(.*?)</a>',
        r'<div[^>]*class=["\'][^"\']*\bnexbd_welcome\b[^"\']*["\'][^>]*>(.*?)</div>',
    )
    for pattern in patterns:
        match = re.search(pattern, page, re.I | re.S)
        if match:
            name = text_only(match.group(1))
            if name and "游客" not in name:
                return name
    return None


def is_logged_in(page):
    if get_username(page) or "action=logout" in page:
        return True
    if "游客您好" in page or "您需要先登录" in page or "请先登录" in page:
        return False
    return None


def get_credit(page):
    match = re.search(r"<em>\s*积分\s*:\s*</em>\s*([\d,]+)", page, re.I)
    return match.group(1).replace(",", "") if match else None


def detect_cookie_prefix(response):
    set_cookie = response.headers.get("Set-Cookie", "")
    match = re.search(r"([A-Za-z0-9]+_\d+_)saltkey=", set_cookie)
    return match.group(1) if match else None


def parse_sign_response(payload):
    if not isinstance(payload, dict):
        return False, "签到失败 (返回格式异常)"
    code = payload.get("code")
    signed = payload.get("signed")
    message = str(payload.get("message") or "").strip()
    rank = payload.get("rank")
    lasted = payload.get("lasted")
    reward = payload.get("lastreward")
    if reward is None:
        reward = payload.get("reward")

    if signed is True and code in ("ok", "already"):
        details = []
        if isinstance(rank, int) and rank > 0:
            details.append(f"排名: {rank}")
        if isinstance(lasted, int) and lasted > 0:
            details.append(f"连续: {lasted}天")
        if code == "ok" and isinstance(reward, int) and reward > 0:
            details.append(f"+{reward}积分")
        prefix = "签到成功" if code == "ok" else "今日已签过"
        return True, f"{prefix} ({', '.join(details)})" if details else prefix

    reason = message or (f"code={code}" if code else "未知错误")
    return False, f"签到失败 (反馈: {reason})"


def assert_parsers():
    old_sample = '<strong class="vwmy">Alice</strong><em>积分: </em>94723'
    assert get_username(old_sample) == "Alice"
    assert get_credit(old_sample) == "94723"
    assert is_logged_in(old_sample) is True

    new_ready = (
        '<a class="nexvwmy" href="home.php?mod=space&uid=1"><span>Bob</span></a>'
        '<a class="xsj-sign-top" data-sign-state="ready" href="plugin.php?id=k_misign:sign">去签到</a>'
        '<form method="post" action="plugin.php?id=k_misign:sign&amp;operation=qiandao" data-sign-form="">'
        '<input type="hidden" name="formhash" value="7369caae"></form>'
        '<a data-sign-result="" hidden=""><span>今日已签 · 第 19418 名 · +308 积分</span></a>'
    )
    assert get_username(new_ready) == "Bob"
    assert is_logged_in(new_ready) is True
    assert get_rank(new_ready) is None
    assert is_already_signed(new_ready) is False
    assert get_formhash(new_ready) == "7369caae"

    new_done = (
        '<a class="nexvwmy" href="home.php?mod=space&uid=1"><span>Bob</span></a>'
        '<a class="xsj-sign-top" data-sign-state="done" title="今日第 13335 名，累计 352 天">已签</a>'
        '<a class="xsj-sign-cta" data-sign-result=""><span>今日已签 · 第 13335 名 · +255 积分</span></a>'
    )
    assert get_rank(new_done) == "13335"
    assert is_already_signed(new_done) is True

    new_done_no_title = (
        '<a class="xsj-sign-cta" data-sign-result=""><span>今日已签 · 第 88 名 · +10 积分</span></a>'
    )
    assert get_rank(new_done_no_title) == "88"

    assert is_logged_in('<div class="nexbd_welcome">游客您好</div>') is False
    assert is_logged_in("<div>提示信息：您需要先登录</div>") is False
    assert get_rank("您的签到排名：34") == "34"

    ok, msg = parse_sign_response({"code": "ok", "signed": True, "rank": 13335, "lasted": 1, "lastreward": 255})
    assert ok is True and "签到成功" in msg and "排名: 13335" in msg and "+255积分" in msg
    ok, msg = parse_sign_response({"code": "already", "signed": True, "rank": 5, "lasted": 3})
    assert ok is True and "今日已签过" in msg
    ok, msg = parse_sign_response({"code": "denied", "signed": False, "message": "请求无效或无签到权限，请刷新后重试"})
    assert ok is False and "签到失败" in msg


def run_sign_all(no_push=False):
    if not ACCOUNTS:
        raise SystemExit("请先在 ACCOUNTS 中填入账号 Cookie。")
    if not SEND_KEY and not no_push:
        raise SystemExit("请设置 SERVERCHAN_SEND_KEY。")

    scraper = cloudscraper.create_scraper(
        browser={"browser": "chrome", "platform": "windows", "desktop": True}
    )
    results = []
    any_failed = False

    for acc in ACCOUNTS:
        label = acc.get("name", "未知账号")
        status = ""
        credit = None
        success = False
        print(f"\n[*] 正在处理 {label}...")

        scraper.cookies.clear()
        scraper.cookies.update(acc["cookies"])
        try:
            active_base = None
            sign_page = sign_api = credit_page = None
            headers = None
            response = None
            rank = None
            already_signed = False
            formhash = None
            logged_in = None
            last_error = ""

            for candidate_base in BASE_URLS:
                cand_sign_page, cand_sign_api, cand_credit_page = build_urls(candidate_base)
                cand_headers = {
                    "User-Agent": USER_AGENT,
                    "Referer": cand_sign_page,
                }
                try:
                    cand_res = scraper.get(cand_sign_page, headers=cand_headers, timeout=30)
                    if cand_res.status_code != 200:
                        last_error = f"访问失败(状态码:{cand_res.status_code}, 地址:{candidate_base})"
                        print(f"[!] {label} {last_error}，尝试下一个地址...")
                        continue

                    cand_logged_in = is_logged_in(cand_res.text)
                    if cand_logged_in is False:
                        prefix = detect_cookie_prefix(cand_res)
                        prefix_hint = f"，当前站点 Cookie 前缀: {prefix}" if prefix else ""
                        last_error = f"Cookie 已失效（游客态，地址:{candidate_base}{prefix_hint}）"
                        print(f"[!] {label} {last_error}")
                        active_base = candidate_base
                        response = cand_res
                        logged_in = False
                        break

                    cand_rank = get_rank(cand_res.text)
                    cand_signed = is_already_signed(cand_res.text)
                    cand_formhash = None if cand_signed else get_formhash(cand_res.text)
                    if not cand_signed and not cand_formhash:
                        final_url = getattr(cand_res, "url", cand_sign_page)
                        last_error = f"未能找到 formhash (地址:{candidate_base} -> {final_url}，Cookie 可能失效或页面异常)"
                        print(f"[!] {label} {last_error}，尝试下一个地址...")
                        continue

                    active_base = candidate_base
                    sign_page, sign_api, credit_page = cand_sign_page, cand_sign_api, cand_credit_page
                    headers = cand_headers
                    response = cand_res
                    rank = cand_rank
                    already_signed = cand_signed
                    formhash = cand_formhash
                    logged_in = cand_logged_in
                    break
                except Exception as exc:
                    last_error = f"访问出错({candidate_base}): {exc}"
                    print(f"[!] {label} {last_error}，尝试下一个地址...")

            if not active_base:
                status = last_error or "所有论坛地址均无法访问"
            elif logged_in is False:
                status = last_error
            else:
                print(f"[*] 使用地址: {active_base}")
                label = get_username(response.text) or label
                if already_signed:
                    success = True
                    status = f"今日已签过 (排名: {rank})" if rank else "今日已签过"
                else:
                    print(f"[+] {label} 获取 Formhash 成功，提交 POST 签到...")
                    time.sleep(2)
                    post_headers = {
                        "User-Agent": USER_AGENT,
                        "Referer": sign_page,
                        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                        "X-Requested-With": "XMLHttpRequest",
                    }
                    sign_res = scraper.post(
                        sign_api,
                        data={"formhash": formhash},
                        headers=post_headers,
                        timeout=30,
                    )
                    try:
                        payload = sign_res.json()
                    except ValueError:
                        payload = None

                    if payload is not None:
                        success, status = parse_sign_response(payload)
                    else:
                        time.sleep(1)
                        final_page = scraper.get(sign_page, headers=headers, timeout=30)
                        label = get_username(final_page.text) or label
                        final_rank = get_rank(final_page.text)
                        if is_already_signed(final_page.text):
                            success = True
                            status = f"签到成功 (排名: {final_rank})" if final_rank else "签到成功"
                        else:
                            status = f"签到失败 (HTTP {sign_res.status_code}，非 JSON 响应)"

                # 读取当前积分。
                credit_res = scraper.get(credit_page, headers=headers, timeout=30)
                if credit_res.status_code == 200:
                    if is_logged_in(credit_res.text) is False and not success:
                        status = f"{status}（积分页提示需先登录）"
                    credit = get_credit(credit_res.text)

            print(f"[{'√' if success else 'X'}] {label} {status}")
            print(f"    积分: {credit if credit else '未获取'}")
        except Exception as exc:
            status = f"运行出错: {exc}"
            print(f"[X] {label} {status}")

        if not success:
            any_failed = True
        result = f"用户名: {label}\n状态: {status}\n积分: {credit or '未获取'}"
        results.append(result)
        time.sleep(3)

    if no_push:
        print("\n[*] 已跳过 Server酱 推送 (--no-push)")
        return

    print("\n[*] 正在通过 Server酱 推送报告...")
    try:
        title = "论坛每日签到汇报" if not any_failed else "论坛每日签到汇报(有失败)"
        push_result = sc_send(SEND_KEY, title, "\n\n".join(results))
        print(f"[+] 推送结果: {push_result}")
    except Exception as exc:
        print(f"[X] 推送失败: {exc}")


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        assert_parsers()
        print("解析自检通过")
    else:
        run_sign_all(no_push=("--no-push" in sys.argv))
