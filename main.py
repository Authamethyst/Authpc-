import os
import random
import string
import asyncio
import logging
from datetime import datetime, timedelta
from typing import Optional

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler,
    MessageHandler, filters, ContextTypes, ConversationHandler
)
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
import uvicorn
from database import db

logging.basicConfig(
    format="%(asctime)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
OWNER_IDS_RAW = os.environ.get("OWNER_IDS", "")
OWNER_IDS = [int(x.strip()) for x in OWNER_IDS_RAW.split(",") if x.strip()]

KEY_COSTS = {1: 2, 7: 5, 31: 8, 0: 20}

def ce(emoji_id: str, fallback: str) -> str:
    return f'<tg-emoji emoji-id="{emoji_id}">{fallback}</tg-emoji>'

CE_ADMIN    = ce("5904630315946611415", "👤")
CE_RESELLER = ce("6032594876506312598", "👥")
CE_KEYS     = ce("6005570495603282482", "🔑")
CE_ACTIVE   = ce("5774022692642492953", "✅")
CE_BANNED   = ce("5774077015388852135", "🚫")
CE_EXPIRED  = ce("5775896410780079073", "⏰")
CE_STATS    = ce("6032924188828767321", "📊")
CE_ADD      = ce("5397976749436842796", "➕")
CE_LABEL    = ce("5886285355279193209", "🏷")
CE_KEYVAL   = ce("5843918217323484232", "🔑")

# ── Conversation states ──────────────────────────────────────────────────────
ADMIN_ADD_RESELLER       = 10
ADMIN_SELECT_ADD_BAL     = 11
ADMIN_ENTER_ADD_BAL      = 12
ADMIN_SELECT_REM_BAL     = 13
ADMIN_ENTER_REM_BAL      = 14
ADMIN_REMOVE_RESELLER    = 15
ADMIN_ADD_ADMIN          = 16
ADMIN_REMOVE_ADMIN       = 17
ADMIN_CREATE_KEY_DUR     = 18
ADMIN_CREATE_KEY_LABEL   = 19

RESELLER_GEN_DURATION    = 20
RESELLER_BAN_KEY         = 21
RESELLER_RESET_KEY       = 22
RESELLER_CHECK_KEY       = 23

# ── FastAPI ──────────────────────────────────────────────────────────────────
api = FastAPI(title="KeyBot Auth API")
api.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


class AuthRequest(BaseModel):
    key: str
    hwid: str


class AuthResponse(BaseModel):
    success: bool
    message: str
    username: Optional[str] = None
    expires_at: Optional[str] = None


@api.post("/auth", response_model=AuthResponse)
async def authenticate(req: AuthRequest):
    key = db.get_key(req.key)
    if not key:
        return AuthResponse(success=False, message="Invalid key.")
    if key.banned:
        return AuthResponse(success=False, message="This key has been banned.")
    if key.expires_at and datetime.utcnow() > key.expires_at:
        return AuthResponse(success=False, message="Key has expired.")
    if key.hwid and key.hwid != req.hwid:
        return AuthResponse(success=False, message="Key is already linked to another device.")
    if not key.hwid:
        db.bind_hwid(req.key, req.hwid)
    expires_str = key.expires_at.strftime("%Y-%m-%d %H:%M:%S UTC") if key.expires_at else "Never"
    return AuthResponse(
        success=True,
        message="Authenticated successfully.",
        username=key.label or key.key_value[:8],
        expires_at=expires_str,
    )


@api.get("/healthz")
async def health():
    return {"status": "ok"}


# ── Helpers ──────────────────────────────────────────────────────────────────
def is_admin(user_id: int) -> bool:
    return user_id in OWNER_IDS or db.is_db_admin(user_id)


def generate_key() -> str:
    return "".join(random.choices(string.ascii_uppercase + string.digits, k=16))


def key_status_emoji(key) -> str:
    if key.banned:
        return "🚫"
    if key.expires_at and datetime.utcnow() > key.expires_at:
        return "⏰"
    return "✅"


def back_btn(cb: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Back", callback_data=cb)]])


async def notify_admins(bot, message: str):
    all_admins = list(OWNER_IDS) + [a.telegram_id for a in db.list_admins() if a.telegram_id not in OWNER_IDS]
    for admin_id in all_admins:
        try:
            await bot.send_message(chat_id=admin_id, text=message, parse_mode="Markdown")
        except Exception:
            pass


# ── /start ────────────────────────────────────────────────────────────────────
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    user_id = user.id
    username = user.username or user.first_name or str(user_id)

    if is_admin(user_id):
        db.update_admin_username(user_id, username)
        await show_admin_panel(update, context)
        return ConversationHandler.END

    reseller = db.get_reseller(user_id)
    if reseller:
        db.update_reseller_username(user_id, username)
        await show_reseller_panel(update, context, reseller)
        return ConversationHandler.END

    await update.message.reply_text(
        "❌ *Access Denied*\n\nYou are not registered.\nContact the admin to get access.",
        parse_mode="Markdown"
    )
    return ConversationHandler.END


# ── Admin Panel ───────────────────────────────────────────────────────────────
async def show_admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE, note: str = None):
    stats = db.get_stats()
    msg = (
        f"{CE_ADMIN} <b>Admin Panel</b>\n\n"
        f"{CE_ADMIN} Admins: <code>{stats['admins']}</code>\n"
        f"{CE_RESELLER} Resellers: <code>{stats['resellers']}</code>\n"
        f"{CE_KEYS} Total Keys: <code>{stats['total']}</code>\n"
        f"{CE_ACTIVE} Active: <code>{stats['active']}</code>  "
        f"{CE_BANNED} Banned: <code>{stats['banned']}</code>  "
        f"{CE_EXPIRED} Expired: <code>{stats['expired']}</code>\n"
        + (f"\n<i>{note}</i>\n" if note else "")
        + "\nChoose an action:"
    )
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔑 Create Key",       callback_data="admin_create_key"),
         InlineKeyboardButton("📋 All Keys",         callback_data="admin_all_keys")],
        [InlineKeyboardButton("➕ Add Reseller",     callback_data="admin_add_reseller"),
         InlineKeyboardButton("🗑 Remove Reseller",  callback_data="admin_remove_reseller")],
        [InlineKeyboardButton("💰 Add Balance",      callback_data="admin_add_bal"),
         InlineKeyboardButton("💸 Remove Balance",   callback_data="admin_rem_bal")],
        [InlineKeyboardButton("👥 View Resellers",   callback_data="admin_view_resellers"),
         InlineKeyboardButton("📊 Stats",            callback_data="admin_stats")],
        [InlineKeyboardButton("👤 Add Admin",        callback_data="admin_add_admin"),
         InlineKeyboardButton("❌ Remove Admin",     callback_data="admin_remove_admin")],
        [InlineKeyboardButton("👤 View Admins",      callback_data="admin_view_admins")],
    ])
    if update.callback_query:
        await update.callback_query.edit_message_text(msg, reply_markup=keyboard, parse_mode="HTML")
    else:
        await update.message.reply_text(msg, reply_markup=keyboard, parse_mode="HTML")


# ── Reseller Panel ─────────────────────────────────────────────────────────────
async def show_reseller_panel(update: Update, context: ContextTypes.DEFAULT_TYPE, reseller=None):
    user_id = update.effective_user.id
    if reseller is None:
        reseller = db.get_reseller(user_id)
    msg = (
        f"{CE_RESELLER} <b>Reseller Panel</b>\n\n"
        f"{CE_KEYS} Your Balance: <code>{reseller.balance:.0f} credits</code>\n\n"
        "Key costs:\n"
        f"  {CE_ACTIVE} 1 day → 2 cr  |  7 days → 5 cr\n"
        f"  {CE_ACTIVE} 31 days → 8 cr  |  Lifetime → 20 cr\n\n"
        "Choose an action:"
    )
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔑 Generate Key",  callback_data="res_gen"),
         InlineKeyboardButton("🚫 Ban Key",       callback_data="res_ban")],
        [InlineKeyboardButton("🔄 Reset HWID",    callback_data="res_reset"),
         InlineKeyboardButton("🔍 Check Key",     callback_data="res_check")],
        [InlineKeyboardButton("📋 View My Keys",  callback_data="res_view")],
    ])
    if update.callback_query:
        await update.callback_query.edit_message_text(msg, reply_markup=keyboard, parse_mode="HTML")
    else:
        await update.message.reply_text(msg, reply_markup=keyboard, parse_mode="HTML")


# ── Main callback router ───────────────────────────────────────────────────────
async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id
    data = query.data

    # ── Navigation ──────────────────────────────────────────────────────────
    if data == "admin_panel":
        if not is_admin(user_id):
            await query.edit_message_text("❌ Not authorized.")
            return ConversationHandler.END
        await show_admin_panel(update, context)
        return ConversationHandler.END

    if data == "reseller_panel":
        reseller = db.get_reseller(user_id)
        if is_admin(user_id):
            await show_admin_panel(update, context)
        elif reseller:
            await show_reseller_panel(update, context, reseller)
        else:
            await query.edit_message_text("❌ Not authorized.")
        return ConversationHandler.END

    # ── Admin: Create Key ────────────────────────────────────────────────────
    if data == "admin_create_key":
        if not is_admin(user_id):
            await query.edit_message_text("❌ Not authorized.")
            return ConversationHandler.END
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("1 Day",      callback_data="akey_dur_1"),
             InlineKeyboardButton("7 Days",     callback_data="akey_dur_7")],
            [InlineKeyboardButton("31 Days",    callback_data="akey_dur_31"),
             InlineKeyboardButton("Lifetime",   callback_data="akey_dur_0")],
            [InlineKeyboardButton("⬅️ Back",    callback_data="admin_panel")],
        ])
        await query.edit_message_text(
            "🔑 *Create Key (Admin)*\n\nSelect duration — no credit cost:",
            reply_markup=keyboard,
            parse_mode="Markdown"
        )
        return ADMIN_CREATE_KEY_DUR

    if data.startswith("akey_dur_"):
        if not is_admin(user_id):
            return ConversationHandler.END
        days = int(data.replace("akey_dur_", ""))
        context.user_data["akey_days"] = days
        dur_text = f"{days} day(s)" if days > 0 else "Lifetime"
        await query.edit_message_text(
            f"🏷 *Key Label (optional)*\n\nDuration: {dur_text}\n\nSend a label for this key, or `-` to skip:",
            parse_mode="Markdown"
        )
        return ADMIN_CREATE_KEY_LABEL

    # ── Admin: Add/Remove Reseller ───────────────────────────────────────────
    if data == "admin_add_reseller":
        if not is_admin(user_id):
            await query.edit_message_text("❌ Not authorized.")
            return ConversationHandler.END
        await query.edit_message_text(
            "➕ *Add Reseller*\n\nSend the Telegram user ID of the new reseller:\n_(They can get it from @userinfobot)_",
            parse_mode="Markdown"
        )
        return ADMIN_ADD_RESELLER

    if data == "admin_remove_reseller":
        if not is_admin(user_id):
            await query.edit_message_text("❌ Not authorized.")
            return ConversationHandler.END
        resellers = db.list_resellers()
        if not resellers:
            await query.edit_message_text("❌ No resellers found.", reply_markup=back_btn("admin_panel"))
            return ConversationHandler.END
        buttons = [[InlineKeyboardButton(
            f"🗑 {r.username or r.telegram_id} ({r.balance:.0f} cr)",
            callback_data=f"do_rem_reseller_{r.telegram_id}"
        )] for r in resellers]
        buttons.append([InlineKeyboardButton("⬅️ Back", callback_data="admin_panel")])
        await query.edit_message_text(
            "🗑 *Remove Reseller* — select one:",
            reply_markup=InlineKeyboardMarkup(buttons),
            parse_mode="Markdown"
        )
        return ADMIN_REMOVE_RESELLER

    if data.startswith("do_rem_reseller_"):
        if not is_admin(user_id):
            return ConversationHandler.END
        tid = int(data.replace("do_rem_reseller_", ""))
        r = db.get_reseller(tid)
        db.remove_reseller(tid)
        label = r.username or str(tid) if r else str(tid)
        await query.edit_message_text(
            f"✅ Reseller `{label}` removed.",
            reply_markup=back_btn("admin_panel"),
            parse_mode="Markdown"
        )
        return ConversationHandler.END

    # ── Admin: Balance ───────────────────────────────────────────────────────
    if data == "admin_add_bal":
        if not is_admin(user_id):
            await query.edit_message_text("❌ Not authorized.")
            return ConversationHandler.END
        resellers = db.list_resellers()
        if not resellers:
            await query.edit_message_text("❌ No resellers found.", reply_markup=back_btn("admin_panel"))
            return ConversationHandler.END
        buttons = [[InlineKeyboardButton(
            f"{r.username or r.telegram_id} — {r.balance:.0f} cr",
            callback_data=f"sel_add_bal_{r.telegram_id}"
        )] for r in resellers]
        buttons.append([InlineKeyboardButton("⬅️ Back", callback_data="admin_panel")])
        await query.edit_message_text(
            "💰 *Add Balance* — select reseller:",
            reply_markup=InlineKeyboardMarkup(buttons),
            parse_mode="Markdown"
        )
        return ADMIN_SELECT_ADD_BAL

    if data.startswith("sel_add_bal_"):
        if not is_admin(user_id):
            return ConversationHandler.END
        tid = int(data.replace("sel_add_bal_", ""))
        context.user_data["bal_target"] = tid
        r = db.get_reseller(tid)
        await query.edit_message_text(
            f"💰 *Add Balance to {r.username or tid}*\n"
            f"Current: `{r.balance:.0f} credits`\n\nSend amount to add:",
            parse_mode="Markdown"
        )
        return ADMIN_ENTER_ADD_BAL

    if data == "admin_rem_bal":
        if not is_admin(user_id):
            await query.edit_message_text("❌ Not authorized.")
            return ConversationHandler.END
        resellers = db.list_resellers()
        if not resellers:
            await query.edit_message_text("❌ No resellers found.", reply_markup=back_btn("admin_panel"))
            return ConversationHandler.END
        buttons = [[InlineKeyboardButton(
            f"{r.username or r.telegram_id} — {r.balance:.0f} cr",
            callback_data=f"sel_rem_bal_{r.telegram_id}"
        )] for r in resellers]
        buttons.append([InlineKeyboardButton("⬅️ Back", callback_data="admin_panel")])
        await query.edit_message_text(
            "💸 *Remove Balance* — select reseller:",
            reply_markup=InlineKeyboardMarkup(buttons),
            parse_mode="Markdown"
        )
        return ADMIN_SELECT_REM_BAL

    if data.startswith("sel_rem_bal_"):
        if not is_admin(user_id):
            return ConversationHandler.END
        tid = int(data.replace("sel_rem_bal_", ""))
        context.user_data["bal_target"] = tid
        r = db.get_reseller(tid)
        await query.edit_message_text(
            f"💸 *Remove Balance from {r.username or tid}*\n"
            f"Current: `{r.balance:.0f} credits`\n\nSend amount to remove:",
            parse_mode="Markdown"
        )
        return ADMIN_ENTER_REM_BAL

    # ── Admin: View Resellers / Stats / Keys ─────────────────────────────────
    if data == "admin_view_resellers":
        if not is_admin(user_id):
            await query.edit_message_text("❌ Not authorized.")
            return ConversationHandler.END
        resellers = db.list_resellers()
        if not resellers:
            text = f"{CE_RESELLER} No resellers yet."
        else:
            lines = [f"{CE_RESELLER} <b>Resellers</b>\n"]
            for r in resellers:
                label = f"@{r.username}" if r.username else str(r.telegram_id)
                lines.append(f"• {label}\n  ID: <code>{r.telegram_id}</code> | Balance: <code>{r.balance:.0f} cr</code>")
            text = "\n".join(lines)
        await query.edit_message_text(text, reply_markup=back_btn("admin_panel"), parse_mode="HTML")
        return ConversationHandler.END

    if data == "admin_all_keys":
        if not is_admin(user_id):
            await query.edit_message_text("❌ Not authorized.")
            return ConversationHandler.END
        keys = db.list_all_keys(limit=20)
        if not keys:
            text = f"{CE_KEYS} No keys found."
        else:
            lines = [f"{CE_STATS} <b>All Keys (last 20)</b>\n"]
            for k in keys:
                icon = CE_ACTIVE if not k.banned and not (k.expires_at and datetime.utcnow() > k.expires_at) else (CE_BANNED if k.banned else CE_EXPIRED)
                exp = k.expires_at.strftime("%Y-%m-%d") if k.expires_at else "∞"
                hwid = "🔗" if k.hwid else "🔓"
                by = f"by <code>{k.created_by}</code>" if k.created_by else "by admin"
                lines.append(f"{icon} {CE_KEYVAL} <code>{k.key_value}</code> {hwid} Exp:{exp} {by}")
            text = "\n".join(lines)
        await query.edit_message_text(text, reply_markup=back_btn("admin_panel"), parse_mode="HTML")
        return ConversationHandler.END

    if data == "admin_stats":
        if not is_admin(user_id):
            await query.edit_message_text("❌ Not authorized.")
            return ConversationHandler.END
        stats = db.get_stats()
        text = (
            f"{CE_STATS} <b>Statistics</b>\n\n"
            f"{CE_ADMIN} Admins: <code>{stats['admins']}</code>\n"
            f"{CE_RESELLER} Resellers: <code>{stats['resellers']}</code>\n"
            f"{CE_KEYS} Total Keys: <code>{stats['total']}</code>\n"
            f"{CE_ACTIVE} Active: <code>{stats['active']}</code>\n"
            f"{CE_BANNED} Banned: <code>{stats['banned']}</code>\n"
            f"{CE_EXPIRED} Expired: <code>{stats['expired']}</code>\n"
        )
        await query.edit_message_text(text, reply_markup=back_btn("admin_panel"), parse_mode="HTML")
        return ConversationHandler.END

    # ── Admin: Manage Admins ─────────────────────────────────────────────────
    if data == "admin_add_admin":
        if not is_admin(user_id):
            await query.edit_message_text("❌ Not authorized.")
            return ConversationHandler.END
        await query.edit_message_text(
            "👤 *Add Admin*\n\nSend the Telegram user ID of the new admin:\n_(They can get it from @userinfobot)_",
            parse_mode="Markdown"
        )
        return ADMIN_ADD_ADMIN

    if data == "admin_remove_admin":
        if not is_admin(user_id):
            await query.edit_message_text("❌ Not authorized.")
            return ConversationHandler.END
        admins = db.list_admins()
        removable = [a for a in admins if a.telegram_id not in OWNER_IDS]
        if not removable:
            await query.edit_message_text(
                "❌ No removable admins.\n_(Owner IDs from env cannot be removed here)_",
                reply_markup=back_btn("admin_panel"),
                parse_mode="Markdown"
            )
            return ConversationHandler.END
        buttons = [[InlineKeyboardButton(
            f"❌ {a.username or a.telegram_id}",
            callback_data=f"do_rem_admin_{a.telegram_id}"
        )] for a in removable]
        buttons.append([InlineKeyboardButton("⬅️ Back", callback_data="admin_panel")])
        await query.edit_message_text(
            "❌ *Remove Admin* — select one:",
            reply_markup=InlineKeyboardMarkup(buttons),
            parse_mode="Markdown"
        )
        return ADMIN_REMOVE_ADMIN

    if data.startswith("do_rem_admin_"):
        if not is_admin(user_id):
            return ConversationHandler.END
        tid = int(data.replace("do_rem_admin_", ""))
        if tid in OWNER_IDS:
            await query.edit_message_text("❌ Cannot remove owner admins.", reply_markup=back_btn("admin_panel"))
            return ConversationHandler.END
        a = db.get_admin(tid)
        db.remove_admin(tid)
        label = a.username or str(tid) if a else str(tid)
        await query.edit_message_text(
            f"✅ Admin `{label}` removed.",
            reply_markup=back_btn("admin_panel"),
            parse_mode="Markdown"
        )
        return ConversationHandler.END

    if data == "admin_view_admins":
        if not is_admin(user_id):
            await query.edit_message_text("❌ Not authorized.")
            return ConversationHandler.END
        admins = db.list_admins()
        owner_lines = [f"• `{oid}` (owner)" for oid in OWNER_IDS]
        db_lines = []
        for a in admins:
            if a.telegram_id not in OWNER_IDS:
                label = f"@{a.username}" if a.username else str(a.telegram_id)
                db_lines.append(f"• {label} | `{a.telegram_id}`")
        all_lines = owner_lines + db_lines
        text = "👤 *Admins*\n\n" + ("\n".join(all_lines) if all_lines else "None")
        await query.edit_message_text(text, reply_markup=back_btn("admin_panel"), parse_mode="Markdown")
        return ConversationHandler.END

    # ── Reseller: Generate Key ────────────────────────────────────────────────
    if data == "res_gen":
        reseller = db.get_reseller(user_id)
        if not reseller:
            await query.edit_message_text("❌ Not authorized.")
            return ConversationHandler.END
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("1 Day — 2 cr",      callback_data="gen_dur_1"),
             InlineKeyboardButton("7 Days — 5 cr",     callback_data="gen_dur_7")],
            [InlineKeyboardButton("31 Days — 8 cr",    callback_data="gen_dur_31"),
             InlineKeyboardButton("Lifetime — 20 cr",  callback_data="gen_dur_0")],
            [InlineKeyboardButton("⬅️ Back",            callback_data="reseller_panel")],
        ])
        await query.edit_message_text(
            f"🔑 *Generate Key*\n\nBalance: `{reseller.balance:.0f} credits`\n\nSelect duration:",
            reply_markup=keyboard,
            parse_mode="Markdown"
        )
        return RESELLER_GEN_DURATION

    if data.startswith("gen_dur_"):
        reseller = db.get_reseller(user_id)
        if not reseller:
            return ConversationHandler.END
        days = int(data.replace("gen_dur_", ""))
        cost = KEY_COSTS.get(days, 0)
        if reseller.balance < cost:
            await query.edit_message_text(
                f"❌ *Insufficient Credits*\n\nNeed `{cost} cr`, have `{reseller.balance:.0f} cr`.\n\nContact admin to top up.",
                reply_markup=back_btn("reseller_panel"),
                parse_mode="Markdown"
            )
            return ConversationHandler.END
        if not db.deduct_reseller_balance(user_id, cost):
            await query.edit_message_text("❌ Failed to deduct. Try again.")
            return ConversationHandler.END

        key_val = generate_key()
        expires_at = datetime.utcnow() + timedelta(days=days) if days > 0 else None
        username = query.from_user.username or query.from_user.first_name or str(user_id)
        db.create_key(key_val, expires_at=expires_at, label=username, created_by=user_id)
        reseller_after = db.get_reseller(user_id)
        dur_text = f"{days} day(s)" if days > 0 else "Lifetime"
        exp_text = expires_at.strftime("%Y-%m-%d") if expires_at else "Never (Lifetime)"

        await query.edit_message_text(
            f"✅ *Key Generated!*\n\n"
            f"`{key_val}`\n\n"
            f"Duration: {dur_text}\n"
            f"Expires: `{exp_text}`\n"
            f"Cost: `{cost} cr`  |  Remaining: `{reseller_after.balance:.0f} cr`",
            reply_markup=back_btn("reseller_panel"),
            parse_mode="Markdown"
        )
        await notify_admins(
            query.bot,
            f"🔑 *New Key Generated*\n\n"
            f"Reseller: @{username} (`{user_id}`)\n"
            f"Key: `{key_val}`\n"
            f"Duration: {dur_text} | Cost: {cost} cr\n"
            f"Remaining balance: {reseller_after.balance:.0f} cr"
        )
        return ConversationHandler.END

    # ── Reseller: Other actions ───────────────────────────────────────────────
    if data == "res_ban":
        if not db.is_reseller(user_id):
            await query.edit_message_text("❌ Not authorized.")
            return ConversationHandler.END
        await query.edit_message_text("🚫 *Ban Key*\n\nSend the key to ban:", parse_mode="Markdown")
        return RESELLER_BAN_KEY

    if data == "res_reset":
        if not db.is_reseller(user_id):
            await query.edit_message_text("❌ Not authorized.")
            return ConversationHandler.END
        await query.edit_message_text("🔄 *Reset HWID*\n\nSend the key to unlink from its device:", parse_mode="Markdown")
        return RESELLER_RESET_KEY

    if data == "res_check":
        if not db.is_reseller(user_id):
            await query.edit_message_text("❌ Not authorized.")
            return ConversationHandler.END
        await query.edit_message_text("🔍 *Check Key*\n\nSend the key to check:", parse_mode="Markdown")
        return RESELLER_CHECK_KEY

    if data == "res_view":
        if not db.is_reseller(user_id):
            await query.edit_message_text("❌ Not authorized.")
            return ConversationHandler.END
        keys = db.list_keys_by_reseller(user_id, limit=20)
        if not keys:
            text = f"{CE_KEYS} You have not generated any keys yet."
        else:
            lines = [f"{CE_KEYS} <b>Your Keys ({len(keys)})</b>\n"]
            for k in keys:
                icon = CE_ACTIVE if not k.banned and not (k.expires_at and datetime.utcnow() > k.expires_at) else (CE_BANNED if k.banned else CE_EXPIRED)
                exp = k.expires_at.strftime("%Y-%m-%d") if k.expires_at else "∞"
                hwid = "🔗" if k.hwid else "🔓"
                lines.append(f"{icon} {CE_KEYVAL} <code>{k.key_value}</code> {hwid} Exp:{exp}")
            text = "\n".join(lines)
        await query.edit_message_text(text, reply_markup=back_btn("reseller_panel"), parse_mode="HTML")
        return ConversationHandler.END

    return ConversationHandler.END


# ── Admin message handlers ─────────────────────────────────────────────────────
async def handle_admin_add_reseller(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END
    try:
        tid = int(update.message.text.strip())
    except ValueError:
        await update.message.reply_text("❌ Invalid ID. Send a numeric Telegram user ID:")
        return ADMIN_ADD_RESELLER
    if db.get_reseller(tid):
        await update.message.reply_text(
            f"⚠️ `{tid}` is already a reseller.",
            reply_markup=back_btn("admin_panel"), parse_mode="Markdown"
        )
        return ConversationHandler.END
    db.add_reseller(tid)
    await update.message.reply_text(
        f"✅ *Reseller Added*\n\nID: `{tid}`\nStarting balance: 0 credits",
        reply_markup=back_btn("admin_panel"), parse_mode="Markdown"
    )
    try:
        await context.bot.send_message(
            chat_id=tid,
            text="✅ You have been added as a reseller!\n\nSend /start to open your panel."
        )
    except Exception:
        pass
    return ConversationHandler.END


async def handle_admin_enter_add_bal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END
    try:
        amount = float(update.message.text.strip())
        if amount <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text("❌ Enter a positive number:")
        return ADMIN_ENTER_ADD_BAL
    tid = context.user_data.get("bal_target")
    new_bal = db.add_reseller_balance(tid, amount)
    r = db.get_reseller(tid)
    label = r.username or str(tid) if r else str(tid)
    await update.message.reply_text(
        f"✅ *Balance Added*\n\nReseller: `{label}`\nAdded: `{amount:.0f} cr`\nNew balance: `{new_bal:.0f} cr`",
        reply_markup=back_btn("admin_panel"), parse_mode="Markdown"
    )
    try:
        await context.bot.send_message(
            chat_id=tid,
            text=f"💰 *Balance Added!*\n\n+{amount:.0f} credits added.\nNew balance: `{new_bal:.0f} credits`",
            parse_mode="Markdown"
        )
    except Exception:
        pass
    return ConversationHandler.END


async def handle_admin_enter_rem_bal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END
    try:
        amount = float(update.message.text.strip())
        if amount <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text("❌ Enter a positive number:")
        return ADMIN_ENTER_REM_BAL
    tid = context.user_data.get("bal_target")
    new_bal = db.remove_reseller_balance(tid, amount)
    r = db.get_reseller(tid)
    label = r.username or str(tid) if r else str(tid)
    await update.message.reply_text(
        f"✅ *Balance Removed*\n\nReseller: `{label}`\nRemoved: `{amount:.0f} cr`\nNew balance: `{new_bal:.0f} cr`",
        reply_markup=back_btn("admin_panel"), parse_mode="Markdown"
    )
    try:
        await context.bot.send_message(
            chat_id=tid,
            text=f"💸 Balance adjusted.\nNew balance: `{new_bal:.0f} credits`",
            parse_mode="Markdown"
        )
    except Exception:
        pass
    return ConversationHandler.END


async def handle_admin_create_key_label(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END
    label = update.message.text.strip()
    if label == "-":
        label = ""
    days = context.user_data.get("akey_days", 0)
    key_val = generate_key()
    expires_at = datetime.utcnow() + timedelta(days=days) if days > 0 else None
    db.create_key(key_val, expires_at=expires_at, label=label, created_by=update.effective_user.id)
    dur_text = f"{days} day(s)" if days > 0 else "Lifetime"
    exp_text = expires_at.strftime("%Y-%m-%d") if expires_at else "Never (Lifetime)"
    await update.message.reply_text(
        f"✅ *Key Created!*\n\n"
        f"`{key_val}`\n\n"
        f"Duration: {dur_text}\n"
        f"Expires: `{exp_text}`\n"
        f"Label: `{label or 'None'}`",
        reply_markup=back_btn("admin_panel"),
        parse_mode="Markdown"
    )
    return ConversationHandler.END


async def handle_admin_add_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return ConversationHandler.END
    try:
        tid = int(update.message.text.strip())
    except ValueError:
        await update.message.reply_text("❌ Invalid ID. Send a numeric Telegram user ID:")
        return ADMIN_ADD_ADMIN
    if db.is_db_admin(tid) or tid in OWNER_IDS:
        await update.message.reply_text(
            f"⚠️ `{tid}` is already an admin.",
            reply_markup=back_btn("admin_panel"), parse_mode="Markdown"
        )
        return ConversationHandler.END
    db.add_admin(tid)
    await update.message.reply_text(
        f"✅ *Admin Added*\n\nID: `{tid}`\nThey can now use the admin panel.",
        reply_markup=back_btn("admin_panel"), parse_mode="Markdown"
    )
    try:
        await context.bot.send_message(
            chat_id=tid,
            text="✅ You have been added as an admin!\n\nSend /start to open the admin panel."
        )
    except Exception:
        pass
    return ConversationHandler.END


# ── Reseller message handlers ──────────────────────────────────────────────────
async def handle_reseller_ban_key(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if not db.is_reseller(user_id):
        return ConversationHandler.END
    key_val = update.message.text.strip()
    key = db.get_key(key_val)
    if not key:
        await update.message.reply_text("❌ Key not found.", reply_markup=back_btn("reseller_panel"))
        return ConversationHandler.END
    if key.created_by != user_id:
        await update.message.reply_text("❌ You can only manage keys you generated.", reply_markup=back_btn("reseller_panel"))
        return ConversationHandler.END
    db.ban_key(key_val)
    await update.message.reply_text(
        f"🚫 *Key Banned*\n\n`{key_val}`",
        reply_markup=back_btn("reseller_panel"), parse_mode="Markdown"
    )
    return ConversationHandler.END


async def handle_reseller_reset_key(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if not db.is_reseller(user_id):
        return ConversationHandler.END
    key_val = update.message.text.strip()
    key = db.get_key(key_val)
    if not key:
        await update.message.reply_text("❌ Key not found.", reply_markup=back_btn("reseller_panel"))
        return ConversationHandler.END
    if key.created_by != user_id:
        await update.message.reply_text("❌ You can only manage keys you generated.", reply_markup=back_btn("reseller_panel"))
        return ConversationHandler.END
    db.reset_hwid(key_val)
    await update.message.reply_text(
        f"🔄 *HWID Reset*\n\n`{key_val}`\nDevice unlinked.",
        reply_markup=back_btn("reseller_panel"), parse_mode="Markdown"
    )
    return ConversationHandler.END


async def handle_reseller_check_key(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if not db.is_reseller(user_id):
        return ConversationHandler.END
    key_val = update.message.text.strip()
    key = db.get_key(key_val)
    if not key:
        await update.message.reply_text("❌ Key not found.", reply_markup=back_btn("reseller_panel"))
        return ConversationHandler.END
    if key.created_by != user_id:
        await update.message.reply_text("❌ You can only check keys you generated.", reply_markup=back_btn("reseller_panel"))
        return ConversationHandler.END
    icon = key_status_emoji(key)
    status = "Banned" if key.banned else ("Expired" if key.expires_at and datetime.utcnow() > key.expires_at else "Active")
    exp = key.expires_at.strftime("%Y-%m-%d %H:%M UTC") if key.expires_at else "Never (Lifetime)"
    hwid_info = f"`{key.hwid[:24]}...`" if key.hwid else "Not bound"
    created = key.created_at.strftime("%Y-%m-%d %H:%M UTC")
    await update.message.reply_text(
        f"🔍 *Key Info*\n\n"
        f"Key: `{key.key_value}`\n"
        f"Status: {icon} {status}\n"
        f"HWID: {hwid_info}\n"
        f"Expires: `{exp}`\n"
        f"Created: `{created}`",
        reply_markup=back_btn("reseller_panel"), parse_mode="Markdown"
    )
    return ConversationHandler.END


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    uid = update.effective_user.id
    cb = "admin_panel" if is_admin(uid) else "reseller_panel"
    await update.message.reply_text("❌ Cancelled.", reply_markup=back_btn(cb))
    return ConversationHandler.END


# ── Build app ─────────────────────────────────────────────────────────────────
def build_app():
    application = Application.builder().token(BOT_TOKEN).build()
    conv = ConversationHandler(
        entry_points=[
            CommandHandler("start", start),
            CallbackQueryHandler(button_handler),
        ],
        states={
            ADMIN_ADD_RESELLER:    [MessageHandler(filters.TEXT & ~filters.COMMAND, handle_admin_add_reseller)],
            ADMIN_SELECT_ADD_BAL:  [CallbackQueryHandler(button_handler)],
            ADMIN_ENTER_ADD_BAL:   [MessageHandler(filters.TEXT & ~filters.COMMAND, handle_admin_enter_add_bal)],
            ADMIN_SELECT_REM_BAL:  [CallbackQueryHandler(button_handler)],
            ADMIN_ENTER_REM_BAL:   [MessageHandler(filters.TEXT & ~filters.COMMAND, handle_admin_enter_rem_bal)],
            ADMIN_REMOVE_RESELLER: [CallbackQueryHandler(button_handler)],
            ADMIN_ADD_ADMIN:       [MessageHandler(filters.TEXT & ~filters.COMMAND, handle_admin_add_admin)],
            ADMIN_REMOVE_ADMIN:    [CallbackQueryHandler(button_handler)],
            ADMIN_CREATE_KEY_DUR:  [CallbackQueryHandler(button_handler)],
            ADMIN_CREATE_KEY_LABEL:[MessageHandler(filters.TEXT & ~filters.COMMAND, handle_admin_create_key_label)],
            RESELLER_GEN_DURATION: [CallbackQueryHandler(button_handler)],
            RESELLER_BAN_KEY:      [MessageHandler(filters.TEXT & ~filters.COMMAND, handle_reseller_ban_key)],
            RESELLER_RESET_KEY:    [MessageHandler(filters.TEXT & ~filters.COMMAND, handle_reseller_reset_key)],
            RESELLER_CHECK_KEY:    [MessageHandler(filters.TEXT & ~filters.COMMAND, handle_reseller_check_key)],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
        per_user=True,
        per_chat=True,
        allow_reentry=True,
    )
    application.add_handler(conv)
    return application


# ── Run ────────────────────────────────────────────────────────────────────────
async def run_api():
    config = uvicorn.Config(api, host="0.0.0.0", port=int(os.environ.get("PORT", 8000)), log_level="warning")
    server = uvicorn.Server(config)
    await server.serve()


async def run_bot():
    application = build_app()
    await application.initialize()
    await application.start()
    await application.updater.start_polling(drop_pending_updates=True)
    logger.info("✅ Bot started and polling.")
    try:
        await asyncio.Event().wait()
    finally:
        await application.updater.stop()
        await application.stop()
        await application.shutdown()


async def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is not set.")
    if not OWNER_IDS:
        raise RuntimeError("OWNER_IDS is not set.")
    db.init(seed_admin_ids=OWNER_IDS)
    logger.info("✅ Database initialized.")
    await asyncio.gather(run_api(), run_bot())


if __name__ == "__main__":
    asyncio.run(main())
