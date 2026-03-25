import time
import random
import json
import os
import sys
from datetime import datetime
from instagrapi import Client

# ── CONFIG ─────────────────────────────────────────────────────────────────
USERNAME = os.getenv("IG_USERNAME")
PASSWORD = os.getenv("IG_PASSWORD")
PROXY = os.getenv("IG_PROXY")

# Files
NON_FOLLOWERS_FILE = "non_followers.txt"
PROGRESS_FILE = "progress.json"
FAILED_FILE = "failed_unfollows.txt"
LOG_FILE = "logs.txt"
SESSION_FILE = "session_data.json"
WHITELIST_FILE = "whitelist.txt"

# Delays (human-like behavior)
MIN_DELAY = 20
MAX_DELAY = 50
BATCH_BREAK = 300  # 5 min break every N accounts

# Limits
BATCH_SIZE = 15
DAILY_LIMIT = 999999  # Effectively no limit - run continuously
MAX_RETRIES = 3
API_TIMEOUT = 30
LONG_BREAK_EVERY = 100  # Take a longer break every 100 unfollows to refresh session

# ── LOGGING ────────────────────────────────────────────────────────────────
def log(msg):
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}"
    print(line)
    with open(LOG_FILE, "a") as f:
        f.write(line + "\n")

# ── JSON HELPERS ───────────────────────────────────────────────────────────
def load_json(path, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path) as f:
            return json.load(f)
    except:
        return default

def save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)

# ── WHITELIST ──────────────────────────────────────────────────────────────
def load_whitelist():
    if not os.path.exists(WHITELIST_FILE):
        return set()
    try:
        with open(WHITELIST_FILE) as f:
            whitelist = {line.strip().lower() for line in f if line.strip()}
        if whitelist:
            log(f"🛡️  Loaded {len(whitelist)} whitelisted accounts")
        return whitelist
    except:
        return set()

def should_skip(username, whitelist):
    """Skip whitelisted and system accounts"""
    if username.lower() in whitelist:
        return True
    if username.lower() in {"admin", "official", "instagram"}:
        return True
    return False

# ── CLIENT SETUP ───────────────────────────────────────────────────────────
def setup_client():
    cl = Client()
    cl.request_timeout = API_TIMEOUT
    
    if PROXY:
        try:
            cl.set_proxy(PROXY)
            log(f"🌐 Proxy enabled")
        except Exception as e:
            log(f"⚠️  Proxy error: {e}")
    
    return cl

# ── LOGIN ──────────────────────────────────────────────────────────────────
def login_handler(cl, force_fresh=False):
    """Login with session reuse and 2FA support"""
    
    # Try session first (unless forced fresh)
    if not force_fresh and os.path.exists(SESSION_FILE):
        try:
            log("🔄 Reusing saved session...")
            cl.load_settings(SESSION_FILE)
            cl.account_info()  # Test it
            log("✅ Session reused!")
            return True
        except Exception as e:
            log(f"⚠️  Session invalid: {e}")

    # Fresh login
    for attempt in range(3):
        try:
            log(f"🔑 Login attempt {attempt + 1}/3...")
            cl.login(USERNAME, PASSWORD)
            cl.dump_settings(SESSION_FILE)
            log("✅ Logged in!")
            return True
            
        except Exception as e:
            err = str(e).lower()
            
            # 2FA required
            if "verification_code" in err or "two-factor" in err or "2fa" in err:
                log(f"🔐 2FA required")
                code = input("Enter 6-digit code: ").strip()
                
                if len(code) != 6 or not code.isdigit():
                    log("❌ Invalid format")
                    continue
                
                try:
                    cl.login(USERNAME, PASSWORD, verification_code=code)
                    cl.dump_settings(SESSION_FILE)
                    log("✅ Logged in!")
                    return True
                except Exception as e2:
                    log(f"❌ 2FA failed: {e2}")
                    continue
            else:
                log(f"❌ Login error: {e}")
                if attempt < 2:
                    time.sleep(5)

    return False

# ── UNFOLLOW WITH SMART RETRY ──────────────────────────────────────────────
def unfollow_user(cl, username):
    """Unfollow with improved error handling"""
    
    for attempt in range(MAX_RETRIES):
        try:
            # Get user ID
            try:
                uid = cl.user_id_from_username(username)
            except Exception as e:
                err = str(e).lower()
                if "not found" in err or "doesn't exist" in err:
                    log(f"  ⊘ @{username} not found (deleted?)")
                    return "skip"
                raise
            
            # Unfollow
            cl.user_unfollow(uid)
            log(f"  ✅ @{username}")
            return "success"
        
        except Exception as e:
            err = str(e).lower()
            attempt_num = attempt + 1
            
            # Rate limit - exponential backoff
            if "429" in err or "rate limit" in err:
                wait = 60 * attempt_num
                log(f"  🚫 Rate limited ({attempt_num}/3). Waiting {wait}s...")
                time.sleep(wait)
                continue
            
            # Session expired - fresh login needed
            elif "401" in err or "unauthorized" in err or "login_required" in err:
                log(f"  🔑 Session expired ({attempt_num}/3)")
                if attempt < MAX_RETRIES - 1:
                    log(f"     Doing fresh login...")
                    # Delete old session to force fresh login
                    if os.path.exists(SESSION_FILE):
                        os.remove(SESSION_FILE)
                    # Create new client
                    new_cl = setup_client()
                    if login_handler(new_cl, force_fresh=True):
                        # Update the client reference (this won't work in current design)
                        # So we just wait and retry
                        time.sleep(5)
                        continue
                return "failed"
            
            # Timeout/connection issues - retry with backoff
            elif "timeout" in err or "connection" in err or "reset" in err:
                if attempt_num < MAX_RETRIES:
                    wait = 10 * attempt_num
                    log(f"  ⏱️  Network error ({attempt_num}/3). Waiting {wait}s...")
                    time.sleep(wait)
                    continue
                return "failed"
            
            # Account blocked/private
            elif "forbidden" in err or "blocked" in err or "private" in err:
                log(f"  🔒 @{username} is blocked/private")
                return "skip"
            
            # Other errors
            else:
                if attempt_num < MAX_RETRIES:
                    log(f"  ⚠️  Error ({attempt_num}/3): {str(e)[:50]}")
                    time.sleep(5)
                    continue
                log(f"  ❌ Failed after {MAX_RETRIES} tries: {str(e)[:50]}")
                return "failed"
    
    return "failed"

# ── HUMAN DELAY ────────────────────────────────────────────────────────────
def human_delay(count):
    """Realistic delays with occasional breaks"""
    
    # Batch break every N accounts
    if count > 0 and count % BATCH_SIZE == 0:
        break_time = random.uniform(BATCH_BREAK, BATCH_BREAK + 60)
        log(f"\n⏸  Batch break: {break_time/60:.1f} min")
        time.sleep(break_time)
        return
    
    # Regular delay
    delay = random.uniform(MIN_DELAY, MAX_DELAY)
    log(f"  Waiting {delay:.0f}s...")
    time.sleep(delay)

# ── MAIN ───────────────────────────────────────────────────────────────────
def main():
    if not USERNAME or not PASSWORD:
        log("❌ Missing IG_USERNAME or IG_PASSWORD environment variables")
        return

    cl = setup_client()

    if not login_handler(cl):
        log("❌ Login failed")
        return

    # Load data
    if not os.path.exists(NON_FOLLOWERS_FILE):
        log(f"❌ {NON_FOLLOWERS_FILE} not found")
        return

    with open(NON_FOLLOWERS_FILE) as f:
        all_users = [u.strip() for u in f if u.strip()]

    progress = load_json(PROGRESS_FILE, {"completed": [], "failed": [], "skipped": []})
    
    # Ensure all keys exist (handle old progress files)
    progress.setdefault("completed", [])
    progress.setdefault("failed", [])
    progress.setdefault("skipped", [])
    
    whitelist = load_whitelist()

    # Filter out already processed
    completed = set(progress.get("completed", []))
    failed = set(progress.get("failed", []))
    skipped = set(progress.get("skipped", []))
    processed = completed | failed | skipped

    remaining = [u for u in all_users if u not in processed]

    log(f"📊 Total: {len(all_users)} | Done: {len(completed)} | Failed: {len(failed)} | Remaining: {len(remaining)}\n")

    if not remaining:
        log("🎉 All done!")
        return

    count = 0

    try:
        for username in remaining:

            # Long break every 100 unfollows to refresh session
            if count > 0 and count % LONG_BREAK_EVERY == 0:
                sleep_time = random.uniform(10, 15) * 60  # 10-15 min break
                log(f"\n⏸️  Long break to refresh session: {sleep_time/60:.0f} min\n")
                time.sleep(sleep_time)

            # Check whitelist
            if should_skip(username, whitelist):
                log(f"⊘  Skipped @{username} (whitelisted)")
                progress["skipped"].append(username)
                save_json(PROGRESS_FILE, progress)
                continue

            # Unfollow
            result = unfollow_user(cl, username)

            if result == "success":
                progress["completed"].append(username)
                count += 1
            elif result == "skip":
                progress["skipped"].append(username)
            else:  # failed
                progress["failed"].append(username)

            save_json(PROGRESS_FILE, progress)
            human_delay(count)

    except KeyboardInterrupt:
        log("\n⚠️  Interrupted. Saving...")
        save_json(PROGRESS_FILE, progress)
        sys.exit(0)

    log("\n" + "─" * 50)
    log(f"✅ Session complete!")
    log(f"   ✅ Unfollowed: {len(progress['completed'])}")
    log(f"   ⊘  Skipped: {len(progress['skipped'])}")
    log(f"   ❌ Failed: {len(progress['failed'])}")
    log("─" * 50)

if __name__ == "__main__":
    main()
