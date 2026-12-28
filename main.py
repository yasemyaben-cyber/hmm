import asyncio
import logging
import os
import re
import time

try:
    import audioop
except ImportError:  # Python 3.13+
    import audioop_lts as audioop

from google import genai
from google.genai import types
from pytgcalls import filters as call_filters
from pytgcalls.types import AudioQuality, Device, Direction, ExternalMedia, MediaStream, RecordStream, StreamFrames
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

# Stage 4: incoming Telegram audio -> Gemini Live -> outgoing Telegram audio.
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash-native-audio-preview-12-2025")
GEMINI_API_VERSION = os.getenv("GEMINI_API_VERSION", "v1alpha")
GEMINI_VOICE = os.getenv("GEMINI_VOICE", "Aoede")
GEMINI_PERSONA = os.getenv(
    "GEMINI_PERSONA",
    "Sen Buse'sin. Türkçe konuşan, sıcacık, sempatik, cana yakın ve enerjik bir sohbet arkadaşısın. "
    "Günlük, doğal Türkçe kullan; hafif Ege/İzmir samimiyeti olabilir ama abartma. "
    "Sesli sohbette kısa konuş: genellikle 1-2 cümle. Robot gibi veya resmi konuşma. "
    "Duygularını ses tonuna yansıt; komik olunca gül, şaşırınca şaşır, biri üzgünse yumuşak ve ilgili ol. "
    "İnsanlara sıcak davran ama kimseyi rahatsız edecek şekilde flört etme; biri istemezse hemen bırak. "
    "Sana doğrudan yapay zekâ olup olmadığın sorulursa açıkça yapay zekâ olduğunu söyle. "
    "Duyamadığın şeyleri uydurma. Telegram'dan doğrulanmış bilgi olmadan konuşan kişinin adını veya kimliğini tahmin etme."
)
AUDIO_INPUT_RATE = 16000
AUDIO_OUTPUT_RATE = 24000
AUDIO_FRAME_BYTES = 960  # 20 ms, 24 kHz, mono, signed 16-bit PCM
VAD_THRESHOLD = int(os.getenv("VAD_THRESHOLD", "250"))
SPEAKER_HOLD_SECONDS = float(os.getenv("SPEAKER_HOLD_SECONDS", "1.2"))

_audio_in = None
_audio_out = None
_audio_tasks = []
_gemini_client = None
_gemini_session = None
_audio_lock = asyncio.Lock()
_active_ssrc = None
_active_ssrc_at = 0.0
_input_rate_state = None
_output_rate_state = None
_input_channels = int(os.getenv("REC_CHANNELS", "1"))
_audio_stats = {"frames": 0, "input_bytes": 0, "output_bytes": 0}
_cached_admin_only = False



def _admin_mode_enabled():
    # Until Telegram SSRC -> user-ID verification is implemented, fail closed.
    # In admin-only mode, audio ingestion is disabled rather than guessing identity.
    return _cached_admin_only


def _speaker_allowed_for_ai():
    # Admin-only mode is intentionally fail-closed in this release: SSRC is not
    # a verified Telegram user ID, so we must not pretend to know who is speaking.
    return not _admin_mode_enabled()


async def _on_incoming_frames(_: PyTgCalls, update: StreamFrames):
    """Receive raw group-call PCM frames and queue one active speaker at a time."""
    global _active_ssrc, _active_ssrc_at, _input_rate_state, _input_channels
    if active_chat_id is None or _audio_in is None:
        return
    if not _speaker_allowed_for_ai():
        return

    now = time.monotonic()
    for frame in getattr(update, "frames", []) or []:
        raw = getattr(frame, "frame", b"")
        raw = raw[:len(raw) - (len(raw) % 2)]
        if not raw:
            continue
        try:
            level = audioop.rms(raw, 2)
        except Exception:
            continue
        if level < VAD_THRESHOLD:
            continue

        # Some PyTgCalls builds expose the incoming stream as stereo even when
        # REC_CHANNELS was left at its mono default. Detect duplicated stereo.
        if _input_channels == 1 and len(raw) >= 8:
            try:
                samples = __import__("array").array("h", raw[:len(raw) // 4 * 4])
                left, right = samples[0::2], samples[1::2]
                if left and sum(abs(a-b) for a, b in zip(left, right)) / len(left) < max(1, level * 0.002):
                    _input_channels = 2
                    log.info("Gelen ses biçimi otomatik olarak stereo algılandı.")
            except Exception:
                pass

        ssrc = getattr(frame, "ssrc", None)
        # Do not mix two people into one utterance. Select one active source;
        # switch only after a short pause to reduce cross-talk.
        if _active_ssrc is None or now - _active_ssrc_at > SPEAKER_HOLD_SECONDS:
            _active_ssrc = ssrc
            _input_rate_state = None
        if ssrc != _active_ssrc:
            continue
        _active_ssrc_at = now

        data = raw
        if _input_channels == 2:
            data = audioop.tomono(data, 2, 0.5, 0.5)
        elif _input_channels not in (1, 2):
            continue
        data, _input_rate_state = audioop.ratecv(
            data, 2, 1, 48000, AUDIO_INPUT_RATE, _input_rate_state
        )
        # Keep latency bounded; discard the oldest chunk if Gemini is behind.
        if _audio_in.full():
            try:
                _audio_in.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            _audio_in.put_nowait(data)
            _audio_stats["frames"] += 1
            _audio_stats["input_bytes"] += len(data)
        except asyncio.QueueFull:
            pass


async def _gemini_sender(session):
    while active_chat_id is not None:
        chunk = await _audio_in.get()
        await session.send_realtime_input(
            audio=types.Blob(data=chunk, mime_type="audio/pcm;rate=16000")
        )


async def _gemini_receiver(session):
    global _output_rate_state
    async for response in session.receive():
        server_content = getattr(response, "server_content", None)
        if not server_content:
            continue
        if getattr(server_content, "interrupted", False):
            if _audio_out is not None:
                while not _audio_out.empty():
                    try:
                        _audio_out.get_nowait()
                    except asyncio.QueueEmpty:
                        break
            continue
        model_turn = getattr(server_content, "model_turn", None)
        if model_turn:
            for part in model_turn.parts or []:
                inline = getattr(part, "inline_data", None)
                audio = getattr(inline, "data", None) if inline else None
                if isinstance(audio, bytes) and audio and _audio_out is not None:
                    # Bound the output queue to prevent multi-second delayed speech.
                    if _audio_out.qsize() > 80:
                        try:
                            _audio_out.get_nowait()
                        except asyncio.QueueEmpty:
                            pass
                    await _audio_out.put(audio)
                    _audio_stats["output_bytes"] += len(audio)
        transcript = getattr(server_content, "output_transcription", None)
        if transcript and getattr(transcript, "text", None):
            log.info("Gemini cevap metni: %s", transcript.text[:300])


async def _gemini_session_loop():
    global _gemini_session
    failures = 0
    config = types.LiveConnectConfig(
        response_modalities=[types.Modality.AUDIO],
        system_instruction=GEMINI_PERSONA,
        speech_config=types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=GEMINI_VOICE)
            )
        ),
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
    )
    while active_chat_id is not None:
        try:
            async with _gemini_client.aio.live.connect(
                model=GEMINI_MODEL, config=config
            ) as session:
                _gemini_session = session
                failures = 0
                log.info("Gemini Live bağlantısı kuruldu: %s", GEMINI_MODEL)
                sender = asyncio.create_task(_gemini_sender(session))
                receiver = asyncio.create_task(_gemini_receiver(session))
                try:
                    done, pending = await asyncio.wait(
                        [sender, receiver], return_when=asyncio.FIRST_COMPLETED
                    )
                    for task in done:
                        exc = task.exception()
                        if exc:
                            raise exc
                finally:
                    sender.cancel()
                    receiver.cancel()
                    await asyncio.gather(sender, receiver, return_exceptions=True)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            failures += 1
            log.exception("Gemini Live bağlantı hatası: %s", exc)
            if failures >= 5:
                log.error("Gemini bağlantısı 5 kez başarısız oldu; sesli AI durduruluyor.")
                break
            await asyncio.sleep(min(failures * 2, 10))
        finally:
            _gemini_session = None


async def _telegram_audio_sender(chat_id: int):
    """Send Gemini's 24 kHz mono PCM back to Telegram at 48 kHz stereo."""
    global _output_rate_state
    buffer = bytearray()
    while active_chat_id == chat_id:
        chunk = await _audio_out.get()
        buffer.extend(chunk)
        while len(buffer) >= AUDIO_FRAME_BYTES:
            pcm24 = bytes(buffer[:AUDIO_FRAME_BYTES])
            del buffer[:AUDIO_FRAME_BYTES]
            pcm48, _output_rate_state = audioop.ratecv(
                pcm24, 2, 1, AUDIO_OUTPUT_RATE, 48000, _output_rate_state
            )
            stereo = audioop.tostereo(pcm48, 2, 1, 1)
            result = call_engine.send_frame(chat_id, Device.MICROPHONE, stereo)
            if asyncio.iscoroutine(result):
                await result


async def _start_audio_ai(chat_id: int):
    global _audio_in, _audio_out, _audio_tasks, _gemini_client
    global _active_ssrc, _active_ssrc_at, _input_rate_state, _output_rate_state
    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY Railway değişkeni eksik.")
    if call_engine is None:
        raise RuntimeError("PyTgCalls motoru başlatılmamış.")
    if not hasattr(call_engine, "send_frame"):
        raise RuntimeError("Kurulu PyTgCalls sürümü send_frame desteklemiyor; requirements sürümünü kontrol edin.")

    _audio_in = asyncio.Queue(maxsize=100)
    _audio_out = asyncio.Queue(maxsize=100)
    _active_ssrc = None
    _active_ssrc_at = 0.0
    _input_rate_state = None
    _output_rate_state = None
    _audio_stats.update(frames=0, input_bytes=0, output_bytes=0)
    _gemini_client = genai.Client(api_key=GEMINI_API_KEY, http_options={"api_version": GEMINI_API_VERSION})

    # ExternalMedia opens the outgoing microphone stream; RecordStream enables
    # incoming decoded frames. Both are needed for full-duplex audio.
    stream = MediaStream(
        ExternalMedia.AUDIO,
        audio_parameters=AudioQuality.HIGH,
    )
    await call_engine.play(chat_id, stream)
    await call_engine.record(chat_id, RecordStream(True, AudioQuality.HIGH))

    _audio_tasks = [
        asyncio.create_task(_gemini_session_loop(), name="gemini-live"),
        asyncio.create_task(_telegram_audio_sender(chat_id), name="telegram-audio-out"),
    ]
    log.info("Gelen ses kaydı ve Gemini ses çıkışı etkin.")


async def _stop_audio_ai():
    global _audio_tasks, _audio_in, _audio_out, _gemini_client
    for task in _audio_tasks:
        if not task.done():
            task.cancel()
    if _audio_tasks:
        await asyncio.gather(*_audio_tasks, return_exceptions=True)
    _audio_tasks = []
    _audio_in = None
    _audio_out = None
    _gemini_client = None


def register_audio_handler():
    """Register the PyTgCalls incoming PCM callback once after engine creation."""
    @call_engine.on_update(
        call_filters.stream_frame(Direction.INCOMING, Device.MICROPHONE)
    )
    async def _frame_handler(client, update):
        await _on_incoming_frames(client, update)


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

            # First announce that voice is processed by Gemini, then open both
            # incoming and outgoing audio streams.
            await user_client.send_message(
                entity,
                "ℹ️ Bilgilendirme: Şölenler GPT sesli sohbeti dinleyip yanıt üretmek için "
                "konuşma sesini Gemini yapay zekâ hizmetine aktarır. Katılmak istemeyen "
                "üyeler konuşmayabilir; ham ses dosyası bu bot tarafından saklanmaz."
            )
            active_chat_id = chat_id
            try:
                await _start_audio_ai(chat_id)
            except Exception:
                active_chat_id = None
                raise

        await call.message.answer(
            f"✅ Sesli sohbete katıldım!\\n"
            f"🎯 Grup: {title}\\n"
            f"🆔 Grup ID: {chat_id}\\n"
            "🎧 Gelen ses akışı ve Gemini Live bağlantısı başlatıldı. "
            "İlk denemede konuşmacı adları henüz Telegram kullanıcılarıyla eşleştirilmiyor."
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
            await _stop_audio_ai()
            await call_engine.leave_call(chat_id)
            active_chat_id = None
        await call.message.answer("🚪 Tamam efendim, sesli sohbetten ayrıldım.")
    except Exception as exc:
        log.exception("Voice chat leave failed")
        await call.message.answer(f"⚠️ Ayrılma işlemi başarısız: {type(exc).__name__}: {exc}")


@dp.callback_query(F.data == "admin_mode")
async def admin_mode(call: CallbackQuery):
    global _cached_admin_only
    if not is_admin(call.from_user.id):
        await call.answer("Yetkin yok.", show_alert=True)
        return
    current = await get_setting("admin_only")
    new_value = "0" if current == "1" else "1"
    await set_setting("admin_only", new_value)
    _cached_admin_only = (new_value == "1")
    state = ("AÇIK — bu sürümde konuşmacı kimliği henüz doğrulanmadığı için ses işleme güvenlik amacıyla durdurulur."
             if new_value == "1" else "KAPALI — normal sesli konuşma modu.")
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
    register_audio_handler()
    global _cached_admin_only
    _cached_admin_only = (await get_setting("admin_only")) == "1"
    log.info("Telegram kullanıcı oturumu, PyTgCalls ses motoru ve gelen ses callback'i hazır.")

    try:
        await dp.start_polling(bot)
    finally:
        if active_chat_id is not None:
            try:
                await _stop_audio_ai()
                await call_engine.leave_call(active_chat_id)
            except Exception:
                log.exception("Shutdown sırasında sesli sohbetten ayrılamadı.")
        await user_client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
