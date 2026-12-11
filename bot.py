#!/usr/bin/env python3
"""
MailVaulty Bot — Gmail seller with MANUAL admin approval
--------------------------------------------------------
Method: Binance Pay by UID (NO Binance Pay Merchant needed)
- Customer pays USDT via Binance Pay to your Binance UID (BINANCE_UID)
- Customer sends the Transaction number (TxID) + payment screenshot
- Bot forwards TxID + screenshot to the Admin, who taps Approve or Reject.
  Approve -> balance credited, buyer notified. Reject -> no credit,
  buyer notified. NO automatic check, NO Binance API call at all.
- Bot NEVER moves money, NEVER trades, NEVER withdraws.

Setup is in README.md (Bengali). Secrets live ONLY in .env — never in chat.
"""

import asyncio
import json
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

# httpx (python-telegram-bot) chokes on the runtime NO_PROXY list with [::1] entries,
# so narrow it to plain localhost before telegram/httpx is imported.
os.environ["NO_PROXY"] = "localhost,127.0.0.1"
os.environ["no_proxy"] = "localhost,127.0.0.1"
from dotenv import load_dotenv
from telegram import Update, ReplyKeyboardMarkup, KeyboardButton, InlineKeyboardMarkup, InlineKeyboardButton, MenuButtonWebApp, WebAppInfo
from telegram.ext import Application, CommandHandler, MessageHandler, CallbackQueryHandler, ContextTypes, filters

load_dotenv()

BASE_DIR = Path(__file__).parent
ORDERS_FILE = BASE_DIR / "orders.json"
GMAILS_FILE = BASE_DIR / os.getenv("GMAILS_FILE", "gmails.txt")
USED_GMAILS_FILE = BASE_DIR / "used_gmails.txt"

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
# Binance UID only — the bot shows it so buyers can pay. No Binance API
# key/secret is used any more: deposits are approved MANUALLY by the admin.
BINANCE_UID = os.getenv("BINANCE_UID", "")
PAYMENT_PAGE_URL = os.getenv("PAYMENT_PAGE_URL", "")
MINI_APP_URL = os.getenv("MINI_APP_URL", "https://muse.ai/s/mailvaulty-mini-app-xgi71xsxdxpxi2ixm/_CKIz3a4dwNGHN6PF854gkewOhXySQthb9_MIcEnZf0")
ADMIN_TELEGRAM_ID = os.getenv("ADMIN_TELEGRAM_ID", "").strip()
# How long a deposit request stays open for admin review (hours).
DEPOSIT_REVIEW_HOURS = 24
# How often the background sweeper expires old pending deposits (seconds).
SWEEP_SECONDS = 300

# ---------------------------------------------------------------- helpers

def load_orders() -> dict:
    if not ORDERS_FILE.exists():
        return {}
    try:
        return json.loads(ORDERS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


USERS_FILE = BASE_DIR / "users.json"

def load_users() -> dict:
    if not USERS_FILE.exists():
        return {}
    try:
        return json.loads(USERS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}

def save_users(users: dict) -> None:
    USERS_FILE.write_text(json.dumps(users, indent=2, ensure_ascii=False), encoding="utf-8")

def get_lang(user_id: int) -> str:
    return str(load_users().get(str(user_id), {}).get("lang", "en"))

def set_lang(user_id: int, lang: str) -> None:
    users = load_users()
    u = users.get(str(user_id), {})
    u["lang"] = lang
    users[str(user_id)] = u
    save_users(users)

def record_user(user) -> None:
    users = load_users()
    uid = str(user.id)
    if uid not in users:
        users[uid] = {"username": user.username or user.full_name, "first_seen": time.time(), "lang": "en"}
        save_users(users)

def save_orders(orders: dict) -> None:
    ORDERS_FILE.write_text(json.dumps(orders, indent=2, ensure_ascii=False), encoding="utf-8")


def is_admin(user_id: int) -> bool:
    return bool(ADMIN_TELEGRAM_ID) and str(user_id) == ADMIN_TELEGRAM_ID


def user_keyboard() -> ReplyKeyboardMarkup:
    prices = load_prices()
    return ReplyKeyboardMarkup([
        [KeyboardButton(f"🔐 2FA Gmail ${prices['2fa'].get('usd', 0)}"), KeyboardButton(f"📧 Normal Gmail ${prices['normal'].get('usd', 0)}")],
        [KeyboardButton("💰 Deposit"), KeyboardButton("💳 Balance")],
        [KeyboardButton("🛒 Buy Gmail"), KeyboardButton("📦 My Order")],
        [KeyboardButton("💰 Price"), KeyboardButton("❓ Help")],
    ], resize_keyboard=True)

def admin_keyboard() -> ReplyKeyboardMarkup:
    prices = load_prices()
    return ReplyKeyboardMarkup([
        [KeyboardButton(f"🔐 2FA Gmail ${prices['2fa'].get('usd', 0)}"), KeyboardButton(f"📧 Normal Gmail ${prices['normal'].get('usd', 0)}")],
        [KeyboardButton("💰 Deposit"), KeyboardButton("💳 Balance")],
        [KeyboardButton("🛒 Buy Gmail"), KeyboardButton("📦 My Order")],
        [KeyboardButton("📊 Stats"), KeyboardButton("👥 Users")],
        [KeyboardButton("📣 Broadcast"), KeyboardButton("📦 Gmails")],
        [KeyboardButton("🧾 Orders"), KeyboardButton("➕ Add Gmail")],
    ], resize_keyboard=True)

def keyboard_for(user_id: int) -> ReplyKeyboardMarkup:
    return admin_keyboard() if is_admin(user_id) else user_keyboard()

def pop_unused_gmail() -> str | None:
    """Take the first unused Gmail from gmails.txt, move it to used_gmails.txt."""
    if not GMAILS_FILE.exists():
        return None
    lines = [l.strip() for l in GMAILS_FILE.read_text(encoding="utf-8").splitlines() if l.strip()]
    if not lines:
        return None
    code = lines.pop(0)
    GMAILS_FILE.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    with USED_GMAILS_FILE.open("a", encoding="utf-8") as f:
        f.write(code + "\n")
    return code


def count_gmails() -> int:
    if not GMAILS_FILE.exists():
        return 0
    return len([l for l in GMAILS_FILE.read_text(encoding="utf-8").splitlines() if l.strip()])


count_codes = count_gmails

PRICES_FILE = BASE_DIR / "prices.json"
USDT_RATE_BDT = float(os.getenv("USDT_RATE_BDT", "121"))

def load_prices() -> dict:
    try:
        return json.loads(PRICES_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"2fa": {"bdt": 35, "label": "2FA Gmail"}, "normal": {"bdt": 27, "label": "Normal Gmail"}}

def save_prices(prices: dict) -> None:
    PRICES_FILE.write_text(json.dumps(prices, indent=2, ensure_ascii=False), encoding="utf-8")

BALANCES_FILE = BASE_DIR / "balances.json"
MIN_QTY = 100
# Deposit flow state (in-memory): user_id -> {"step": "amount"} or {"step": "proof", "order_id": ...}
DEPOSIT_STATE: dict = {}
PROOFS_DIR = BASE_DIR / "proofs"
PROOFS_DIR.mkdir(exist_ok=True)

def load_balances() -> dict:
    try:
        return json.loads(BALANCES_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}

def save_balances(b: dict) -> None:
    BALANCES_FILE.write_text(json.dumps(b, indent=2, ensure_ascii=False), encoding="utf-8")

def get_balance(user_id: int) -> float:
    b = load_balances().get(str(user_id), {})
    if "usd" in b:
        return float(b["usd"])
    return round(float(b.get("bdt", 0)) / USDT_RATE_BDT, 2)

def add_balance(user_id: int, usd: float) -> float:
    b = load_balances()
    cur = get_balance(user_id)
    b[str(user_id)] = {"usd": round(cur + usd, 2)}
    save_balances(b)
    return round(cur + usd, 2)

def usdt_for_bdt(bdt: int) -> float:
    return round(bdt / USDT_RATE_BDT, 2)

def gmail_file(product: str) -> Path:
    return BASE_DIR / ("gmails_2fa.txt" if product == "2fa" else "gmails.txt")

def used_gmail_file(product: str) -> Path:
    return BASE_DIR / ("used_gmails_2fa.txt" if product == "2fa" else "used_gmails.txt")

def pop_unused_gmail_product(product: str) -> str | None:
    f = gmail_file(product)
    if not f.exists():
        return None
    lines = [l.strip() for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]
    if not lines:
        return None
    item = lines.pop(0)
    f.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    with used_gmail_file(product).open("a", encoding="utf-8") as fh:
        fh.write(item + "\n")
    return item

STOCK_FILE = BASE_DIR / "stock.json"

def load_stock() -> dict:
    try:
        data = json.loads(STOCK_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}

def save_stock(stock: dict) -> None:
    STOCK_FILE.write_text(json.dumps(stock, indent=2, ensure_ascii=False), encoding="utf-8")

def set_manual_stock(product: str, n: int) -> None:
    stock = load_stock()
    stock[product] = int(n)
    save_stock(stock)

def dec_manual_stock(product: str, n: int) -> None:
    stock = load_stock()
    if product in stock:
        stock[product] = max(0, int(stock[product]) - int(n))
        save_stock(stock)

def count_gmails_product(product: str) -> int:
    # Admin নিজে যে স্টক সংখ্যা লিখে দেন, সেটাই স্টক — Gmail একটা একটা দিতে হয় না।
    stock = load_stock()
    if product in stock:
        return int(stock[product])
    f = gmail_file(product)
    if not f.exists():
        return 0
    return len([l for l in f.read_text(encoding="utf-8").splitlines() if l.strip()])

def order_status_label(order: dict) -> str:
    """User-facing status for an order: Pending / Accepted / Rejected."""
    st = order.get("status", "")
    if st == "pending":
        if order.get("kind") == "deposit":
            if order.get("submitted"):
                return "⏳ Pending — Admin চেক করছেন"
            return "⏳ Pending — TxID/স্ক্রিনশট পাঠান"
        return "⏳ Pending"
    if st in ("approved", "paid"):
        if order.get("kind") == "deposit":
            return "✅ Accepted — ব্যালেন্স যোগ হয়েছে"
        return "✅ Paid — Gmail পাঠানো হয়েছে"
    if st == "paid_no_code":
        return "✅ Paid — Gmail-এর জন্য Admin-এর অপেক্ষায়"
    if st == "rejected":
        return "❌ Rejected"
    if st == "expired":
        return "⌛ Expired"
    return st or "—"


def fmt_time(ts: float) -> str:
    # Asia/Dhaka is UTC+6
    dt = datetime.fromtimestamp(ts, tz=timezone.utc) + timedelta(hours=6)
    return dt.strftime("%d %b, %I:%M %p")


# ---------------------------------------------------------------- Manual admin approval
# No Binance API is called anywhere in this bot any more. A deposit is
# approved ONLY by the admin (Telegram ID in ADMIN_TELEGRAM_ID) tapping
# Approve — in the admin DM or from the Mini App Admin Panel. The buyer
# sends TxID + payment screenshot; the bot forwards both to the admin.


def _approval_keyboard(order_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Approve", callback_data="appr:" + order_id),
         InlineKeyboardButton("❌ Reject", callback_data="rej:" + order_id)],
    ])


def _approval_card(order: dict, order_id: str) -> str:
    NL = chr(10)
    return ("💰 Deposit approval request" + NL + NL
        + "Order: " + order_id + NL
        + "Buyer: " + str(order.get("username", order["user_id"])) + " (" + str(order["user_id"]) + ")" + NL
        + "Amount: " + str(order["amount"]) + " USDT" + NL
        + "TxID: " + str(order.get("txid", "—")) + NL
        + "Time: " + fmt_time(float(order.get("created_at", 0))) + NL + NL
        + "Screenshot নিচে দেওয়া আছে — দেখে Approve বা Reject চাপুন।")


async def submit_deposit_for_approval(app, order_id: str) -> str:
    """Send a pending deposit (TxID + screenshot both present) to the admin
    with Approve/Reject buttons. Returns 'submitted' | 'missing_txid' |
    'missing_photo' | 'done' | 'already'. Idempotent — never double-sends."""
    orders = load_orders()
    order = orders.get(order_id)
    if not order or order.get("kind") != "deposit":
        return "done"
    if order.get("status") != "pending":
        return "done"
    if not str(order.get("txid", "") or "").strip():
        return "missing_txid"
    if not order.get("proof_photo"):
        return "missing_photo"
    if order.get("submitted"):
        return "already"
    order["submitted"] = True
    order["submitted_at"] = time.time()
    save_orders(orders)
    NL = chr(10)
    buyer_id = order["user_id"]
    if ADMIN_TELEGRAM_ID:
        try:
            photo_path = Path(str(order["proof_photo"]))
            if photo_path.exists():
                with photo_path.open("rb") as fh:
                    await app.bot.send_photo(chat_id=int(ADMIN_TELEGRAM_ID), photo=fh, caption=_approval_card(order, order_id), reply_markup=_approval_keyboard(order_id))
            else:
                await app.bot.send_message(chat_id=int(ADMIN_TELEGRAM_ID), text=_approval_card(order, order_id) + NL + "⚠️ স্ক্রিনশট ফাইল পাওয়া যায়নি — TxID দিয়ে চেক করুন।", reply_markup=_approval_keyboard(order_id))
        except Exception as e:
            print(f"[approval] admin notify failed: {type(e).__name__}")
            order["submitted"] = False
            save_orders(orders)
            return "done"
    try:
        await app.bot.send_message(chat_id=buyer_id, text="📩 Request sent — Admin-এর কাছে পাঠানো হয়েছে।" + NL + NL + "Order: " + order_id + NL + "Amount: $" + str(order["amount"]) + NL + NL + "⏰ Admin সাধারণত ৩০ মিনিটের মধ্যে accept করেন — দেরি হলে একটু সময় লাগতে পারে।" + NL + "(Admin will usually accept within 30 minutes.)" + NL + NL + "স্ট্যাটাস দেখতে /myorder লিখুন।")
    except Exception:
        pass
    print(f"[approval] deposit {order_id} submitted for admin review (${order['amount']})")
    return "submitted"


async def approve_deposit_order(app, order_id: str) -> str:
    """Admin approved a deposit: credit balance, notify buyer. Idempotent.
    Returns 'approved' | 'done' (not pending any more) | 'missing'."""
    orders = load_orders()
    order = orders.get(order_id)
    if not order:
        return "missing"
    if order.get("kind") != "deposit" or order.get("status") != "pending":
        return "done"
    order["status"] = "approved"
    order["approved_at"] = time.time()
    save_orders(orders)
    new_bal = add_balance(order["user_id"], float(order["amount"]))
    try:
        await app.bot.send_message(chat_id=order["user_id"], text="✅ Deposit Approved!" + chr(10) + chr(10) + "💰 Balance added: $" + str(order["amount"]) + chr(10) + "Your total balance: $" + str(new_bal) + chr(10) + chr(10) + "এখন /buy দিয়ে Gmail কিনতে পারবেন।")
    except Exception:
        pass
    print(f"[approval] deposit {order_id} APPROVED by admin — ${order['amount']} credited to {order['user_id']}, new balance ${new_bal}")
    return "approved"


async def reject_deposit_order(app, order_id: str) -> str:
    """Admin rejected a deposit: NO credit, buyer notified. Idempotent.
    Returns 'rejected' | 'done' | 'missing'."""
    orders = load_orders()
    order = orders.get(order_id)
    if not order:
        return "missing"
    if order.get("kind") != "deposit" or order.get("status") != "pending":
        return "done"
    order["status"] = "rejected"
    order["rejected_at"] = time.time()
    save_orders(orders)
    try:
        await app.bot.send_message(chat_id=order["user_id"], text="❌ Deposit Rejected — Admin আপনার পেমেন্ট confirm করতে পারেননি।" + chr(10) + chr(10) + "Order: " + order_id + chr(10) + "Amount: $" + str(order["amount"]) + chr(10) + chr(10) + "TxID আর স্ক্রিনশট ঠিক আছে কি না দেখে আবার /deposit করুন, বা Admin-কে জানান।")
    except Exception:
        pass
    print(f"[approval] deposit {order_id} REJECTED by admin — no credit")
    return "rejected"


async def mark_paid(app, order_id: str, orders: dict, txid: str) -> None:
    """Mark a balance-buy order paid once only, deliver Gmail, notify buyer + admin.
    Deposits are NOT handled here — only approve_deposit_order credits a deposit."""
    order = orders[order_id]
    if order.get("status") == "paid":
        return
    order["status"] = "paid"
    order["txid"] = txid
    order["paid_at"] = time.time()
    save_orders(orders)

    buyer_id = order["user_id"]
    # Deposits are NEVER auto-credited here — only approve_deposit_order
    # (admin Approve) credits a deposit balance.
    code = pop_unused_gmail_product(order.get('product', 'normal'))
    if code:
        order["code"] = code
        save_orders(orders)
        # Bulk delivery: 100 Gmail in one file, private chat only (security/privacy)
        items = [code]
        for _ in range(MIN_QTY - 1):
            extra = pop_unused_gmail_product(order.get('product', 'normal'))
            if extra:
                items.append(extra)
        dec_manual_stock(order.get('product', 'normal'), len(items))
        fname = BASE_DIR / ("gmail_delivery_" + str(order.get('user_id')) + "_" + str(int(time.time())) + ".txt")
        fname.write_text(chr(10).join(items), encoding="utf-8")
        caption = "✅ Payment confirmed!" + chr(10) + chr(10) + "🎉 আপনার " + str(order.get('label', 'Gmail')) + " — মোট " + str(len(items)) + "টি" + chr(10) + "ফাইলে Gmail আর Password আছে (ফরম্যাট: email:password)।" + chr(10) + "🔒 শুধু আপনাকেই পাঠানো হয়েছে, পাওয়ার পর পাসওয়ার্ড বদলে নিন।"
        try:
            await app.bot.send_document(chat_id=buyer_id, document=open(fname, "rb"), filename="MailVaulty-Gmail.txt", caption=caption)
        except Exception:
            await app.bot.send_message(chat_id=buyer_id, text=caption + chr(10) + chr(10) + chr(10).join(items[:5]))
        try:
            fname.unlink()
        except Exception:
            pass
    else:
        order["status"] = "paid_no_code"
        save_orders(orders)
        await app.bot.send_message(
            chat_id=buyer_id,
            text="✅ Payment confirmed! কিন্তু এই Gmail শেষ হয়ে গেছে। Admin শীঘ্রই আপনাকে Gmail পাঠাবে।",
        )

    if ADMIN_TELEGRAM_ID:
        try:
            await app.bot.send_message(
                chat_id=int(ADMIN_TELEGRAM_ID),
                text=(
                    "💰 New paid order\n"
                    f"Order: {order_id}\n"
                    f"Buyer: {order.get('username', buyer_id)} ({buyer_id})\n"
                    f"Amount: {order['amount']} USDT\n"
                    f"TxID: {txid}\n"
                    f"Gmail sent: {code or 'NONE — gmails.txt খালি!'}"
                ),
            )
        except Exception:
            pass


async def sweeper(app) -> None:
    """Background loop: ONLY expires old pending deposit orders.
    No API calls, no auto-credit — deposits are approved by the admin only."""
    await asyncio.sleep(10)  # let bot start first
    while True:
        try:
            orders = load_orders()
            changed = False
            for o in orders.values():
                if o.get("status") == "pending" and o.get("kind") == "deposit" and time.time() >= o.get("expires_at", 0):
                    o["status"] = "expired"
                    changed = True
            if changed:
                save_orders(orders)
        except Exception as e:
            print(f"[sweeper] error: {type(e).__name__}")
        await asyncio.sleep(SWEEP_SECONDS)


async def post_init(app: Application) -> None:
    asyncio.create_task(sweeper(app))
    try:
        await app.bot.set_chat_menu_button(menu_button=MenuButtonWebApp(text="🛒 Open", web_app=WebAppInfo(url=MINI_APP_URL)))
    except Exception as e:
        print(f"[menu] set_chat_menu_button failed: {type(e).__name__}")
    from telegram import BotCommand
    try:
        await app.bot.set_my_commands([
            BotCommand("start", "শুরু করুন — মেনু দেখুন"),
            BotCommand("buy", "Gmail কিনুন — দাম বেছে নিন"),
            BotCommand("deposit", "Deposit balance (USD)"),
            BotCommand("language", "Choose language / ভাষা"),
            BotCommand("balance", "আমার ব্যালেন্স দেখুন"),
            BotCommand("buy2fa", "2FA Gmail কিনুন — $0.29"),
            BotCommand("buynormal", "Normal Gmail কিনুন — $0.22"),
            BotCommand("price", "Gmail-এর দাম দেখুন"),
            BotCommand("myorder", "আমার অর্ডার"),
            BotCommand("check", "TxID দিয়ে পেমেন্ট চেক"),
            BotCommand("cancel", "চলমান কাজ বাতিল করুন"),
            BotCommand("help", "সাহায্য — কিভাবে কিনবেন"),
            BotCommand("stats", "Admin: Stats"),
            BotCommand("users", "Admin: Users"),
            BotCommand("broadcast", "Admin: সবাইকে মেসেজ"),
            BotCommand("gmails", "Admin: Gmail স্টক"),
            BotCommand("addgmail", "Admin: Gmail যোগ করুন"),
            BotCommand("setstock", "Admin: স্টক সংখ্যা লিখুন"),
            BotCommand("setprice", "Admin: দাম বদলান"),
            BotCommand("orders", "Admin: অর্ডার দেখুন"),
        ])
    except Exception as e:
        print(f"[commands] setMyCommands failed: {type(e).__name__}")

# ---------------------------------------------------------------- Telegram commands

async def _web_reply_contact_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Mini App 'Contact Admin' — notify the admin and confirm to the user."""
    user = update.effective_user
    NL = chr(10)
    if ADMIN_TELEGRAM_ID:
        try:
            await context.bot.send_message(chat_id=int(ADMIN_TELEGRAM_ID), text="📩 Mini App থেকে যোগাযোগের অনুরোধ" + NL + "User: " + str(user.username or user.full_name) + " (" + str(user.id) + ")")
        except Exception:
            pass
    await update.message.reply_text("✅ Admin-কে জানানো হয়েছে — Admin শীঘ্রই আপনার সাথে যোগাযোগ করবেন।")


async def _handle_start_payload(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Deep-link fallback from the Mini App when opened outside Telegram:
    /start=buy_2fa_100, deposit_proof_20, balance, ... Returns True if handled."""
    user = update.effective_user
    NL = chr(10)
    payload = (context.args[0] if context.args else "").strip()
    if not payload:
        return False
    parts = payload.split("_")
    head = parts[0]
    if head == "buy" and len(parts) >= 2:
        product = parts[1]
        try:
            qty = int(parts[2]) if len(parts) >= 3 else MIN_QTY
        except ValueError:
            qty = MIN_QTY
        if product not in ("2fa", "normal"):
            return False
        if qty < MIN_QTY:
            await update.message.reply_text("⚠️ সর্বনিম্ন " + str(MIN_QTY) + "টি Gmail নিতে হবে।")
            return True
        await _buy_flow(user, product, update.message.reply_text, context.application, context.bot)
        return True
    if head == "deposit":
        amt = None
        if len(parts) >= 3 and parts[1] == "proof":
            try:
                amt = float(parts[2])
            except ValueError:
                amt = None
        elif len(parts) >= 2:
            try:
                amt = float(parts[1])
            except ValueError:
                amt = None
        context.args = [str(amt)] if amt else []
        await cmd_deposit(update, context)
        return True
    if head == "balance":
        await cmd_balance(update, context)
        return True
    if head == "myorder":
        await cmd_myorder(update, context)
        return True
    if head == "price":
        await cmd_price(update, context)
        return True
    if head == "check":
        await cmd_check(update, context)
        return True
    if head == "cancel":
        await cmd_cancel(update, context)
        return True
    if head == "stats":
        await cmd_stats(update, context)
        return True
    if head == "users":
        await cmd_users(update, context)
        return True
    if head == "orders":
        await cmd_orders(update, context)
        return True
    if head == "gmails":
        await cmd_gmails(update, context)
        return True
    if head == "addgmail":
        await update.message.reply_text("➕ Gmail যোগ করতে এই চ্যাটে .txt ফাইল পাঠান (প্রতি লাইনে email:password) — Caption-এ 2fa লিখলে 2FA Gmail-এ যাবে।" + NL + "অথবা লিখুন: /addgmail <email:password>")
        return True
    if head == "contact_admin":
        await _web_reply_contact_admin(update, context)
        return True
    if head in ("setprice", "setstock", "broadcast"):
        await update.message.reply_text("এই কাজটা অ্যাপের Admin Panel থেকে করুন, অথবা চ্যাটে কমান্ড দিয়ে।")
        return True
    return False


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    record_user(update.effective_user)
    # Deep-link fallback from the Mini App (opened outside Telegram).
    if context.args:
        if await _handle_start_payload(update, context):
            return
    prices = load_prices()
    NL = chr(10)
    msg = ("👋 আসসালামু আলাইকুম! MailVaulty Bot-এ স্বাগতম।" + NL + NL
        + "🛒 এখান থেকে Gmail কিনতে পারবেন — সব পেমেন্ট USD-তে, Binance USDT (TRC20) দিয়ে।" + NL
        + "📱 Mini App খুলতে নিচের 🛒 Open App বাটন চাপুন, বা চ্যাটের নিচের Open মেনু ব্যবহার করুন।" + NL + NL
        + "💰 দাম (USD only):" + NL
        + "🔐 2FA Gmail — $" + str(prices['2fa'].get('usd', 0)) + " each (১০০টি = $" + str(round(float(prices['2fa'].get('usd', 0)) * MIN_QTY, 2)) + ")" + NL
        + "📧 Normal Gmail — $" + str(prices['normal'].get('usd', 0)) + " each (১০০টি = $" + str(round(float(prices['normal'].get('usd', 0)) * MIN_QTY, 2)) + ")" + NL + NL
        + "⚠️ সর্বনিম্ন " + str(MIN_QTY) + "টি Gmail নিতে হবে। ৫০টি বা কম চাইলে Admin-এর সাথে যোগাযোগ করুন।" + NL + NL
        + "কিভাবে কিনবেন:" + NL
        + "1️⃣ 💰 Deposit চাপুন → কত ডলার দিবেন লিখুন" + NL
        + "2️⃣ Binance Pay দিয়ে আমার UID-তে USDT পাঠান (UID নিচের মেসেজে থাকবে)" + NL
        + "3️⃣ TxID আর স্ক্রিনশট পাঠান — Admin চেক করে approve করবেন (সাধারণত ৩০ মিনিটের মধ্যে), approve হলেই ব্যালেন্স যোগ হবে" + NL
        + "4️⃣ 🛒 Buy Gmail চাপুন → 2FA বা Normal বেছে নিন → ফাইল পেয়ে যাবেন" + NL + NL
        + "💳 আপনার ব্যালেন্স: $" + str(get_balance(update.effective_user.id)) + NL
        + "❓ সাহায্য লাগলে /help লিখুন।")
    await update.message.reply_text(msg, reply_markup=keyboard_for(update.effective_user.id))
    quick = InlineKeyboardMarkup([
        [InlineKeyboardButton("🛒 Open App", web_app=WebAppInfo(url=MINI_APP_URL))],
        [InlineKeyboardButton("🛒 Buy Gmail", callback_data="menu:buy"),
         InlineKeyboardButton("💰 Deposit", callback_data="menu:deposit")],
        [InlineKeyboardButton("💳 Balance", callback_data="menu:balance"),
         InlineKeyboardButton("💰 Price", callback_data="menu:price")],
    ])
    await update.message.reply_text("⚡ Quick actions — নিচের বাটন চাপুন:", reply_markup=quick)


async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    DEPOSIT_STATE.pop(update.effective_user.id, None)
    await update.message.reply_text("❌ বাতিল করা হয়েছে। নিচের মেনু থেকে আবার বেছে নিন।", reply_markup=keyboard_for(update.effective_user.id))


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    NL = chr(10)
    msg = ("❓ সাহায্য — Help" + NL + NL
        + "🛒 কিভাবে Gmail কিনবেন:" + NL
        + "1️⃣ 💰 Deposit চাপুন, কত ডলার দিবেন লিখুন" + NL
        + "2️⃣ Binance Pay → Send → আমার UID-তে USDT পাঠান" + NL
        + "3️⃣ TxID আর পেমেন্টের স্ক্রিনশট পাঠান" + NL
        + "4️⃣ Admin চেক করে approve করবেন — সাধারণত ৩০ মিনিটের মধ্যে ✅ (দেরি হলে একটু সময় লাগতে পারে)" + NL
        + "5️⃣ ব্যালেন্স যোগ হলে 🛒 Buy Gmail চাপুন" + NL
        + "6️⃣ 🔐 2FA Gmail বা 📧 Normal Gmail বেছে নিন" + NL
        + "7️⃣ ফাইল পেয়ে যাবেন (email:password)" + NL + NL
        + "⚠️ সর্বনিম্ন ১০০টি Gmail নিতে হবে।" + NL
        + "💰 ব্যালেন্স না থাকলে Invalid balance দেখাবে — আগে Deposit করুন।" + NL + NL
        + "কমান্ড:" + NL
        + "/buy — Gmail কিনুন" + NL
        + "/deposit — ব্যালেন্স যোগ করুন" + NL
        + "/balance — আমার ব্যালেন্স" + NL
        + "/myorder — আমার অর্ডার" + NL
        + "/check <TxID> — TxID জমা দিন (Admin চেক করে approve করবেন)" + NL
        + "/price — দাম আর স্টক" + NL
        + "/language en|bn — ভাষা বদলান" + NL
        + "/cancel — চলমান কাজ বাতিল" + NL + NL
        + "কোনো সমস্যা হলে Admin-কে জানান।")
    await update.message.reply_text(msg, reply_markup=keyboard_for(update.effective_user.id))



async def _buy_menu(user, reply) -> None:
    """Buy menu with inline buttons (popups) — used by /buy and the menu button."""
    NL = chr(10)
    prices = load_prices()
    lines = []
    for key in ("2fa", "normal"):
        info = prices[key]
        stock = count_gmails_product(key)
        icon = "🔐" if key == "2fa" else "📧"
        lines.append(icon + " " + info["label"] + ": $" + str(info.get("usd", 0)) + " each — 100 pcs = $" + str(round(float(info.get("usd", 0)) * MIN_QTY, 2)) + " — Stock: " + str(stock))
    msg = ("🛒 Gmail কিনুন" + NL + NL + "⚠️ সর্বনিম্ন " + str(MIN_QTY) + "টি Gmail নিতে হবে।" + NL + "৫০টি বা এর কম নিতে চাইলে Admin-এর সাথে যোগাযোগ করুন।" + NL + NL + NL.join(lines) + NL + NL + "💰 আগে /deposit দিয়ে ব্যালেন্স যোগ করুন, তারপর কিনুন। Your balance: $" + str(get_balance(user.id)) + NL + NL + "নিচের বাটন থেকে বেছে নিন:")
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton(f"🔐 2FA Gmail ${prices['2fa'].get('usd', 0)}", callback_data="buy:2fa"),
         InlineKeyboardButton(f"📧 Normal Gmail ${prices['normal'].get('usd', 0)}", callback_data="buy:normal")],
    ])
    await reply(msg, reply_markup=kb)


async def _buy_flow(user, product, reply, app, bot) -> str:
    """Shared buy logic for commands, reply-keyboard and inline buttons.
    Returns 'ok' | 'bad_product' | 'invalid_balance' | 'no_stock'."""
    NL = chr(10)
    prices = load_prices()
    if product not in prices:
        await reply("ভুল প্রোডাক্ট। /buy লিখে আবার বেছে নিন।")
        return "bad_product"
    info = prices[product]
    total_usd = round(float(info.get("usd", info["bdt"] / USDT_RATE_BDT)) * MIN_QTY, 2)
    bal = get_balance(user.id)
    stock = count_gmails_product(product)
    icon = "🔐" if product == "2fa" else "📧"
    # Select করলে আগে সর্বনিম্ন সংখ্যা, তারপর স্টক — মেনুর উপরে দেখানো হয়।
    detail = icon + " " + info["label"] + " — $" + str(info.get("usd", 0)) + " each" + NL + "⚠️ সর্বনিম্ন " + str(MIN_QTY) + "টি নিতে হবে — " + str(MIN_QTY) + " × $" + str(info.get("usd", 0)) + " = $" + str(total_usd) + NL + "📦 Stock: " + str(stock) + "টি" + NL + "💰 Your balance: $" + str(bal)
    await reply(detail)
    if bal < total_usd:
        msg = "❌ Invalid balance — ব্যালেন্স যথেষ্ট নয়।" + NL + NL + "Needed: $" + str(total_usd) + " (" + str(MIN_QTY) + "টি " + info["label"] + ")" + NL + "Your balance: $" + str(bal) + NL + "Short by: $" + str(round(total_usd - bal, 2)) + NL + NL + "আগে /deposit দিয়ে ব্যালেন্স যোগ করুন।"
        await reply(msg)
        return "invalid_balance"
    if stock < MIN_QTY:
        await reply("😔 দুঃখিত, " + info["label"] + " স্টকে " + str(MIN_QTY) + "টি নেই। Admin-এর সাথে যোগাযোগ করুন।")
        return "no_stock"
    # deduct balance, create a paid order, deliver instantly
    b = load_balances()
    b[str(user.id)] = {"usd": round(bal - total_usd, 2)}
    save_balances(b)
    order_id = "ORD-" + str(int(time.time())) + "-" + str(user.id) + "-" + str(int(time.time() * 1000) % 1000)
    orders = load_orders()
    orders[order_id] = {"user_id": user.id, "username": user.username or user.full_name, "product": product, "label": info["label"], "bdt": total_usd, "amount": 0, "created_at": time.time(), "expires_at": time.time(), "status": "pending", "kind": "balance_buy"}
    save_orders(orders)
    await mark_paid(app, order_id, orders, "BALANCE")
    if ADMIN_TELEGRAM_ID:
        try:
            await bot.send_message(chat_id=int(ADMIN_TELEGRAM_ID), text="🛒 Balance buy" + NL + "Order: " + order_id + NL + "Product: " + info["label"] + " x" + str(MIN_QTY) + NL + "Buyer: " + str(user.username or user.full_name) + " (" + str(user.id) + ")" + NL + "Total: $" + str(total_usd) + NL + "Remaining balance: $" + str(round(bal - total_usd, 2)))
        except Exception:
            pass
    return "ok"


async def cmd_buy(update: Update, context: ContextTypes.DEFAULT_TYPE, product: str | None = None) -> None:
    user = update.effective_user
    if product is None:
        await _buy_menu(user, update.message.reply_text)
        return
    await _buy_flow(user, product, update.message.reply_text, context.application, context.bot)


async def cmd_buy2fa(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await cmd_buy(update, context, product="2fa")


async def cmd_buynormal(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await cmd_buy(update, context, product="normal")


async def cmd_price(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    NL = chr(10)
    prices = load_prices()
    lines = []
    for key in ("2fa", "normal"):
        info = prices[key]
        icon = "🔐" if key == "2fa" else "📧"
        lines.append(icon + " " + info["label"] + ": $" + str(info.get("usd", 0)) + " each — Stock: " + str(count_gmails_product(key)))
    await update.message.reply_text("💰 Gmail-এর দাম:" + NL + NL + NL.join(lines), reply_markup=keyboard_for(update.effective_user.id))


async def cmd_setprice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    NL = chr(10)
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("এই কমান্ড শুধু Admin-এর জন্য।")
        return
    if len(context.args) < 2 or context.args[0] not in ("2fa", "normal"):
        await update.message.reply_text("Usage: /setprice <2fa|normal> <USD price>" + NL + "e.g. /setprice 2fa 0.29" + NL + "/setprice normal 0.22")
        return
    prices = load_prices()
    old = prices[context.args[0]].get("usd", 0)
    try:
        new_usd = float(context.args[1])
    except ValueError:
        await update.message.reply_text("Price in USD, e.g. /setprice 2fa 0.29")
        return
    prices[context.args[0]]["usd"] = new_usd
    prices[context.args[0]]["bdt"] = round(new_usd * USDT_RATE_BDT)
    save_prices(prices)
    label = prices[context.args[0]]["label"]
    msg = "📢 Price update: " + label + " is now $" + str(new_usd) + " (was $" + str(old) + ")"
    await update.message.reply_text("✅ " + msg)
    users = load_users()
    ok = 0
    for uid in list(users.keys()):
        try:
            await context.bot.send_message(chat_id=int(uid), text=msg)
            ok += 1
        except Exception:
            pass
    await update.message.reply_text("📣 দামের আপডেট " + str(ok) + " জন user-কে পাঠানো হয়েছে।")


async def cmd_setstock(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Admin sets stock by number — no need to give Gmail one by one.
    /setstock <2fa|normal> <number> — the number written is the stock.
    /setstock — show current stock for both products."""
    NL = chr(10)
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("এই কমান্ড শুধু Admin-এর জন্য।")
        return
    prices = load_prices()
    if not context.args:
        lines = []
        for key in ("2fa", "normal"):
            lines.append("🔐 " + prices[key]["label"] + ": " + str(count_gmails_product(key)) + "টি" if key == "2fa" else "📧 " + prices[key]["label"] + ": " + str(count_gmails_product(key)) + "টি")
        await update.message.reply_text("📦 বর্তমান স্টক:" + NL + NL + NL.join(lines) + NL + NL + "বদলাতে লিখুন:" + NL + "/setstock 2fa 500" + NL + "/setstock normal 1000", reply_markup=keyboard_for(update.effective_user.id))
        return
    if len(context.args) < 2 or context.args[0] not in ("2fa", "normal"):
        await update.message.reply_text("Usage: /setstock <2fa|normal> <number>" + NL + "e.g. /setstock 2fa 500")
        return
    try:
        n = int(context.args[1])
        if n < 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text("স্টক সংখ্যায় লিখুন, যেমন: /setstock 2fa 500")
        return
    set_manual_stock(context.args[0], n)
    await update.message.reply_text("✅ স্টক সেট হয়েছে: " + prices[context.args[0]]["label"] + " = " + str(n) + "টি" + NL + "এখন থেকে এটাই স্টক দেখাবে।")

async def cmd_deposit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    NL = chr(10)
    user = update.effective_user
    if not context.args:
        # No minimum: just ask how many dollars they will deposit.
        DEPOSIT_STATE[user.id] = {"step": "amount"}
        await update.message.reply_text("💰 Deposit" + NL + NL + "কত ডলার ডিপোজিট করবেন? Amount লিখুন।" + NL + "যেমন: 20" + NL + NL + "How many dollars will you deposit? Write the amount." + NL + NL + "Your current balance: $" + str(get_balance(user.id)), reply_markup=keyboard_for(user.id))
        return
    try:
        want = float(context.args[0])
    except ValueError:
        await update.message.reply_text("Amount সংখ্যায় লিখুন, যেমন: /deposit 20")
        return
    if want <= 0:
        await update.message.reply_text("Amount ০-এর বেশি লিখুন, যেমন: /deposit 20")
        return
    orders = load_orders()
    amount = round(want, 2)
    # Millis suffix: two deposits in the same second must not overwrite each other.
    order_id = "DEP-" + str(int(time.time())) + "-" + str(user.id) + "-" + str(int(time.time() * 1000) % 1000)
    now = time.time()
    orders[order_id] = {"user_id": user.id, "username": user.username or user.full_name, "product": "deposit", "label": "Deposit", "bdt": int(round(amount * USDT_RATE_BDT)), "amount": amount, "created_at": now, "expires_at": now + DEPOSIT_REVIEW_HOURS * 3600, "status": "pending", "kind": "deposit"}
    save_orders(orders)
    DEPOSIT_STATE[user.id] = {"step": "proof", "order_id": order_id}
    page_line = ("🌐 পেমেন্ট পেজ: " + PAYMENT_PAGE_URL + NL) if PAYMENT_PAGE_URL else ""
    msg = ("💰 Deposit অর্ডার তৈরি হয়েছে!" + NL + NL + "Order ID: `" + order_id + "`" + NL
        + "💵 পাঠাতে হবে: *" + str(amount) + " USDT* — ঠিক এই amount-ই পাঠাবেন" + NL
        + "📍 Binance UID:" + NL + "`" + BINANCE_UID + "`" + NL
        + "📱 কিভাবে পাঠাবেন: Binance অ্যাপ → Pay → Send → উপরের UID লিখুন → *" + str(amount) + " USDT* লিখুন → Send" + NL
        + page_line
        + "⏰ Admin সাধারণত ৩০ মিনিটের মধ্যে approve করেন — দেরি হলে একটু সময় লাগতে পারে।" + NL
        + "(Admin will usually accept within 30 minutes.)" + NL + NL
        + "✅ TxID + স্ক্রিনশট পাঠালে Admin চেক করে approve করবেন — approve হলেই ব্যালেন্স যোগ হবে।" + NL
        + "❌ প্রমাণ ঠিক না থাকলে Admin reject করতে পারেন।" + NL + NL
        + "📝 এবার আপনার Transaction নম্বর (TxID) পাঠান আর পেমেন্টের স্ক্রিনশটটাও পাঠান। দুইটাই লাগবে।")
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("📋 UID দেখুন", callback_data="copy_uid"),
         InlineKeyboardButton("✅ Payment Korechi", callback_data="paid:" + order_id)],
        [InlineKeyboardButton("❌ Cancel", callback_data="cancel")],
    ])
    await update.message.reply_text(msg, parse_mode="Markdown", reply_markup=kb)


async def cmd_balance(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    NL = chr(10)
    await update.message.reply_text("💰 Your balance: $" + str(get_balance(update.effective_user.id)) + NL + "Deposit করতে /deposit লিখুন।", reply_markup=keyboard_for(update.effective_user.id))

async def cmd_language(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    NL = chr(10)
    if context.args and context.args[0] in ("en", "bn"):
        set_lang(update.effective_user.id, context.args[0])
        if context.args[0] == "en":
            await update.message.reply_text("Language set to English. All payments are in USD.", reply_markup=keyboard_for(update.effective_user.id))
        else:
            await update.message.reply_text("ভাষা বাংলা করা হয়েছে। পেমেন্ট সব USD-তে হবে।", reply_markup=keyboard_for(update.effective_user.id))
        return
    await update.message.reply_text("Choose language / ভাষা বেছে নিন:" + NL + "/language en — English" + NL + "/language bn — বাংলা" + NL + NL + "Payments are always in USD.", reply_markup=keyboard_for(update.effective_user.id))


async def cmd_myorder(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """My Orders with status: Pending / Accepted / Rejected + time.
    A buyer only ever sees their OWN orders — never anyone else's."""
    user = update.effective_user
    orders = load_orders()
    mine = sorted(
        [(oid, o) for oid, o in orders.items() if o.get("user_id") == user.id],
        key=lambda kv: kv[1].get("created_at", 0), reverse=True,
    )[:5]
    if not mine:
        await update.message.reply_text("আপনার কোনো অর্ডার নেই। কিনতে /buy লিখুন।")
        return
    NL = chr(10)
    lines = ["📦 My Orders — আপনার অর্ডার:"]
    for oid, o in mine:
        kind = "💰 Deposit" if o.get("kind") == "deposit" else "🛒 " + str(o.get("label", "Buy"))
        lines.append(NL + kind + NL + "Amount: $" + str(o.get("amount", 0)) + NL + "Status: " + order_status_label(o) + NL + "Time: " + fmt_time(float(o.get("created_at", 0))))
    lines.append(NL + "⏰ Deposit approve হতে সাধারণত ৩০ মিনিট লাগে — দেরি হলে একটু সময় লাগতে পারে।")
    await update.message.reply_text(NL.join(lines), reply_markup=keyboard_for(user.id))


async def cmd_check(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Submit a TxID for a pending deposit: /check <TxID>.
    No auto-check any more — the TxID is attached to the order and, once the
    screenshot is also there, the request goes to the admin for approval."""
    user = update.effective_user
    if not context.args:
        await update.message.reply_text("ব্যবহার: /check <TxID>\nযেমন: /check abc123...")
        return
    txid = context.args[0].strip()
    orders = load_orders()
    pending = [oid for oid, o in sorted(orders.items(), key=lambda kv: kv[1].get("created_at", 0))
               if o.get("user_id") == user.id and o.get("status") == "pending" and o.get("kind") == "deposit"]
    if not pending:
        await update.message.reply_text("আপনার কোনো pending deposit অর্ডার নেই — আগে /deposit দিয়ে অর্ডার করুন।")
        return
    order_id = pending[-1]
    order = orders[order_id]
    order["txid"] = txid
    save_orders(orders)
    if order.get("proof_photo"):
        result = await submit_deposit_for_approval(context.application, order_id)
        if result == "already":
            await update.message.reply_text("📩 এই অর্ডারের request আগেই Admin-এর কাছে পাঠানো হয়েছে — Admin চেক করছেন।", reply_markup=keyboard_for(user.id))
        elif result == "submitted":
            DEPOSIT_STATE.pop(user.id, None)
        return
    await update.message.reply_text("✅ TxID পেয়েছি: " + txid + "\n\nএবার পেমেন্টের স্ক্রিনশট পাঠান — তারপর Admin-এর কাছে যাবে।", reply_markup=keyboard_for(user.id))


async def cmd_addgmail(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("এই কমান্ড শুধু Admin-এর জন্য।")
        return
    if not context.args:
        await update.message.reply_text("ব্যবহার: /addgmail <email:password>\nযেমন: /addgmail example@gmail.com:Pass123")
        return
    code = " ".join(context.args).strip()
    with GMAILS_FILE.open("a", encoding="utf-8") as f:
        f.write(code + "\n")
    await update.message.reply_text(f"✅ Gmail যোগ হয়েছে। মোট unused Gmail: {count_gmails()}")


async def cmd_gmails(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("এই কমান্ড শুধু Admin-এর জন্য।")
        return
    prices = load_prices()
    await update.message.reply_text(f"📦 Gmail স্টক:\n🔐 2FA Gmail: {count_gmails_product('2fa')} (${prices['2fa'].get('usd', 0)})\n📧 Normal Gmail: {count_gmails_product('normal')} (${prices['normal'].get('usd', 0)})")


async def cmd_orders(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("এই কমান্ড শুধু Admin-এর জন্য।")
        return
    orders = load_orders()
    if not orders:
        await update.message.reply_text("কোনো অর্ডার নেই।")
        return
    lines = []
    for oid, o in sorted(orders.items(), key=lambda x: x[1].get("created_at", 0), reverse=True)[:10]:
        kind = "Deposit" if o.get("kind") == "deposit" else str(o.get("label", "Buy"))
        lines.append(f"{oid} | {kind} | ${o['amount']} | {order_status_label(o)} | {o.get('username')}")
    await update.message.reply_text("🧾 শেষ ১০টি অর্ডার:\n" + "\n".join(lines))


async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("এই কমান্ড শুধু Admin-এর জন্য।")
        return
    orders = load_orders()
    users = load_users()
    paid = sum(1 for o in orders.values() if o.get("status") == "paid")
    pending = sum(1 for o in orders.values() if o.get("status") == "pending")
    await update.message.reply_text(
        f"📊 MailVaulty Bot Stats\nUsers: {len(users)}\nOrders: {len(orders)} (Paid: {paid}, Pending: {pending})\n🔐 2FA Gmail: {count_gmails_product('2fa')} (${load_prices()['2fa'].get('usd', 0)})\n📧 Normal Gmail: {count_gmails_product('normal')} (${load_prices()['normal'].get('usd', 0)})")

async def cmd_users(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("এই কমান্ড শুধু Admin-এর জন্য।")
        return
    users = load_users()
    if not users:
        await update.message.reply_text("কোনো user নেই।")
        return
    lines = [f"{u.get('username')} ({uid})" for uid, u in list(users.items())[:20]]
    await update.message.reply_text(f"👥 Users: {len(users)}\n" + "\n".join(lines))

async def cmd_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("এই কমান্ড শুধু Admin-এর জন্য।")
        return
    if not context.args:
        await update.message.reply_text("ব্যবহার: /broadcast <message>\nসব user-কে একসাথে Telegram DM পাঠাবে।")
        return
    msg = " ".join(context.args)
    users = load_users()
    ok = fail = 0
    for uid in list(users.keys()):
        try:
            await context.bot.send_message(chat_id=int(uid), text=msg)
            ok += 1
        except Exception:
            fail += 1
    await update.message.reply_text(f"📣 Broadcast শেষ। পাঠানো হয়েছে: {ok}, ব্যর্থ: {fail}, মোট user: {len(users)}")

async def cmd_delgmail(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("এই কমান্ড শুধু Admin-এর জন্য।")
        return
    if not context.args:
        await update.message.reply_text("ব্যবহার: /delgmail <email>")
        return
    target = context.args[0].strip()
    if not GMAILS_FILE.exists():
        await update.message.reply_text("gmails.txt নেই।")
        return
    lines = [l.strip() for l in GMAILS_FILE.read_text(encoding="utf-8").splitlines() if l.strip()]
    kept = [l for l in lines if not l.startswith(target)]
    if len(kept) == len(lines):
        await update.message.reply_text("ওই Gmail পাওয়া যায়নি।")
        return
    GMAILS_FILE.write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")
    await update.message.reply_text(f"✅ Gmail সরানো হয়েছে। বাকি: {len(kept)}")


async def on_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Payment screenshot from a buyer: save it. When the TxID is also there,
    the deposit goes to the admin for approval (Approve/Reject buttons).
    No Binance check — manual admin approval only."""
    NL = chr(10)
    user = update.effective_user
    record_user(user)
    if not update.message or not update.message.photo:
        return
    orders = load_orders()
    pending = [o for oid, o in sorted(orders.items(), key=lambda kv: kv[1].get("created_at", 0))
               if o.get("user_id") == user.id and o.get("status") == "pending" and o.get("kind") == "deposit"]
    if not pending:
        await update.message.reply_text("📸 স্ক্রিনশট পেয়েছি। তবে আপনার কোনো pending deposit অর্ডার নেই — আগে /deposit দিয়ে অর্ডার করুন।", reply_markup=keyboard_for(user.id))
        return
    order = pending[-1]
    order_id = next(oid for oid, o in orders.items() if o is order)
    photo = update.message.photo[-1]
    fname = PROOFS_DIR / (order_id + "_" + str(int(time.time())) + ".jpg")
    try:
        f = await photo.get_file()
        await f.download_to_drive(str(fname))
        order["proof_photo"] = str(fname)
        save_orders(orders)
    except Exception:
        pass
    if order.get("txid"):
        result = await submit_deposit_for_approval(context.application, order_id)
        if result == "already":
            await update.message.reply_text("📩 এই অর্ডারের request আগেই Admin-এর কাছে পাঠানো হয়েছে — Admin চেক করছেন।", reply_markup=keyboard_for(user.id))
        elif result == "submitted":
            DEPOSIT_STATE.pop(user.id, None)
        return
    await update.message.reply_text("✅ স্ক্রিনশট পেয়েছি। এবার Transaction নম্বর (TxID) পাঠান — তারপর Admin-এর কাছে যাবে।", reply_markup=keyboard_for(user.id))


async def on_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Admin sends a Gmail file (.txt, one email:password per line) -> appended to stock file.
    A buyer sending a file is treated as payment proof (like a screenshot)."""
    NL = chr(10)
    user = update.effective_user
    record_user(user)
    doc = update.message.document if update.message else None
    if not doc:
        return
    if not is_admin(user.id):
        # Buyer file = payment proof (e.g. screenshot sent as file).
        orders = load_orders()
        pending = [o for oid, o in sorted(orders.items(), key=lambda kv: kv[1].get("created_at", 0))
                   if o.get("user_id") == user.id and o.get("status") == "pending" and o.get("kind") == "deposit"]
        if not pending:
            await update.message.reply_text("ফাইল পেয়েছি। তবে আপনার কোনো pending deposit অর্ডার নেই — আগে /deposit দিয়ে অর্ডার করুন।", reply_markup=keyboard_for(user.id))
            return
        order = pending[-1]
        order_id = next(oid for oid, o in orders.items() if o is order)
        fname = PROOFS_DIR / (order_id + "_" + str(int(time.time())) + "_" + (doc.file_name or "proof"))
        try:
            f = await doc.get_file()
            await f.download_to_drive(str(fname))
            order["proof_photo"] = str(fname)
            save_orders(orders)
        except Exception:
            pass
        if order.get("txid"):
            result = await submit_deposit_for_approval(context.application, order_id)
            if result == "already":
                await update.message.reply_text("📩 এই অর্ডারের request আগেই Admin-এর কাছে পাঠানো হয়েছে — Admin চেক করছেন।", reply_markup=keyboard_for(user.id))
            elif result == "submitted":
                DEPOSIT_STATE.pop(user.id, None)
        else:
            await update.message.reply_text("✅ ফাইল (প্রুফ) পেয়েছি। Transaction নম্বর (TxID) পাঠান — তারপর Admin-এর কাছে যাবে।", reply_markup=keyboard_for(user.id))
        return
    # Admin Gmail file
    caption = (update.message.caption or "").lower()
    product = "2fa" if "2fa" in caption else "normal"
    if not (doc.file_name or "").lower().endswith(".txt"):
        await update.message.reply_text("⚠️ .txt ফাইল পাঠান — প্রতি লাইনে একটা করে email:password।" + NL + "Caption-এ 2fa লিখলে 2FA Gmail-এ যাবে, না লিখলে Normal Gmail-এ যাবে।")
        return
    try:
        f = await doc.get_file()
        tmp = BASE_DIR / ("_upload_" + str(int(time.time())) + ".txt")
        await f.download_to_drive(str(tmp))
        lines = [l.strip() for l in tmp.read_text(encoding="utf-8", errors="ignore").splitlines() if l.strip()]
        tmp.unlink()
    except Exception as e:
        await update.message.reply_text("ফাইল পড়তে সমস্যা হয়েছে: " + type(e).__name__)
        return
    if not lines:
        await update.message.reply_text("ফাইলটা খালি — কোনো Gmail পাওয়া যায়নি।")
        return
    target = gmail_file(product)
    with target.open("a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    prices = load_prices()
    await update.message.reply_text("✅ " + str(len(lines)) + "টি Gmail যোগ হয়েছে — " + prices[product]["label"] + NL + "ফাইলে মোট: " + str(count_gmails_product(product)) + "টি (স্টক সংখ্যা আলাদা করে /setstock দিয়ে লিখে দিতে পারেন)।")


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Inline buttons -> Telegram popups (alerts/toasts) + actions.
    query.answer(text, show_alert=True) shows a popup dialog on the user's screen."""
    query = update.callback_query
    user = update.effective_user
    record_user(user)
    data = query.data or ""
    if data == "copy_uid":
        await query.answer(text=f"Binance UID: {BINANCE_UID}\nPay -> Send -> UID লিখে USDT পাঠান", show_alert=True)
        return
    if data == "cancel":
        DEPOSIT_STATE.pop(user.id, None)
        await query.answer(text="Cancelled")
        try:
            await query.edit_message_text("❌ বাতিল করা হয়েছে। নিচের মেনু থেকে আবার বেছে নিন।")
        except Exception:
            pass
        return
    if data.startswith("paid:"):
        order_id = data[5:]
        DEPOSIT_STATE[user.id] = {"step": "proof", "order_id": order_id}
        await query.answer(text="TxID আর স্ক্রিনশট পাঠান", show_alert=True)
        await query.message.reply_text("📝 Transaction নম্বর (TxID) পাঠান, তারপর পেমেন্টের স্ক্রিনশট পাঠান। দুইটাই লাগবে — তারপর Admin চেক করে approve করবেন।")
        return
    if data.startswith("appr:"):
        order_id = data[5:]
        if not is_admin(user.id):
            await query.answer(text="⛔ Only admin can approve.", show_alert=True)
            return
        result = await approve_deposit_order(context.application, order_id)
        if result == "approved":
            await query.answer(text="✅ Approved — buyer's balance credited!", show_alert=True)
            try:
                if query.message and query.message.photo:
                    await query.edit_message_caption(caption="✅ APPROVED by admin — Order " + order_id + " — balance credited.")
                else:
                    await query.edit_message_text("✅ APPROVED by admin — Order " + order_id + " — balance credited.")
            except Exception:
                pass
        elif result == "missing":
            await query.answer(text="Order not found.", show_alert=True)
        else:
            await query.answer(text="Already decided — no change.", show_alert=True)
        return
    if data.startswith("rej:"):
        order_id = data[4:]
        if not is_admin(user.id):
            await query.answer(text="⛔ Only admin can reject.", show_alert=True)
            return
        result = await reject_deposit_order(context.application, order_id)
        if result == "rejected":
            await query.answer(text="❌ Rejected — buyer notified, no credit.", show_alert=True)
            try:
                if query.message and query.message.photo:
                    await query.edit_message_caption(caption="❌ REJECTED by admin — Order " + order_id + " — no balance credited.")
                else:
                    await query.edit_message_text("❌ REJECTED by admin — Order " + order_id + " — no balance credited.")
            except Exception:
                pass
        elif result == "missing":
            await query.answer(text="Order not found.", show_alert=True)
        else:
            await query.answer(text="Already decided — no change.", show_alert=True)
        return
    if data.startswith("buy:"):
        product = data[4:]
        status = await _buy_flow(user, product, query.message.reply_text, context.application, context.bot)
        if status == "invalid_balance":
            await query.answer(text="❌ Invalid balance — আগে Deposit করুন!", show_alert=True)
        elif status == "no_stock":
            await query.answer(text="😔 এই Gmail স্টকে নেই — Admin-কে জানান।", show_alert=True)
        elif status == "ok":
            await query.answer(text="✅ Order successful!")
        else:
            await query.answer()
        return
    if data == "menu:buy":
        await query.answer()
        await _buy_menu(user, query.message.reply_text)
        return
    if data == "menu:deposit":
        await query.answer()
        DEPOSIT_STATE[user.id] = {"step": "amount"}
        await query.message.reply_text("💰 Deposit\n\nকত ডলার ডিপোজিট করবেন? Amount লিখুন।\nযেমন: 20\n\nYour current balance: $" + str(get_balance(user.id)))
        return
    if data == "menu:balance":
        await query.answer(text=f"💰 Your balance: ${get_balance(user.id)}", show_alert=True)
        return
    if data == "menu:price":
        await query.answer()
        prices = load_prices()
        lines = []
        for key in ("2fa", "normal"):
            info = prices[key]
            icon = "🔐" if key == "2fa" else "📧"
            lines.append(icon + " " + info["label"] + ": $" + str(info.get("usd", 0)) + " each — Stock: " + str(count_gmails_product(key)))
        await query.message.reply_text("💰 Gmail-এর দাম:\n\n" + "\n".join(lines))
        return
    await query.answer()


async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = (update.message.text or "").strip()
    user = update.effective_user
    record_user(user)
    # Deposit flow: waiting for the amount the user will deposit.
    # (Keyboard buttons still work — tapping one leaves the deposit flow.)
    button_texts = {"🛒 Buy Gmail", "💰 Deposit", "💳 Balance", "📦 My Order", "💰 Price", "❓ Help", "📊 Stats", "👥 Users", "🧾 Orders", "📦 Gmails", "📣 Broadcast", "➕ Add Gmail"}
    is_button = text in button_texts or text.startswith("🔐 2FA Gmail") or text.startswith("📧 Normal Gmail")
    state = DEPOSIT_STATE.get(user.id)
    if state and not is_button:
        if state.get("step") == "amount":
            try:
                float(text)
            except ValueError:
                await update.message.reply_text("Amount সংখ্যায় লিখুন, যেমন: 20", reply_markup=keyboard_for(user.id))
                return
            context.args = [text]
            await cmd_deposit(update, context)
            return
        # Deposit flow: waiting for TxID after the order was created.
        if state.get("step") == "proof":
            orders = load_orders()
            order = orders.get(state.get("order_id", ""))
            if not order or order.get("status") != "pending":
                DEPOSIT_STATE.pop(user.id, None)
                await update.message.reply_text("✅ Deposit already confirmed — ব্যালেন্স দেখতে /balance লিখুন।", reply_markup=keyboard_for(user.id))
                return
            context.args = [text]
            await cmd_check(update, context)
            return
    if is_button:
        DEPOSIT_STATE.pop(user.id, None)
    if text.startswith("🔐 2FA Gmail"):
        await cmd_buy(update, context, product="2fa")
    elif text.startswith("📧 Normal Gmail"):
        await cmd_buy(update, context, product="normal")
    elif text == "🛒 Buy Gmail":
        await cmd_buy(update, context)
    elif text == "💰 Deposit":
        await cmd_deposit(update, context)
    elif text == "💳 Balance":
        await cmd_balance(update, context)
    elif text == "📦 My Order":
        await cmd_myorder(update, context)
    elif text == "💰 Price":
        await cmd_price(update, context)
    elif text == "❓ Help":
        await cmd_help(update, context)
    elif text == "📊 Stats":
        await cmd_stats(update, context)
    elif text == "👥 Users":
        await cmd_users(update, context)
    elif text == "🧾 Orders":
        await cmd_orders(update, context)
    elif text == "📦 Gmails":
        await cmd_gmails(update, context)
    elif text == "📣 Broadcast":
        await update.message.reply_text("📣 Broadcast পাঠাতে লিখুন:\n/broadcast <message>", reply_markup=keyboard_for(user.id))
    elif text == "➕ Add Gmail":
        await update.message.reply_text("➕ Gmail যোগ করুন:\n\n1️⃣ .txt ফাইল পাঠান (প্রতি লাইনে email:password) — Caption-এ 2fa লিখলে 2FA Gmail-এ যাবে\n2️⃣ অথবা লিখুন: /addgmail <email:password>\n\n📦 স্টক সংখ্যা লিখে দিতে: /setstock <2fa|normal> <সংখ্যা>\nযেমন: /setstock 2fa 500", reply_markup=keyboard_for(user.id))
    else:
        await update.message.reply_text("নিচের মেনু থেকে বেছে নিন।", reply_markup=keyboard_for(user.id))


# ---------------------------------------------------------------- Mini App (Telegram WebApp)

ADMIN_WEB_ACTIONS = {"setprice", "setstock", "addgmail", "broadcast", "stats", "users", "orders", "gmails", "delgmail", "approve_deposit", "reject_deposit", "pending_deposits"}


async def on_web_app_data(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle JSON actions sent from the MailVaulty Mini App via sendData.
    The message envelope identifies the sender (update.effective_user) —
    the JSON itself carries no user id, so the sender is always the
    message author. Admin actions are enforced here, not just in the app."""
    user = update.effective_user
    record_user(user)
    try:
        raw = update.effective_message.web_app_data.data or ""
        data = json.loads(raw)
    except Exception:
        await update.message.reply_text("⚠️ Mini App থেকে ডেটা পড়া যায়নি — আবার চেষ্টা করুন।")
        return
    if not isinstance(data, dict):
        await update.message.reply_text("⚠️ Mini App থেকে ভুল ডেটা এসেছে — আবার চেষ্টা করুন।")
        return
    action = str(data.get("action", "")).strip()
    NL = chr(10)
    if not action:
        await update.message.reply_text("⚠️ Mini App থেকে খালি অ্যাকশন এসেছে — আবার চেষ্টা করুন।")
        return
    # Admin-only actions — enforced on the bot side (the app can be bypassed).
    if action in ADMIN_WEB_ACTIONS and not is_admin(user.id):
        await update.message.reply_text("⛔ এই কাজটা শুধু Admin করতে পারে।")
        return
    try:
        if action == "buy":
            product = str(data.get("product", "")).strip()
            try:
                qty = int(data.get("qty", MIN_QTY))
            except (TypeError, ValueError):
                qty = MIN_QTY
            if product not in ("2fa", "normal"):
                await update.message.reply_text("ভুল প্রোডাক্ট। অ্যাপ থেকে আবার বেছে নিন।")
                return
            if qty < MIN_QTY:
                await update.message.reply_text("⚠️ সর্বনিম্ন " + str(MIN_QTY) + "টি Gmail নিতে হবে। ৫০টি বা কম চাইলে Admin-এর সাথে যোগাযোগ করুন।")
                return
            # One _buy_flow call sells MIN_QTY; repeat for larger quantities.
            remaining = qty
            while remaining >= MIN_QTY:
                status = await _buy_flow(user, product, update.message.reply_text, context.application, context.bot)
                if status != "ok":
                    return
                remaining -= MIN_QTY
            return
        if action == "deposit_proof":
            try:
                amount = float(data.get("amount", 0) or 0)
            except (TypeError, ValueError):
                amount = 0
            txid = str(data.get("txid", "") or "").strip()
            if amount <= 0:
                await update.message.reply_text("Amount ঠিক নেই — অ্যাপ থেকে আবার Deposit করুন।")
                return
            context.args = [str(amount)]
            await cmd_deposit(update, context)
            order_id = (DEPOSIT_STATE.get(user.id) or {}).get("order_id", "")
            if not order_id:
                return
            await update.message.reply_text("📸 স্ক্রিনশটটা এই চ্যাটে পাঠান — অ্যাপ থেকে ছবি আসে না, স্ক্রিনশট ছাড়া Admin চেক করতে পারবেন না।" + NL + "⏰ Admin সাধারণত ৩০ মিনিটের মধ্যে approve করেন — দেরি হলে একটু সময় লাগতে পারে।")
            if not txid:
                await update.message.reply_text("📝 Transaction নম্বর (TxID) এই চ্যাটে পাঠান — তারপর Admin-এর কাছে যাবে।")
                return
            orders = load_orders()
            order = orders.get(order_id)
            if order and order.get("status") == "pending":
                order["txid"] = txid
                save_orders(orders)
            if order and order.get("proof_photo"):
                result = await submit_deposit_for_approval(context.application, order_id)
                if result == "submitted":
                    DEPOSIT_STATE.pop(user.id, None)
            else:
                await update.message.reply_text("✅ TxID পেয়েছি — এবার স্ক্রিনশট পাঠান, তারপর Admin-এর কাছে যাবে।")
            return
        if action == "balance":
            await cmd_balance(update, context)
            return
        if action == "myorder":
            await cmd_myorder(update, context)
            return
        if action == "price":
            await cmd_price(update, context)
            return
        if action == "check":
            # Status of the latest deposit order — Pending / Accepted / Rejected.
            orders = load_orders()
            mine = [(oid, o) for oid, o in sorted(orders.items(), key=lambda kv: kv[1].get("created_at", 0), reverse=True)
                    if o.get("user_id") == user.id and o.get("kind") == "deposit"]
            if not mine:
                await update.message.reply_text("আপনার কোনো deposit অর্ডার নেই — আগে Deposit করুন।")
                return
            order_id, order = mine[0]
            msg = ("📦 Deposit status" + NL + NL + "Order: " + order_id + NL + "Amount: $" + str(order.get("amount", 0)) + NL
                   + "Status: " + order_status_label(order) + NL + "Time: " + fmt_time(float(order.get("created_at", 0))))
            if order.get("status") == "pending" and not order.get("submitted"):
                missing = []
                if not str(order.get("txid", "") or "").strip():
                    missing.append("TxID")
                if not order.get("proof_photo"):
                    missing.append("স্ক্রিনশট")
                if missing:
                    msg += NL + NL + "⚠️ এখনো বাকি: " + " + ".join(missing) + " — এই চ্যাটে পাঠান, তারপর Admin-এর কাছে যাবে।"
            await update.message.reply_text(msg, reply_markup=keyboard_for(user.id))
            return
        if action == "cancel":
            DEPOSIT_STATE.pop(user.id, None)
            await update.message.reply_text("❌ বাতিল করা হয়েছে। নিচের মেনু থেকে আবার বেছে নিন।", reply_markup=keyboard_for(user.id))
            return
        if action == "language":
            lang = str(data.get("lang", "")).strip()
            if lang in ("en", "bn"):
                set_lang(user.id, lang)
                await update.message.reply_text("Language set to English. All payments are in USD." if lang == "en" else "ভাষা বাংলা করা হয়েছে। পেমেন্ট সব USD-তে হবে।", reply_markup=keyboard_for(user.id))
            return
        if action == "contact_admin":
            await _web_reply_contact_admin(update, context)
            return
        if action == "setprice":
            try:
                p2 = float(data.get("price_2fa", 0) or 0)
                pn = float(data.get("price_normal", 0) or 0)
            except (TypeError, ValueError):
                await update.message.reply_text("দাম সংখ্যায় লিখুন।")
                return
            if p2 <= 0 or pn <= 0:
                await update.message.reply_text("দুটো দামই ০-এর বেশি হতে হবে।")
                return
            prices = load_prices()
            old2, oldn = prices["2fa"].get("usd", 0), prices["normal"].get("usd", 0)
            prices["2fa"]["usd"] = p2
            prices["2fa"]["bdt"] = round(p2 * USDT_RATE_BDT)
            prices["normal"]["usd"] = pn
            prices["normal"]["bdt"] = round(pn * USDT_RATE_BDT)
            save_prices(prices)
            msg = "📢 Price update: 2FA Gmail is now $" + str(p2) + " (was $" + str(old2) + "), Normal Gmail is now $" + str(pn) + " (was $" + str(oldn) + ")"
            await update.message.reply_text("✅ " + msg)
            users = load_users()
            ok = 0
            for uid in list(users.keys()):
                try:
                    await context.bot.send_message(chat_id=int(uid), text=msg)
                    ok += 1
                except Exception:
                    pass
            await update.message.reply_text("📣 দামের আপডেট " + str(ok) + " জন user-কে পাঠানো হয়েছে।")
            return
        if action == "setstock":
            try:
                s2 = data.get("stock_2fa")
                sn = data.get("stock_normal")
                s2 = int(s2) if s2 is not None else None
                sn = int(sn) if sn is not None else None
            except (TypeError, ValueError):
                await update.message.reply_text("স্টক সংখ্যায় লিখুন।")
                return
            if s2 is None and sn is None:
                await update.message.reply_text("কমপক্ষে একটা স্টক সংখ্যা লিখুন।")
                return
            prices = load_prices()
            lines = []
            if s2 is not None and s2 >= 0:
                set_manual_stock("2fa", s2)
                lines.append(prices["2fa"]["label"] + " = " + str(s2) + "টি")
            if sn is not None and sn >= 0:
                set_manual_stock("normal", sn)
                lines.append(prices["normal"]["label"] + " = " + str(sn) + "টি")
            await update.message.reply_text("✅ স্টক সেট হয়েছে:" + NL + NL.join(lines) + NL + "এখন থেকে এটাই স্টক দেখাবে।")
            return
        if action == "addgmail":
            # The app sends only the line count, not the Gmail lines themselves
            # (sendData carries text only, and the list can be long) — so the
            # admin must send the actual .txt file (or /addgmail lines) in chat.
            product = str(data.get("product", "normal")).strip()
            if product not in ("2fa", "normal"):
                product = "normal"
            try:
                count = int(data.get("count", 0) or 0)
            except (TypeError, ValueError):
                count = 0
            label = load_prices()[product]["label"]
            await update.message.reply_text("📝 অ্যাপ থেকে " + str(count) + "টি Gmail-এর লাইন পেয়েছি (" + label + ") — কিন্তু ঠিকানাগুলো অ্যাপ থেকে আসে না।" + NL + NL + "এই চ্যাটে .txt ফাইল পাঠান (প্রতি লাইনে email:password) — Caption-এ " + ("2fa" if product == "2fa" else "কিছু না") + " লিখলে " + label + "-এ যাবে।" + NL + "অথবা লিখুন: /addgmail <email:password>")
            return
        if action == "broadcast":
            text = str(data.get("text", "") or "").strip()
            if not text:
                await update.message.reply_text("Broadcast-এর মেসেজ খালি — অ্যাপ থেকে আবার লিখুন।")
                return
            context.args = text.split()
            await cmd_broadcast(update, context)
            return
        if action == "stats":
            await cmd_stats(update, context)
            return
        if action == "users":
            await cmd_users(update, context)
            return
        if action == "orders":
            await cmd_orders(update, context)
            return
        if action == "gmails":
            await cmd_gmails(update, context)
            return
        if action == "delgmail":
            await update.message.reply_text("Gmail মুছতে চ্যাটে লিখুন:" + NL + "/delgmail <email>" + NL + "যেমন: /delgmail example@gmail.com")
            return
        if action == "approve_deposit":
            order_id = str(data.get("order_id", "") or "").strip()
            if not order_id:
                await update.message.reply_text("Order ID দিন — কোন deposit approve করবেন?")
                return
            result = await approve_deposit_order(context.application, order_id)
            if result == "approved":
                orders = load_orders()
                o = orders.get(order_id, {})
                await update.message.reply_text("✅ Approved — Order " + order_id + " ($" + str(o.get("amount", 0)) + ") — buyer-এর ব্যালেন্সে যোগ হয়েছে, buyer-কে জানানো হয়েছে।")
            elif result == "missing":
                await update.message.reply_text("Order পাওয়া যায়নি: " + order_id)
            else:
                await update.message.reply_text("এই অর্ডার আগেই সিদ্ধান্ত নেওয়া হয়েছে — আর কিছু করার নেই।")
            return
        if action == "reject_deposit":
            order_id = str(data.get("order_id", "") or "").strip()
            if not order_id:
                await update.message.reply_text("Order ID দিন — কোন deposit reject করবেন?")
                return
            result = await reject_deposit_order(context.application, order_id)
            if result == "rejected":
                await update.message.reply_text("❌ Rejected — Order " + order_id + " — কোনো ব্যালেন্স যোগ হয়নি, buyer-কে জানানো হয়েছে।")
            elif result == "missing":
                await update.message.reply_text("Order পাওয়া যায়নি: " + order_id)
            else:
                await update.message.reply_text("এই অর্ডার আগেই সিদ্ধান্ত নেওয়া হয়েছে — আর কিছু করার নেই।")
            return
        if action == "pending_deposits":
            orders = load_orders()
            pend = [(oid, o) for oid, o in sorted(orders.items(), key=lambda kv: kv[1].get("created_at", 0), reverse=True)
                    if o.get("kind") == "deposit" and o.get("status") == "pending"]
            if not pend:
                await update.message.reply_text("⏳ কোনো pending deposit নেই — সব request সিদ্ধান্ত নেওয়া হয়েছে।")
                return
            for oid, o in pend[:10]:
                proof = "✅ আছে" if o.get("proof_photo") else "❌ নেই"
                txid = str(o.get("txid", "") or "—")
                text = ("⏳ Pending deposit" + NL + NL + "Order: " + oid + NL
                        + "Buyer: " + str(o.get("username", o["user_id"])) + " (" + str(o["user_id"]) + ")" + NL
                        + "Amount: $" + str(o.get("amount", 0)) + NL + "TxID: " + txid + NL
                        + "Screenshot: " + proof + NL + "Time: " + fmt_time(float(o.get("created_at", 0))))
                try:
                    photo_path = Path(str(o.get("proof_photo") or ""))
                    if photo_path.exists():
                        with photo_path.open("rb") as fh:
                            await context.bot.send_photo(chat_id=user.id, photo=fh, caption=text, reply_markup=_approval_keyboard(oid))
                        continue
                except Exception:
                    pass
                await update.message.reply_text(text, reply_markup=_approval_keyboard(oid))
            return
        await update.message.reply_text("⚠️ অচেনা Mini App অ্যাকশন: " + action)
    except Exception as e:
        print(f"[web_app] handler error for action {action}: {type(e).__name__}")
        try:
            await update.message.reply_text("⚠️ কিছু একটা সমস্যা হয়েছে — আবার চেষ্টা করুন, বা /help লিখুন।")
        except Exception:
            pass


def _serve_health() -> None:
    """Tiny HTTP server so Render (free web service) has a port to check.

    Only starts when the PORT env var is set (Render sets it for web
    services). Locally PORT is unset, so this does nothing and the bot
    runs exactly as before. A pinger hitting / keeps the free service awake.
    """
    port = int(os.environ.get("PORT", "0") or 0)
    if not port:
        return
    try:
        from http.server import BaseHTTPRequestHandler, HTTPServer

        class _Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *args):
                pass

        HTTPServer(("0.0.0.0", port), _Handler).serve_forever()
    except Exception:
        pass


def main() -> None:
    threading.Thread(target=_serve_health, daemon=True).start()
    if not TELEGRAM_BOT_TOKEN:
        print("ERROR: .env-এ TELEGRAM_BOT_TOKEN নেই। Bot চালু হয়নি।")
        raise SystemExit(1)
    if not BINANCE_UID:
        print("WARNING: BINANCE_UID দেওয়া হয়নি — Deposit-এ UID দেখানো যাবে না।")
    if not ADMIN_TELEGRAM_ID:
        print("WARNING: ADMIN_TELEGRAM_ID দেওয়া হয়নি — admin notification যাবে না।")

    app = Application.builder().token(TELEGRAM_BOT_TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("buy", cmd_buy))
    app.add_handler(CommandHandler("deposit", cmd_deposit))
    app.add_handler(CommandHandler("language", cmd_language))
    app.add_handler(CommandHandler("balance", cmd_balance))
    app.add_handler(CommandHandler("buy2fa", cmd_buy2fa))
    app.add_handler(CommandHandler("buynormal", cmd_buynormal))
    app.add_handler(CommandHandler("price", cmd_price))
    app.add_handler(CommandHandler("setprice", cmd_setprice))
    app.add_handler(CommandHandler("myorder", cmd_myorder))
    app.add_handler(CommandHandler("check", cmd_check))
    app.add_handler(CommandHandler("addgmail", cmd_addgmail))
    app.add_handler(CommandHandler("gmails", cmd_gmails))
    app.add_handler(CommandHandler("orders", cmd_orders))
    app.add_handler(CommandHandler("stats", cmd_stats))
    app.add_handler(CommandHandler("users", cmd_users))
    app.add_handler(CommandHandler("broadcast", cmd_broadcast))
    app.add_handler(CommandHandler("delgmail", cmd_delgmail))
    app.add_handler(CommandHandler("setstock", cmd_setstock))
    app.add_handler(CommandHandler("cancel", cmd_cancel))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(MessageHandler(filters.StatusUpdate.WEB_APP_DATA, on_web_app_data))
    app.add_handler(MessageHandler(filters.PHOTO, on_photo))
    app.add_handler(MessageHandler(filters.Document.ALL, on_document))
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_button))
    print(f"MailVaulty Bot চালু হয়েছে। দাম (USD): 2FA Gmail ${load_prices()['2fa'].get('usd', 0)}, Normal Gmail ${load_prices()['normal'].get('usd', 0)}, Binance UID: {BINANCE_UID or 'নেই'}")
    print("Manual admin approval: ON — Deposit request এলে Admin Approve/Reject করবেন; Binance API ব্যবহার হয় না। Bot টাকা সরায় না, ট্রেড করে না, withdraw করে না।")
    app.run_polling()


if __name__ == "__main__":
    main()
