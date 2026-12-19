"""
Feelex Comment Bot — GitHub Actions version
Đọc credentials từ environment variables
"""
import urllib.request, json, requests, time, logging, os
from datetime import datetime, timedelta, timezone
from pathlib import Path

# ── Credentials từ GitHub Secrets ────────────────────────────────
META_TOKEN  = os.environ["META_TOKEN"]
GEMINI_KEY  = os.environ["GEMINI_KEY"]
GRAPH       = "https://graph.facebook.com/v21.0"
GEMINI_MODELS = ["gemini-3.1-flash-lite-preview", "gemini-3-flash-preview"]

MAX_COMMENT_AGE = 8    # Chỉ lấy comment trong 8h (GitHub Actions chạy thường xuyên)
MAX_PER_RUN     = 100
REPLY_DELAY     = 1

FEELEX_PAGES = {
    "104914321487655":  "Feelex",
    "496070580265003":  "Feelex - Gel Bôi Trơn",
    "422533417617105":  "Feelex Deal",
    "209968022200397":  "Vũ Trụ Feelex",
    "1100231823178473": "Feelex Care",
    "1184971114689040": "Feelex Mall",
}

AD_ACCOUNTS = [
    "act_658366666864703","act_891293906362255","act_1146536700399523",
    "act_1781460429369340","act_2085447961915617","act_1076565497591718",
    "act_919965486473898","act_1492810688060066","act_561867043381903",
    "act_732170016395429","act_1296839122180077","act_866967695659929",
    "act_615573464829526","act_1020828833471231","act_652797334273625",
]

SYSTEM_PROMPT = """Bạn reply bình luận Facebook cho page Feelex (BCS, GEL bôi trơn, TPCN Hàu GP, Gối đa năng).

Quy tắc BẮT BUỘC:
- 1 câu hoàn chỉnh, tự nhiên — KHÔNG được viết câu dở dang hoặc thiếu ý
- KHÔNG dùng emoji
- Xưng hô: shop là "em", khách LUÔN LUÔN là "anh" — TUYỆT ĐỐI không dùng "anh/chị", "bạn", "mình", "shop"
- Hỏi giá/mua/đặt hàng/khuyến mãi/combo/deal → "Dạ anh inbox em để được tư vấn chi tiết nhé."
- Khen/review tốt → cảm ơn ngắn gọn chân thành
- Hỏi kỹ thuật/chất lượng → trả lời thẳng thắn, rõ ràng
- Đùa vui → reply hài hước nhẹ nhàng
- Spam/chỉ emoji/vô nghĩa/dưới 3 ký tự → SKIP
Chỉ trả nội dung reply, không giải thích gì thêm."""

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
log = logging.getLogger(__name__)

# ── Tracking: dùng file trong repo (commit lại sau mỗi run) ──────
REPLIED_FILE = Path("replied_comments.json")
def load_replied():
    if REPLIED_FILE.exists():
        return set(json.loads(REPLIED_FILE.read_text()).get("ids", []))
    return set()

def save_replied(ids):
    REPLIED_FILE.write_text(json.dumps({"ids": list(ids), "updated": datetime.now().isoformat()}, ensure_ascii=False))

# ── Gemini ────────────────────────────────────────────────────────
def gemini_reply(comment, post_ctx, page_name):
    prompt = f"Page: {page_name}\nPost: {post_ctx[:80]}\nBình luận: \"{comment}\"\nViết reply:"
    body = json.dumps({
        "contents": [{"parts": [{"text": SYSTEM_PROMPT + "\n\n" + prompt}]}],
        "generationConfig": {"maxOutputTokens": 80, "temperature": 0.9}
    }).encode()
    for model in GEMINI_MODELS:
        try:
            req = urllib.request.Request(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={GEMINI_KEY}",
                data=body, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read())["candidates"][0]["content"]["parts"][0]["text"].strip()
        except:
            continue
    return None

def post_reply(cid, text, ptoken):
    r = requests.post(f"{GRAPH}/{cid}/comments", data={"message": text, "access_token": ptoken}, timeout=15)
    return r.status_code == 200

# ── Main ──────────────────────────────────────────────────────────
def run():
    log.info(f"=== Bot bắt đầu {datetime.now().strftime('%H:%M %d/%m/%Y')} ===")
    replied = load_replied()
    total   = 0
    since   = int((datetime.now(timezone.utc) - timedelta(hours=MAX_COMMENT_AGE)).timestamp())

    # Page tokens
    page_tokens = {p["id"]: (p["name"], p["access_token"]) for p in
        requests.get(f"{GRAPH}/me/accounts",
            params={"fields": "id,name,access_token", "limit": 50, "access_token": META_TOKEN},
            timeout=15).json().get("data", [])}

    # Dark posts từ ads
    dark_story_ids = {}
    for act_id in AD_ACCOUNTS:
        try:
            for ad in requests.get(f"{GRAPH}/{act_id}/ads",
                params={"fields": "creative{object_story_id,effective_object_story_id}",
                        "effective_status": '["ACTIVE","PAUSED"]', "limit": 50, "access_token": META_TOKEN},
                timeout=15).json().get("data", []):
                cr = ad.get("creative", {})
                sid = cr.get("effective_object_story_id") or cr.get("object_story_id")
                if sid and "_" in sid:
                    dark_story_ids[sid] = sid.split("_")[0]
        except:
            continue
    log.info(f"Dark posts: {len(dark_story_ids)}")

    def get_all_comments(post_id, ptoken):
        cmts, url = [], f"{GRAPH}/{post_id}/comments"
        params = {"fields": "id,message,from", "limit": 100, "filter": "stream", "access_token": ptoken}
        while url and len(cmts) < 300:
            try:
                r = requests.get(url, params=params, timeout=15).json()
                cmts.extend(r.get("data", []))
                url = r.get("paging", {}).get("next"); params = {}
            except:
                break
        return cmts

    def process(post_id, post_msg, pname, ptoken):
        nonlocal total
        for c in get_all_comments(post_id, ptoken):
            if total >= MAX_PER_RUN: return
            cid = c["id"]; msg = c.get("message", "").strip()
            name = c.get("from", {}).get("name", "")
            if cid in replied or not msg or len(msg) < 3 or "feelex" in name.lower():
                continue
            reply = gemini_reply(msg, post_msg, pname)
            replied.add(cid)
            if not reply or reply == "SKIP":
                log.info(f"⏭ {pname} | \"{msg[:40]}\""); continue
            if post_reply(cid, reply, ptoken):
                total += 1
                log.info(f"✅ [{total}] {pname} | \"{msg[:40]}\" → \"{reply[:50]}\"")
            time.sleep(REPLY_DELAY)

    # Bài thường
    for pid, pname in FEELEX_PAGES.items():
        if pid not in page_tokens or total >= MAX_PER_RUN: continue
        _, ptoken = page_tokens[pid]
        posts = requests.get(f"{GRAPH}/{pid}/posts",
            params={"fields": "id,message", "limit": 15, "since": since, "access_token": ptoken},
            timeout=15).json().get("data", [])
        for post in posts:
            if total >= MAX_PER_RUN: break
            process(post["id"], post.get("message", ""), pname, ptoken)

    # Dark posts
    for sid, pid_owner in dark_story_ids.items():
        if total >= MAX_PER_RUN: break
        pt = page_tokens.get(pid_owner, (None, None))[1]
        if not pt: continue
        pname = FEELEX_PAGES.get(pid_owner, f"Page {pid_owner}")
        process(sid, "", pname, pt)

    save_replied(replied)
    log.info(f"=== Xong: {total} reply | Tracked: {len(replied):,} ===")

if __name__ == "__main__":
    for attempt in range(3):
        try:
            run(); break
        except Exception as e:
            log.error(f"Lỗi lần {attempt+1}: {e}")
            if attempt < 2: time.sleep(15)
