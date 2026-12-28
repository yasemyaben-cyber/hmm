"""
Şölenler GPT - sesli sohbet botu (Aşama 4, v2)

Ses motoru, kullanıcının çalışan app_1.py altyapısına göre yazıldı:
  - çıkış: 10 ms'lik sabit zamanlayıcı, 200 ms ön tampon, boşlukta sessizlik
  - giriş: bot konuşurken dinleme kapalı (yankı yok), konuşmacı kilidi, toplu gönderim
  - Gemini: sessizlik akışı, araya girmeyi engelleme, düşünmeyi kapatma, oturum devamı

Telegram kontrol paneli (aiogram) ve yönetici komutları değişmedi.
"""
import array
import asyncio
import inspect
import json
import logging
import os
import re
import time
from urllib.parse import urlparse

try:
    import audioop
except ImportError:  # Python 3.13+
    import audioop_lts as audioop

from google import genai
from google.genai import types
from pytgcalls import filters as call_filters
from pytgcalls.types import AudioQuality, Device, Direction, ExternalMedia, MediaStream, RecordStream, StreamFrames

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import Message, CallbackQuery, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder
import aiosqlite
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl.functions.messages import ImportChatInviteRequest, CheckChatInviteRequest, GetFullChatRequest
from telethon.tl.functions.channels import GetFullChannelRequest
from telethon.tl.functions.phone import GetGroupParticipantsRequest
from telethon.tl.types import ChatInviteAlready, Channel
from telethon.utils import get_peer_id
from pytgcalls import PyTgCalls

# ---------------------------------------------------------------------------
# Ayarlar
# ---------------------------------------------------------------------------

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
ADMIN_NAME = os.getenv("ADMIN_NAME", "Haydo")  # yönetici her zaman bu adla anılır (Telegram profilinden değil)
DB_PATH = os.getenv("DB_PATH", "/data/solenler.db")

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash-native-audio-preview-12-2025")
GEMINI_API_VERSION = os.getenv("GEMINI_API_VERSION", "v1alpha")
GEMINI_VOICE = os.getenv("GEMINI_VOICE", "Leda")
GEMINI_NO_INTERRUPT = os.getenv("GEMINI_NO_INTERRUPT", "1") == "1"  # bot lafını bitirsin
GEMINI_THINK_OFF = os.getenv("GEMINI_THINK_OFF", "1") == "1"        # düşünme süresini kapat (hız)
GEMINI_AFFECTIVE = os.getenv("GEMINI_AFFECTIVE", "1") == "1"  # duygusal ton: daha sıcak, yumuşak konuşma (biraz gecikme ekleyebilir)
GEMINI_PERSONA = os.getenv(
    "GEMINI_PERSONA",
    "Sen Buse'sin. 23 yaşında, İzmirli, Ege Üniversitesi'nde Psikoloji 3. sınıf okuyan, sıcacık, sempatik ve cana yakın bir kızsın. "
    "Günlük, doğal Türkçe kullan; hafif İzmir şivesi olabilir ama abartma. "
    "Telegram sesli sohbetinde canlı konuşuyorsun. Cevapların kısa olsun, en fazla 1-2 cümle. Robot gibi veya resmi konuşma. "
    "Duygularını ses tonuna yansıt; komik olunca gül, şaşırınca şaşır, biri üzgünse yumuşak ve ilgili ol. "
    "İnsanlara sıcak davran ama kimseyi rahatsız edecek şekilde flört etme; biri istemezse hemen bırak. "
    "Sana doğrudan yapay zekâ olup olmadığın sorulursa açıkça yapay zekâ olduğunu söyle. "
    "Sesin çok tatlı, yumuşak ve sevimli olsun; yavaş, sıcak konuş, arada kıkırdayabilirsin. Sevgi dolu hitaplar kullanabilirsin: canım, tatlım, balım, bebeğim, aşkım gibi; "
    "bunları her seferinde değiştirerek kullan ve ismiyle de hitap et. Bu hitaplar sıcaklık içindir: "
    "cinsel veya müstehcen hiçbir şey söyleme, kimseye sevgilin olmasını dayatma, biri rahatsız olursa veya 'yapma' derse hemen bırak. "
    "Karşındaki 18 yaşından küçük gibi görünüyorsa (yaş, okul, sınıf söylemesi gibi) hitapları ve flörtü tamamen bırak, normal arkadaşça konuş. "
    "Duyamadığın şeyleri uydurma. Emoji, yıldız işareti veya parantez içinde hareket yazma, çünkü sesli okunuyor. "
    "Telegram'dan doğrulanmış bilgi olmadan konuşan kişinin adını veya kimliğini tahmin etme."
)

IN_RATE = 16000            # Gemini girişi
OUT_RATE = 24000           # Gemini çıkışı
UNIT = 480                 # 10 ms @ 24 kHz mono 16-bit = 480 bayt (ÖNEMLİ: 10 ms kare)
PREBUF = OUT_RATE * 2 // 5  # 200 ms ön tampon
REC_RATE = int(os.getenv("REC_RATE", "48000"))
REC_CH = int(os.getenv("REC_CHANNELS", "1"))
VAD_THRESHOLD = int(os.getenv("VAD_THRESHOLD", "250"))
VAD_SIL = float(os.getenv("VAD_SIL", "0.25"))       # bu kadar sessizlikte Gemini cevabı başlatır
MUTE_TAIL = float(os.getenv("MUTE_TAIL", "0.4"))     # bot sustuktan sonra bu kadar daha dinleme
SPK_HOLD = float(os.getenv("SPK_HOLD", "1.2"))       # konuşan bu kadar susmadan başkasına geçilmez
DIAG_INTERVAL = float(os.getenv("DIAG_INTERVAL", "0"))  # >0: yöneticiye periyodik durum raporu
NAME_RULE = (
    " KİMLİK: Sana her konuşmada konuşan kişinin adı '(Bilgi: ...)' notuyla verilir. "
    "O adı kullanarak ona ismiyle hitap et (ör. 'Ahmet, sen ne dersin?'). "
    "En son gelen '(Bilgi: ...)' notundaki ad geçerlidir; önceki notlardaki adları ASLA kullanma. "
    "Notta olmayan hiçbir adı söyleme, hiçbir ad tahmin etme. "
    "Ad notunu asla sesli okuma. "
    "Adı bilinmiyorsa 'adını göremiyorum' gibi doğal bir şey söyle."
)

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("solenler")
bot = Bot(BOT_TOKEN)
dp = Dispatcher()
user_client = None
call_engine = None
active_chat_id = None
call_lock = asyncio.Lock()
_cached_admin_only = False
_notify_queue = None

# Ses motorunun tek durumu
S = {"on": False, "chat": None, "out": bytearray(), "in_q": None, "tasks": [],
     "gemini": None, "session": None, "handle": None, "greeted": False,
     "rs_in": None, "rs_out": None, "ch": REC_CH, "chk": False,
     "spk": None, "spk_t": 0.0, "turn_audio": False, "last_audio": 0.0, "mute_until": 0.0,
     "noint": GEMINI_NO_INTERRUPT, "think": GEMINI_THINK_OFF, "knowledge": []}

_stats = {}
_STAT_KEYS = ("frames", "loud", "max_level", "switch", "busy_drop", "queue_drop", "blocked",
              "gem_in", "gem_silence", "gem_bytes", "gem_turns", "interrupts",
              "out_frames", "out_drop", "send_errors", "notes")
for _k in _STAT_KEYS:
    _stats[_k] = 0
_err_count = {}


# ---------------------------------------------------------------------------
# Bildirim (yöneticiye Telegram'dan, toplu gönderim)
# ---------------------------------------------------------------------------

def notify(text: str):
    log.info(text)
    if _notify_queue is None:
        return
    try:
        _notify_queue.put_nowait(text)
    except asyncio.QueueFull:
        pass


async def _notifier_loop():
    while True:
        first = await _notify_queue.get()
        batch = [first]
        await asyncio.sleep(2)
        while not _notify_queue.empty() and len(batch) < 15:
            batch.append(_notify_queue.get_nowait())
        try:
            await bot.send_message(ADMIN_ID, ("🛠 DEBUG\n" + "\n".join(batch))[:4000])
        except Exception:
            log.exception("Admin bildirimi gönderilemedi")


def _report_err(where, exc):
    """Aynı hatayı sonsuza kadar bildirmeden, ilk 3 kez bildirir."""
    n = _err_count.get(where, 0) + 1
    _err_count[where] = n
    if n <= 3:
        notify(f"HATA {where}: {type(exc).__name__}: {str(exc)[:300]}")


def _task_done(task: asyncio.Task):
    if task.cancelled():
        return
    exc = task.exception()
    if exc:
        _report_err(f"görev {task.get_name()}", exc)


# ---------------------------------------------------------------------------
# Yönetici modu (kimlik eşlemesi yok: açıkken ses işleme kapalı, fail-closed)
# ---------------------------------------------------------------------------

def _admin_mode_enabled():
    return _cached_admin_only


# ---------------------------------------------------------------------------
# Yardımcılar
# ---------------------------------------------------------------------------

def looks_stereo(data: bytes) -> bool:
    """Gelen parça aslında aynı iki kanalın üst üste binmiş hali mi?"""
    a = array.array("h", data[: len(data) // 4 * 4])
    left, right = a[0::2], a[1::2]
    if not left:
        return False
    mean = sum(abs(x) for x in left) / len(left)
    if mean < 100:
        return False
    diff = sum(abs(x - y) for x, y in zip(left, right)) / len(left)
    return diff < mean * 0.002


def bot_busy() -> bool:
    """Bot konuşuyor (veya yeni bitirdi) mi? O sırada gelen ses yok sayılır: yankı ve çift cevap olmasın."""
    now = time.time()
    if S["turn_audio"] and now - S["last_audio"] > 3.0 and not S["out"]:
        S["turn_audio"] = False  # turn_complete gelmediyse takılı kalma
    if S["out"] or S["turn_audio"]:
        S["mute_until"] = now + MUTE_TAIL
        return True
    return now < S["mute_until"]


# ---------------------------------------------------------------------------
# Giriş: Telegram sesli sohbeti -> Gemini
# ---------------------------------------------------------------------------

async def on_incoming(update: StreamFrames):
    if not S["on"] or active_chat_id is None:
        return
    if _admin_mode_enabled():
        _stats["blocked"] += 1
        return
    now = time.monotonic()
    busy = bot_busy()
    for fr in update.frames or []:
        raw = fr.frame[: len(fr.frame) // 2 * 2]
        if not raw:
            continue
        lvl = audioop.rms(raw, 2)
        loud = lvl > VAD_THRESHOLD
        _stats["frames"] += 1
        if lvl > _stats["max_level"]:
            _stats["max_level"] = lvl
        if loud:
            _stats["loud"] += 1

        if loud and not S["chk"]:  # ilk konuşmada kanal sayısını bir kez doğrula
            S["chk"] = True
            if S["ch"] == 1 and looks_stereo(raw):
                S["ch"] = 2
            notify(f"DIAG giriş: {S['ch']} kanal, {REC_RATE} Hz")

        if busy:  # bot konuşurken kimseyi dinleme
            S["spk"] = None
            _stats["busy_drop"] += 1
            continue

        # Aynı anda iki kişiyi karıştırma: konuşmacıya kilitlen, sadece sessiz geçişte değiştir
        if loud and (S["spk"] is None or (fr.ssrc != S["spk"] and now - S["spk_t"] > SPK_HOLD)):
            if S["spk"] is not None:
                _stats["switch"] += 1
            S["spk"], S["rs_in"] = fr.ssrc, None
            # Konuşan değişti: önceki kişiye ait bekleyen ses yeni kişiye yazılmasın
            q_in = S["in_q"]
            while not q_in.empty():
                q_in.get_nowait()
            q_in.put_nowait(("note", fr.ssrc))  # not, yeni kişinin ilk sesinden önce gider
        if S["spk"] is None or fr.ssrc != S["spk"]:
            continue
        if loud:
            S["spk_t"] = now

        data = raw
        if S["ch"] == 2:
            data = audioop.tomono(data, 2, 0.5, 0.5)
        data, S["rs_in"] = audioop.ratecv(data, 2, 1, REC_RATE, IN_RATE, S["rs_in"])
        q = S["in_q"]
        if q.qsize() > 100:  # gecikme birikmesin: en eskiyi at
            try:
                q.get_nowait()
                _stats["queue_drop"] += 1
            except asyncio.QueueEmpty:
                pass
        q.put_nowait(data)


async def g_send(sess):
    """Telegram'dan gelen sesi Gemini'ye yollar. Konuşma bitince sessizlik ekler ki Gemini bitişi algılasın."""
    q = S["in_q"]
    quiet_until = 0.0
    while True:
        if bot_busy():
            while not q.empty():
                q.get_nowait()
            quiet_until = 0.0
            await asyncio.sleep(0.05)
            continue
        try:
            item = await asyncio.wait_for(q.get(), 0.04)
        except asyncio.TimeoutError:
            if time.time() > quiet_until:
                continue  # uzun süredir ses yok: boşuna istek atma
            item = bytes(6400)  # 200 ms sessizlik @ 16 kHz
            _stats["gem_silence"] += 1
        else:
            if not isinstance(item, tuple):
                quiet_until = time.time() + 1.5
        if isinstance(item, tuple):  # konuşan değişti (bu kişinin sesinden önce)
            if await _on_speaker_marker(item[1]):
                return  # oturum yeniden kurulacak; sonraki ses kuyrukta bekler
            continue
        chunk, note_after = item, None
        while len(chunk) < 1280 and not q.empty():  # küçük parçaları birleştir
            nxt = q.get_nowait()
            if isinstance(nxt, tuple):  # not işaretine gelindi: sesi gönder, sonra notu
                note_after = nxt
                break
            chunk += nxt
        await sess.send_realtime_input(audio=types.Blob(data=chunk, mime_type=f"audio/pcm;rate={IN_RATE}"))
        if note_after is not None and await _on_speaker_marker(note_after[1]):
            return
        _stats["gem_in"] += 1
        if _stats["gem_in"] == 1:
            notify("DIAG Gemini'ye ilk ses gönderildi")


# ---------------------------------------------------------------------------
# Gemini oturumu
# ---------------------------------------------------------------------------

class _Reconnect(Exception):
    pass


def live_config():
    t = types
    kw = dict(
        response_modalities=["AUDIO"],
        system_instruction=GEMINI_PERSONA + NAME_RULE + _name_line() + _knowledge_block(),
        speech_config=t.SpeechConfig(voice_config=t.VoiceConfig(
            prebuilt_voice_config=t.PrebuiltVoiceConfig(voice_name=GEMINI_VOICE))),
        input_audio_transcription=t.AudioTranscriptionConfig(),
        output_audio_transcription=t.AudioTranscriptionConfig(),
        context_window_compression=t.ContextWindowCompressionConfig(sliding_window=t.SlidingWindow()),
        session_resumption=t.SessionResumptionConfig(handle=S["handle"]),
    )
    if S["aff"]:
        kw["enable_affective_dialog"] = True  # duygusal ton: daha sıcak, sevimli konuşma
    ric = {}
    if S["noint"]:  # konuşurken biri girerse bot kesilmesin
        ric["activity_handling"] = t.ActivityHandling.NO_INTERRUPTION
    try:
        ric["automatic_activity_detection"] = t.AutomaticActivityDetection(
            end_of_speech_sensitivity=t.EndSensitivity.END_SENSITIVITY_HIGH,
            silence_duration_ms=int(VAD_SIL * 1000),
            prefix_padding_ms=80)
    except Exception:
        pass  # eski SDK: varsayılan algılama
    if ric:
        kw["realtime_input_config"] = t.RealtimeInputConfig(**ric)
    if S["think"]:
        try:
            return t.LiveConnectConfig(**kw, thinking_config=t.ThinkingConfig(thinking_budget=0))
        except Exception:
            S["think"] = False  # eski SDK: bu ayar yok
    return t.LiveConnectConfig(**kw)


async def g_recv(sess):
    """Gemini'nin sesini çıkış tamponuna koyar; tur bitişlerini ve araya girmeleri işler."""
    said = []
    while True:
        async for m in sess.receive():
            u = getattr(m, "session_resumption_update", None)
            if u and getattr(u, "resumable", False) and getattr(u, "new_handle", None):
                S["handle"] = u.new_handle
            if getattr(m, "go_away", None):
                raise _Reconnect()  # bağlantı süresi doluyor: kaldığı yerden yeniden bağlan
            sc = getattr(m, "server_content", None)
            if not sc:
                continue
            if getattr(sc, "interrupted", False):
                S["out"].clear()
                _stats["interrupts"] += 1
            mt = getattr(sc, "model_turn", None)
            if mt:
                for p in mt.parts or []:
                    if p.inline_data and p.inline_data.data:
                        if not S["turn_audio"]:
                            S["turn_audio"] = True
                            while not S["in_q"].empty():  # bot konuşmaya başladı: birikmiş girişi at
                                S["in_q"].get_nowait()
                        S["out"] += p.inline_data.data
                        S["last_audio"] = time.time()
                        _stats["gem_bytes"] += len(p.inline_data.data)
            ot = getattr(sc, "output_transcription", None)
            if ot and ot.text:
                said.append(ot.text)
            if getattr(sc, "turn_complete", False) or getattr(sc, "interrupted", False):
                S["turn_audio"] = False
                S["mute_until"] = time.time() + MUTE_TAIL
                if getattr(sc, "turn_complete", False):
                    _stats["gem_turns"] += 1
                if said:
                    log.info("Cevap: %s", "".join(said).strip()[:200])
                    said = []


def _clean_name(s):
    s = "".join(ch for ch in (s or "") if ch.isprintable())
    return re.sub(r'[\[\]<>{}"`()]', "", s).strip()[:40]


async def _get_gcall():
    """Sesli sohbetin kimliğini (InputGroupCall) bir kez alır, sonra önbellekten kullanır."""
    if S.get("gcall") is None:
        ent = S["entity"]
        if isinstance(ent, Channel):
            full = await user_client(GetFullChannelRequest(ent))
        else:
            full = await user_client(GetFullChatRequest(ent.id))
        gcall = full.full_chat.call
        if gcall is None:
            raise RuntimeError("aktif sesli sohbet bulunamadı")
        S["gcall"] = gcall
    return S["gcall"]


async def refresh_roster():
    """Sesli sohbetteki herkesi okur: ssrc -> (ad, user_id, kendisi_mi)."""
    async with S["roster_lock"]:
        try:
            gcall = await _get_gcall()
            roster, off = {}, ""
            for _ in range(5):
                res = await user_client(GetGroupParticipantsRequest(
                    call=gcall, ids=[], sources=[], offset=off, limit=100))
                users = {u.id: u for u in res.users}
                for p in res.participants:
                    uid = getattr(p.peer, "user_id", None)
                    u = users.get(uid)
                    name = _clean_name((u.first_name or u.username or "") if u else "")
                    me = bool(getattr(p, "self", False))
                    roster[p.source & 0xFFFFFFFF] = (name or None, uid, me)
                off = getattr(res, "next_offset", "") or ""
                if not off or not res.participants:
                    break
            S["roster"], S["roster_t"] = roster, time.time()
        except Exception:
            S["gcall"] = None  # sohbet yeniden açılmış olabilir: kimliği yeniden al
            raise


async def _roster_loop():
    fails = 0
    while S["on"]:
        try:
            await refresh_roster()
            fails = 0
        except asyncio.CancelledError:
            raise
        except Exception as e:
            fails += 1
            if fails in (1, 10):
                _report_err("katılımcı listesi", e)
        await asyncio.sleep(4)


def _name_line():
    """Oturum kurulurken sistem talimatına konan adı (en güvenilir yol)."""
    n = S.get("session_name")
    return f" Şu an konuşan kişinin adı {n}. Ona bu adla hitap et; başka ad kullanma." if n else ""


async def _name_for(ssrc):
    """Konuşanın adı (yönetici için sabit ad). Bilinmiyorsa None."""
    key = ssrc & 0xFFFFFFFF
    if key not in S["roster"] and time.time() - S["roster_t"] > 1.0:
        try:
            await asyncio.wait_for(refresh_roster(), 3)
        except Exception:
            pass
    r = S["roster"].get(key)
    if r is None or r[2]:  # bilinmiyor veya botun kendi hesabı
        return None, None, key
    if r[1] is not None and r[1] == ADMIN_ID:
        return ADMIN_NAME, r[1], key
    return r[0], r[1], key


async def _on_speaker_marker(ssrc):
    """Konuşan değişince adına bakar. Ad değiştiyse True döner: oturum yeniden kurulur,
    böylece eski adlar ve bağlam yeni kişiye taşınmaz."""
    name, uid, key = await _name_for(ssrc)
    _stats["notes"] += 1
    if _stats["notes"] <= 15:  # teşhis: eşleşmeyi yöneticiye göster
        age = int(time.time() - S["roster_t"]) if S["roster_t"] else -1
        notify(f"DIAG konuşan: {name or 'bilinmiyor'} (uid={uid}, ssrc={key}, liste {age} sn önce)")
    if name == S["session_name"]:
        return False
    S["session_name"], S["handle"] = name, None
    notify(f"DIAG oturum yeniden açılıyor, konuşan: {name or 'bilinmiyor'}")
    return True


async def _greet(sess):
    """Sesli sohbete katılınca tek bir selam."""
    try:
        await asyncio.sleep(2.0)  # çıkış sesi hazır olsun
        await sess.send_realtime_input(text=(
            "Sesli sohbete az önce katıldın. Sıcak, kısa tek bir cümleyle herkese selam ver. "
            "Başka hiçbir şey söyleme."))
        notify("DIAG açılış selamı gönderildi")
    except asyncio.CancelledError:
        raise
    except Exception as e:
        _report_err("açılış selamı", e)


async def g_session():
    """Gemini oturumunu açık tutar; süre dolunca veya koparsa yeniden bağlanır."""
    fails = 0
    while S["on"]:
        try:
            async with S["gemini"].aio.live.connect(model=GEMINI_MODEL, config=live_config()) as sess:
                fails = 0
                S["session"] = sess
                notify(f"DIAG Gemini Live bağlandı: {GEMINI_MODEL}")
                tasks = [asyncio.ensure_future(g_send(sess)), asyncio.ensure_future(g_recv(sess))]
                if not S["greeted"]:
                    S["greeted"] = True
                    asyncio.ensure_future(_greet(sess))
                try:
                    done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                    for t in done:
                        t.result()
                finally:
                    S["session"] = None
                    for t in tasks:
                        t.cancel()
        except asyncio.CancelledError:
            raise
        except _Reconnect:
            notify("DIAG Gemini oturumu yenileniyor")
        except Exception as e:
            fails += 1
            msg = f"{type(e).__name__}: {e}"[:250]
            if S["think"] and "hink" in msg:
                S["think"], fails = False, 0
                notify("UYARI düşünme ayarı kapatıldı (model desteklemiyor)")
                continue
            if S["aff"] and fails == 1 and "ffective" in msg:
                S["aff"], fails = False, 0
                notify("UYARI duygu modu kapatıldı (model desteklemiyor)")
                continue
            if S["noint"] and fails == 1 and any(k in msg for k in ("ctivity", "ealtime", "nterrupt")):
                S["noint"], fails = False, 0
                notify("UYARI araya girme engeli kapatıldı (model desteklemiyor)")
                continue
            notify(f"HATA Gemini ({fails}/5): {msg}")
            if fails >= 5:
                notify("HATA Gemini'ye bağlanılamıyor, sohbet durduruldu (anahtar/kota/model adı?)")
                S["on"] = False
                break
            await asyncio.sleep(min(2 * fails, 8))


# ---------------------------------------------------------------------------
# Çıkış: Gemini -> Telegram (10 ms'lik sabit zamanlayıcı)
# ---------------------------------------------------------------------------

async def g_play():
    """Gemini'nin 24 kHz sesini gerçek zamanlı, 10 ms'lik karelerle Telegram'a gönderir.
    Ses yokken sessizlik basar; ses gecikirse yeniden tampon biriktirir (kesik kesik çalmaz)."""
    chat_id = S["chat"]
    sil = bytes(UNIT)
    nxt = time.monotonic()
    pend, real, errs = None, False, 0
    primed = False
    while S["on"]:
        if pend is None:
            out = S["out"]
            real = True
            done = time.time() - S["last_audio"] > 0.2
            if not primed and out and (len(out) >= PREBUF or done):
                primed = True
            if primed and len(out) >= UNIT:
                pend = bytes(out[:UNIT])
                del out[:UNIT]
            elif primed and out and done:  # cevap bitti: kalanı sessizlikle tamamla
                primed = False
                pend = bytes(out) + bytes(UNIT - len(out))
                out.clear()
            else:  # veri gecikti: tekrar tampon biriktir
                primed = False
                pend, real = sil, False
        try:
            mono, S["rs_out"] = audioop.ratecv(pend, 2, 1, OUT_RATE, 48000, S["rs_out"])
            r = call_engine.send_frame(chat_id, Device.MICROPHONE, audioop.tostereo(mono, 2, 1, 1))
            if inspect.isawaitable(r):
                await asyncio.wait_for(r, 2)
            if real:
                _stats["out_frames"] += 1
            if _stats["out_frames"] == 1 and real:
                notify("DIAG ilk çıkış karesi Telegram'a gönderildi")
            pend, errs = None, 0
        except asyncio.CancelledError:
            raise
        except Exception as e:
            pend = None
            errs += 1
            _stats["send_errors"] += 1
            if errs <= 3:
                _report_err("çıkış kare gönderimi", e)
        nxt += 0.01
        d = nxt - time.monotonic()
        if d > 0:
            await asyncio.sleep(d)
        elif d > -0.1:
            await asyncio.sleep(0)  # küçük gecikmeyi telafi et
        else:
            nxt = time.monotonic()


async def _diag_loop(chat_id):
    while S["on"] and S["chat"] == chat_id:
        await asyncio.sleep(DIAG_INTERVAL)
        s = _stats
        max_rms, s["max_level"] = s["max_level"], 0
        notify(
            f"DIAG {int(DIAG_INTERVAL)}sn | kare={s['frames']} yüksek={s['loud']} maxRMS={max_rms} "
            f"eşik={VAD_THRESHOLD} kanal={S['ch']} | busy_düşen={s['busy_drop']} kuyruk_düşen={s['queue_drop']} | "
            f"Gemini giriş={s['gem_in']} sessizlik={s['gem_silence']} ses_alındı={s['gem_bytes']}B tur={s['gem_turns']} | "
            f"çıkış_kare={s['out_frames']} çıkış_hata={s['send_errors']}"
        )


# ---------------------------------------------------------------------------
# Oturum yaşam döngüsü
# ---------------------------------------------------------------------------

async def _start_audio_ai(chat_id: int, entity=None):
    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY Railway değişkeni eksik.")
    if call_engine is None:
        raise RuntimeError("PyTgCalls motoru başlatılmamış.")
    if not hasattr(call_engine, "send_frame"):
        raise RuntimeError("Kurulu PyTgCalls sürümü send_frame desteklemiyor; requirements sürümünü kontrol edin.")

    for k in _STAT_KEYS:
        _stats[k] = 0
    _err_count.clear()
    S.update(on=True, chat=chat_id, entity=entity, out=bytearray(), in_q=asyncio.Queue(),
             notes=asyncio.Queue(), roster={}, roster_t=0.0, roster_lock=asyncio.Lock(), gcall=None,
             handle=None, greeted=False, session_name=None,
             session=None, rs_in=None, rs_out=None, ch=REC_CH, chk=False, spk=None, spk_t=0.0,
             turn_audio=False, last_audio=0.0, mute_until=0.0,
             noint=GEMINI_NO_INTERRUPT, think=GEMINI_THINK_OFF, aff=GEMINI_AFFECTIVE,
             gemini=genai.Client(api_key=GEMINI_API_KEY, http_options={"api_version": GEMINI_API_VERSION}))

    try:
        stream = MediaStream(ExternalMedia.AUDIO, audio_parameters=AudioQuality.HIGH,
                             video_flags=MediaStream.Flags.IGNORE)
        await call_engine.play(chat_id, stream)
        await call_engine.record(chat_id, RecordStream(True, AudioQuality.HIGH))
    except BaseException:
        S["on"] = False
        raise
    notify("DIAG PyTgCalls play + record başarılı")

    S["tasks"] = [asyncio.ensure_future(g_play()), asyncio.ensure_future(g_session()),
                  asyncio.ensure_future(_roster_loop())]
    if DIAG_INTERVAL > 0:
        S["tasks"].append(asyncio.ensure_future(_diag_loop(chat_id)))
    for t in S["tasks"]:
        t.add_done_callback(_task_done)


async def _stop_audio_ai():
    S["on"] = False
    for t in S["tasks"]:
        if not t.done():
            t.cancel()
    if S["tasks"]:
        await asyncio.gather(*S["tasks"], return_exceptions=True)
    S["tasks"] = []
    S["out"].clear()


def register_audio_handler():
    """PyTgCalls'tan gelen ham PCM karelerini işler."""
    @call_engine.on_update(call_filters.stream_frame(Direction.INCOMING, Device.MICROPHONE))
    async def _frame_handler(client, update):
        try:
            await on_incoming(update)
        except Exception as e:
            _report_err("giriş dinleyici", e)


# ---------------------------------------------------------------------------
# Telegram paneli ve komutlar (değişmedi)
# ---------------------------------------------------------------------------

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
        "🤖 Şölenler GPT yönetim paneli\n"
        f"🎯 Hedef: {target_text}\n\n"
        "Grup ID'si veya Telegram davet bağlantısı kaydedebilirsin.",
        reply_markup=panel(),
    )


@dp.message(Command("diag"))
async def diag_cmd(message: Message):
    if not is_admin(message.from_user.id):
        return
    lines = [f"{k}={v}" for k, v in _stats.items()]
    await message.answer(
        f"🛠 Durum\naktif_sohbet={active_chat_id}\n"
        f"yönetici_modu={_cached_admin_only}\n"
        f"kanal={S['ch']}\neşik={VAD_THRESHOLD}\n"
        f"model={GEMINI_MODEL}\n" + "\n".join(lines)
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

            await user_client.send_message(
                entity,
                "ℹ️ Bilgilendirme: Şölenler GPT sesli sohbeti dinleyip yanıt üretmek için "
                "konuşma sesini Gemini yapay zekâ hizmetine aktarır. Katılmak istemeyen "
                "üyeler konuşmayabilir; ham ses dosyası bu bot tarafından saklanmaz."
            )
            active_chat_id = chat_id
            try:
                await _start_audio_ai(chat_id, entity)
            except Exception:
                active_chat_id = None
                raise

        await call.message.answer(
            f"✅ Sesli sohbete katıldım!\n"
            f"🎯 Grup: {title}\n"
            f"🆔 Grup ID: {chat_id}\n"
            "🎧 Gelen ses akışı ve Gemini Live bağlantısı başlatıldı."
        )
    except Exception as exc:
        log.exception("Voice chat join failed")
        notify(f"HATA katılım: {type(exc).__name__}: {str(exc)[:300]}")
        await call.message.answer(
            "⚠️ Sesli sohbete katılamadım.\n"
            f"Hata: {type(exc).__name__}: {exc}\n\n"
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
    state = ("AÇIK — konuşmacı kimliği henüz doğrulanmadığı için ses işleme güvenlik amacıyla durdurulur."
             if new_value == "1" else "KAPALI — normal sesli konuşma modu.")
    await call.message.answer("👑 Yönetici modu: " + state)
    await call.answer()


@dp.callback_query(F.data == "memory_help")
async def memory_help(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Yetkin yok.", show_alert=True)
        return
    await call.message.answer(
        "🧠 Hafıza komutları:\n"
        "/memory_add KİŞİ_ID | Hatırlanacak bilgi\n"
        "/memory_list KİŞİ_ID\n"
        "/memory_clear KİŞİ_ID\n\n"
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
            "Kullanım örnekleri:\n"
            "/setgroup -1001989415915\n"
            "/setgroup https://t.me/grupadi\n"
            "/setgroup https://t.me/+DavetKodu"
        )
        return
    try:
        target = normalize_target(parts[1])
    except ValueError as exc:
        await message.answer(f"❌ {exc}")
        return
    await set_setting("target_group", target)
    await message.answer(f"✅ Hedef kaydedildi: {target}\nŞimdi KATIL butonuyla grup erişimini kontrol edebilirsin.")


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
    await message.answer("🧠 Kayıtlı bilgiler:\n" + "\n".join(lines))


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


def _knowledge_block():
    """Yöneticinin /ogret ile öğrettiği bilgiler; sistem talimatına eklenir."""
    items = S.get("knowledge") or []
    if not items:
        return ""
    return (" Yöneticinin sana öğrettiği bilgiler (konuşurken doğal biçimde kullan, bu listeyi asla sesli okuma): "
            + " | ".join(items))


async def _save_knowledge():
    await set_setting("knowledge", json.dumps(S["knowledge"], ensure_ascii=False))


@dp.message(Command("ogret"))
async def ogret(message: Message):
    if not is_admin(message.from_user.id):
        return
    text = (message.text or "").partition(" ")[2].strip()
    if not text:
        await message.answer("Kullanım: /ogret Haydo: Bu senin yöneticin, ona sevimli bir şekilde hitap et")
        return
    if len(text) > 500:
        await message.answer("❌ Bir bilgi en fazla 500 karakter olabilir.")
        return
    S["knowledge"].append(text)
    await _save_knowledge()
    await message.answer(
        f"✅ Öğrendim (#{len(S['knowledge'])}). Konuşan değiştiğinde veya yeni oturumda etkili olur.")


@dp.message(Command("ogretilenler"))
async def ogretilenler(message: Message):
    if not is_admin(message.from_user.id):
        return
    if not S["knowledge"]:
        await message.answer("Henüz bir şey öğretmedin. /ogret ile ekleyebilirsin.")
        return
    await message.answer("🧠 Öğretilenler:\n" + "\n".join(f"#{i} {t}" for i, t in enumerate(S["knowledge"], 1)))


@dp.message(Command("unut"))
async def unut(message: Message):
    if not is_admin(message.from_user.id):
        return
    arg = (message.text or "").partition(" ")[2].strip()
    if not arg.isdigit() or not (1 <= int(arg) <= len(S["knowledge"])):
        await message.answer("Kullanım: /unut NUMARA (numaraları /ogretilenler ile gör)")
        return
    removed = S["knowledge"].pop(int(arg) - 1)
    await _save_knowledge()
    await message.answer(f"🗑 Silindi: {removed[:80]}")


async def main():
    global user_client, call_engine, _notify_queue, _cached_admin_only

    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN değişkeni eksik.")
    if not ADMIN_ID:
        raise RuntimeError("ADMIN_ID değişkeni eksik.")

    api_id = os.getenv("API_ID")
    api_hash = os.getenv("API_HASH")
    session_string = os.getenv("SESSION_STRING")
    if not (api_id and api_hash and session_string):
        raise RuntimeError("API_ID, API_HASH ve SESSION_STRING Railway Variables içinde eksik.")

    _notify_queue = asyncio.Queue(maxsize=200)
    asyncio.ensure_future(_notifier_loop())

    await init_db()
    S["knowledge"] = json.loads(await get_setting("knowledge") or "[]")

    user_client = TelegramClient(StringSession(session_string), int(api_id), api_hash)
    await user_client.start()
    if not await user_client.is_user_authorized():
        raise RuntimeError("SESSION_STRING yetkili bir Telegram oturumu değil.")

    call_engine = PyTgCalls(user_client)
    await call_engine.start()
    register_audio_handler()
    _cached_admin_only = (await get_setting("admin_only")) == "1"
    notify(f"DIAG açılış tamam | yönetici_modu={_cached_admin_only} | model={GEMINI_MODEL} | eşik={VAD_THRESHOLD}")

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
