import asyncio
import logging
import os
import re
from urllib.parse import urlparse

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import Message, CallbackQuery, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder
import aiosqlite
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl.functions.messages import ImportChatInviteRequest, CheckChatInviteRequest
from telethon.tl.types import ChatInviteAlready
from telethon.utils import get_peer_id
from pytgcalls import PyTgCalls

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
DB_PATH = os.getenv("DB_PATH", "/data/solenler.db")

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("solenler")
bot = Bot(BOT_TOKEN)
dp = Dispatcher()
user_client = None
call_engine = None
active_chat_id = None
call_lock = asyncio.Lock()


def panel():
    kb = InlineKeyboardBuilder()
    kb.row(
        InlineKeyboardButton(text="🎙 KATIL", callback_data="voice_join"),
        InlineKeyboardButton(text="🚪 AYRIL", callback_data="voice_leave"),
    )
    kb.row(InlineKeyboardButton(text="👑 YÖNETİCİ MODU", callback_data="admin_mode"))
    kb.row(InlineKeyboardButton(text="🧠 BOT HAFIZA", callback_data="memory_help"))
    return kb.as_markup()


def is_admin(user_id: int) -> bool:
    return ADMIN_ID != 0 and user_id == ADMIN_ID


def normalize_target(raw: str) -> str:
    """Accept numeric Telegram chat IDs and t.me public/private invite links."""
    value = raw.strip()
    if re.fullmatch(r"-100\d{5,}", value) or re.fullmatch(r"-?\d{5,}", value):
        return value
    if value.startswith("@") and re.fullmatch(r"@[A-Za-z0-9_]{5,}", value):
        return value
    if not re.match(r"^https?://", value, re.I):
        value = "https://" + value
    parsed = urlparse(value)
    if parsed.netloc.lower() not in {"t.me", "www.t.me", "telegram.me", "www.telegram.me"}:
        raise ValueError("Yalnızca Telegram grup ID'si veya t.me bağlantısı kabul edilir.")
    path = parsed.path.strip("/")
    if not path:
        raise ValueError("Telegram bağlantısı eksik.")
    if path.startswith("+") or path.startswith("joinchat/"):
        return "https://t.me/" + path
    username = path.split("/")[0]
    if username in {"c", "addstickers", "share"} or not re.fullmatch(r"[A-Za-z0-9_]{5,}", username):
        raise ValueError("Bu bağlantı bir grup kullanıcı adı veya davet bağlantısı gibi görünmüyor.")
    return "@" + username


async def init_db():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                user_name TEXT NOT NULL,
                note TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)
        await db.commit()


async def set_setting(key: str, value: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        await db.commit()


async def get_setting(key: str):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT value FROM settings WHERE key=?", (key,))
        row = await cur.fetchone()
        return row[0] if row else None


async def resolve_target_with_telethon(target: str):
    """Resolve a configured group using the persistent MTProto user session."""
    if user_client is None:
        raise RuntimeError("Telegram kullanıcı oturumu başlatılmamış.")

    if target.startswith("https://t.me/+") or "joinchat/" in target:
        invite_hash = target.rsplit("/", 1)[-1].lstrip("+")
        invite_info = await user_client(CheckChatInviteRequest(invite_hash))
        if isinstance(invite_info, ChatInviteAlready):
            entity = invite_info.chat
        else:
            updates = await user_client(ImportChatInviteRequest(invite_hash))
            chats = getattr(updates, "chats", []) or []
            if not chats:
                raise RuntimeError("Davet kabul edildi ancak grup bilgisi alınamadı.")
            entity = chats[0]
    elif target.startswith("@"):
        entity = await user_client.get_entity(target[1:])
    else:
        wanted_id = int(target)
        entity = None
        async for dialog in user_client.iter_dialogs():
            if get_peer_id(dialog.entity) == wanted_id:
                entity = dialog.entity
                break
        if entity is None:
            raise RuntimeError(
                "Grup oturum hesabının sohbet listesinde bulunamadı. "
                "Sesli sohbet hesabını gruba ekle ve tekrar dene."
            )

    title = getattr(entity, "title", None) or getattr(entity, "username", None) or str(target)
    return entity, title, get_peer_id(entity)


@dp.message(CommandStart())
async def start(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer("Bu yönetim panelini kullanma yetkin yok.")
        return
    target = await get_setting("target_group")
    target_text = target or "Henüz belirlenmedi"
    await message.answer(
        "🤖 Şölenler GPT yönetim paneli\\n"
        f"🎯 Hedef: {target_text}\\n\\n"
        "Grup ID'si veya Telegram davet bağlantısı kaydedebilirsin.",
        reply_markup=panel(),
    )


@dp.callback_query(F.data == "voice_join")
async def voice_join(call: CallbackQuery):
    global active_chat_id
    if not is_admin(call.from_user.id):
        await call.answer("Yetkin yok.", show_alert=True)
        return
    target = await get_setting("target_group")
    if not target:
        await call.answer("Önce /setgroup ile grup ID'si veya bağlantısı ayarla.", show_alert=True)
        return
    if call_engine is None:
        await call.answer("Ses motoru başlatılmamış. Railway loglarını kontrol et.", show_alert=True)
        return

    await call.answer("Sesli sohbete bağlanılıyor…")
    try:
        async with call_lock:
            entity, title, chat_id = await resolve_target_with_telethon(target)
            if active_chat_id == chat_id:
                await call.message.answer(f"ℹ️ Zaten bu sesli sohbetteyim: {title}")
                return
            if active_chat_id is not None and active_chat_id != chat_id:
                raise RuntimeError(
                    "Başka bir sesli sohbette zaten bağlıyım. Önce AYRIL butonunu kullan."
                )

            # PyTgCalls supports play(chat_id, stream=None): join without sending
            # a media file. This makes the account join silently as a listener.
            await call_engine.play(chat_id)
            active_chat_id = chat_id

        await call.message.answer(
            f"✅ Sesli sohbete katıldım!\\n"
            f"🎯 Grup: {title}\\n"
            f"🆔 Grup ID: {chat_id}\\n"
            "🔇 Şu an sessiz dinleyici modundayım; henüz Gemini konuşma/ses işleme "
            "bağlantısı eklenmedi."
        )
    except Exception as exc:
        log.exception("Voice chat join failed")
        await call.message.answer(
            "⚠️ Sesli sohbete katılamadım.\\n"
            f"Hata: {type(exc).__name__}: {exc}\\n\\n"
            "Sesli sohbetin hâlâ açık olduğunu ve kullanıcı hesabının grupta "
            "bulunduğunu kontrol et."
        )


@dp.callback_query(F.data == "voice_leave")
async def voice_leave(call: CallbackQuery):
    global active_chat_id
    if not is_admin(call.from_user.id):
        await call.answer("Yetkin yok.", show_alert=True)
        return
    if call_engine is None or active_chat_id is None:
        await call.answer("Şu anda bağlı olduğum bir sesli sohbet yok.", show_alert=True)
        return
    await call.answer("Sesli sohbetten ayrılıyorum…")
    try:
        async with call_lock:
            chat_id = active_chat_id
            await call_engine.leave_call(chat_id)
            active_chat_id = None
        await call.message.answer("🚪 Tamam efendim, sesli sohbetten ayrıldım.")
    except Exception as exc:
        log.exception("Voice chat leave failed")
        await call.message.answer(f"⚠️ Ayrılma işlemi başarısız: {type(exc).__name__}: {exc}")


@dp.callback_query(F.data == "admin_mode")
async def admin_mode(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Yetkin yok.", show_alert=True)
        return
    current = await get_setting("admin_only")
    new_value = "0" if current == "1" else "1"
    await set_setting("admin_only", new_value)
    state = "AÇIK — yalnızca yöneticiye cevap verecek." if new_value == "1" else "KAPALI — normal konuşma modu."
    await call.message.answer("👑 Yönetici modu: " + state)
    await call.answer()


@dp.callback_query(F.data == "memory_help")
async def memory_help(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Yetkin yok.", show_alert=True)
        return
    await call.message.answer(
        "🧠 Hafıza komutları:\\n"
        "/memory_add KİŞİ_ID | Hatırlanacak bilgi\\n"
        "/memory_list KİŞİ_ID\\n"
        "/memory_clear KİŞİ_ID\\n\\n"
        "Örnek: /memory_add 123456 | Kahveyi şekersiz seviyor"
    )
    await call.answer()


@dp.message(Command("setgroup"))
async def set_group(message: Message):
    if not is_admin(message.from_user.id):
        return
    parts = message.text.split(maxsplit=1)
    if len(parts) != 2:
        await message.answer(
            "Kullanım örnekleri:\\n"
            "/setgroup -1001989415915\\n"
            "/setgroup https://t.me/grupadi\\n"
            "/setgroup https://t.me/+DavetKodu"
        )
        return
    try:
        target = normalize_target(parts[1])
    except ValueError as exc:
        await message.answer(f"❌ {exc}")
        return
    await set_setting("target_group", target)
    await message.answer(f"✅ Hedef kaydedildi: {target}\\nŞimdi KATIL butonuyla grup erişimini kontrol edebilirsin.")


@dp.message(Command("target"))
async def show_target(message: Message):
    if not is_admin(message.from_user.id):
        return
    target = await get_setting("target_group")
    await message.answer("🎯 Kayıtlı hedef: " + (target or "Yok"))


@dp.message(Command("memory_add"))
async def memory_add(message: Message):
    if not is_admin(message.from_user.id):
        return
    parts = message.text.split(maxsplit=1)
    if len(parts) != 2 or "|" not in parts[1]:
        await message.answer("Kullanım: /memory_add KİŞİ_ID | Hatırlanacak bilgi")
        return
    uid_text, note = parts[1].split("|", 1)
    try:
        uid = int(uid_text.strip())
    except ValueError:
        await message.answer("Kişi ID sayısal olmalı.")
        return
    note = note.strip()
    if not note:
        await message.answer("Hafıza bilgisi boş olamaz.")
        return
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO memories(user_id,user_name,note) VALUES(?,?,?)",
            (uid, str(uid), note),
        )
        await db.commit()
    await message.answer("🧠 Bilgi kalıcı hafızaya eklendi.")


@dp.message(Command("memory_list"))
async def memory_list(message: Message):
    if not is_admin(message.from_user.id):
        return
    parts = message.text.split(maxsplit=1)
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Kullanım: /memory_list KİŞİ_ID")
        return
    uid = int(parts[1])
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT id,note,created_at FROM memories WHERE user_id=? ORDER BY id DESC LIMIT 50",
            (uid,),
        )
        rows = await cur.fetchall()
    if not rows:
        await message.answer("Bu kişi için kayıtlı hafıza yok.")
        return
    lines = [f"#{r[0]} — {r[1]} ({r[2]})" for r in rows]
    await message.answer("🧠 Kayıtlı bilgiler:\\n" + "\\n".join(lines))


@dp.message(Command("memory_clear"))
async def memory_clear(message: Message):
    if not is_admin(message.from_user.id):
        return
    parts = message.text.split(maxsplit=1)
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Kullanım: /memory_clear KİŞİ_ID")
        return
    uid = int(parts[1])
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM memories WHERE user_id=?", (uid,))
        await db.commit()
    await message.answer("🗑 Bu kişinin hafızası temizlendi.")


async def main():
    global user_client, call_engine

    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN değişkeni eksik.")
    if not ADMIN_ID:
        raise RuntimeError("ADMIN_ID değişkeni eksik.")

    api_id = os.getenv("API_ID")
    api_hash = os.getenv("API_HASH")
    session_string = os.getenv("SESSION_STRING")
    if not (api_id and api_hash and session_string):
        raise RuntimeError(
            "API_ID, API_HASH ve SESSION_STRING Railway Variables içinde eksik."
        )

    await init_db()

    user_client = TelegramClient(
        StringSession(session_string),
        int(api_id),
        api_hash,
    )
    await user_client.start()
    if not await user_client.is_user_authorized():
        raise RuntimeError("SESSION_STRING yetkili bir Telegram oturumu değil.")

    call_engine = PyTgCalls(user_client)
    await call_engine.start()
    log.info("Telegram kullanıcı oturumu ve PyTgCalls ses motoru hazır.")

    try:
        await dp.start_polling(bot)
    finally:
        if active_chat_id is not None:
            try:
                await call_engine.leave_call(active_chat_id)
            except Exception:
                log.exception("Shutdown sırasında sesli sohbetten ayrılamadı.")
        await user_client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
