"""
Sesli sohbet paneli + Telegram kontrol botu (Railway, tek servis)
Başlatma: python sesli_panel.py
Motor: app.py (aynı klasörde, ortam değişkenleri aynı)
Bot token: TG_BOT_TOKEN ortam değişkeni VEYA panelden girilen token
"""
import asyncio
import os

import aiohttp
from aiohttp import web

import app as core  # mevcut motor: hesaplar, sohbet, ses

PANEL = f"http://127.0.0.1:{core.PORT}"
AUTH = aiohttp.BasicAuth("", core.PASSWORD)
TOKEN_FILE = os.path.join(core.DATA_DIR, "tg_bot_token.txt")
BOT = {"task": None}

HELP = (
    "Komutlar:\n"
    "/durum - sohbet ve hesap durumu\n"
    "/sohbet_ac - sesli sohbet botunu başlat\n"
    "/sohbet_kapat - sohbeti durdur\n"
    "/gir - tüm hesapları sesli sohbete sok\n"
    "/duraklat - sesi duraklat\n"
    "/devam - sesi devam ettir\n"
    "/bitir - hepsini çıkar, bekleyen girişleri iptal et\n"
    "/yavsama ac|kapat - yavşama modu\n"
    "/yonetici ac|kapat - sadece yönetici ile konuş"
)


def load_token():
    t = os.environ.get("TG_BOT_TOKEN", "").strip()
    if not t and os.path.exists(TOKEN_FILE):
        t = open(TOKEN_FILE).read().strip()
    return t


def start_bot(token):
    if BOT["task"] and not BOT["task"].done():
        BOT["task"].cancel()
    BOT["task"] = asyncio.ensure_future(bot_loop(token))


async def P(http, method, path, body=None):
    async with http.request(method, PANEL + path, json=body, auth=AUTH) as r:
        try:
            return await r.json()
        except Exception:
            return {"error": f"HTTP {r.status}"}


def fmt(r, ok_text):
    return f"⚠️ {r['error']}" if "error" in r else f"✅ {ok_text}"


async def handle_cmd(http, text):
    parts = text.split(maxsplit=1)
    cmd = parts[0].lower().split("@")[0]
    arg = parts[1].strip().lower() if len(parts) > 1 else ""
    on = arg in ("ac", "aç", "on", "evet", "acik", "açık")

    if cmd in ("/start", "/yardim", "/help"):
        return HELP

    if cmd == "/durum":
        d = await P(http, "GET", "/api/state")
        if "error" in d:
            return "⚠️ " + d["error"]
        c = d.get("chat") or {}
        return (f"Sohbet: {'açık 🟢' if c.get('on') else 'kapalı ⚪'}\n"
                f"Hesap sayısı: {len(d.get('accounts') or [])}")

    if cmd == "/gir":
        d = await P(http, "GET", "/api/state")
        keys = [a["key"] for a in d.get("accounts") or []]
        r = await P(http, "POST", "/api/joinall", {"keys": keys, "gap": 0})
        return fmt(r, "Hesaplar sesli sohbete giriyor")

    if cmd == "/yavsama":
        r = await P(http, "POST", "/api/chat/mode", {"flirt": on})
        return fmt(r, f"Yavşama modu {'açıldı' if on else 'kapatıldı'}")

    if cmd == "/yonetici":
        r = await P(http, "POST", "/api/chat/mode", {"admin_only": on})
        return fmt(r, f"Yönetici modu {'açıldı' if on else 'kapatıldı'}")

    simple = {
        "/sohbet_ac": ("POST", "/api/chat/start", {}, "Sohbet açılıyor, dinliyorum"),
        "/sohbet_kapat": ("POST", "/api/chat/stop", {}, "Sohbet kapatıldı"),
        "/duraklat": ("POST", "/api/ctl", {"action": "pause"}, "Duraklatıldı"),
        "/devam": ("POST", "/api/ctl", {"action": "resume"}, "Devam ediliyor"),
        "/bitir": ("POST", "/api/ctl", {"action": "stop"}, "Hepsi çıktı, bekleyenler iptal"),
    }
    if cmd in simple:
        method, path, body, ok = simple[cmd]
        return fmt(await P(http, method, path, body), ok)

    return "Bilinmeyen komut. /yardim yaz."


async def bot_loop(token):
    api_url = f"https://api.telegram.org/bot{token}/"
    offset = 0
    async with aiohttp.ClientSession() as http:
        while True:
            try:
                async with http.get(api_url + "getUpdates",
                                    params={"timeout": 25, "offset": offset},
                                    timeout=aiohttp.ClientTimeout(total=40)) as r:
                    data = await r.json()
                if not data.get("ok"):
                    print("Telegram token hatası:", data.get("description"))
                    await asyncio.sleep(30)
                    continue
                for up in data.get("result", []):
                    offset = up["update_id"] + 1
                    msg = up.get("message") or {}
                    text = (msg.get("text") or "").strip()
                    uid = (msg.get("from") or {}).get("id")
                    cid = (msg.get("chat") or {}).get("id")
                    if not text or cid is None:
                        continue
                    if not core.is_admin_uid(uid):
                        reply = "⛔ Bu botu kullanma yetkin yok."
                    else:
                        reply = await handle_cmd(http, text)
                    await http.post(api_url + "sendMessage",
                                    json={"chat_id": cid, "text": reply[:4000]})
            except asyncio.CancelledError:
                raise
            except Exception as e:
                print("Bot hatası:", e)
                await asyncio.sleep(5)


@core.api
async def bot_status(request):
    return {"on": bool(BOT["task"] and not BOT["task"].done())}


@core.api
async def bot_token(request):
    t = (await request.json()).get("token", "").strip()
    if not t:
        raise Exception("Token boş")
    with open(TOKEN_FILE, "w") as f:
        f.write(t)
    os.chmod(TOKEN_FILE, 0o600)
    start_bot(t)


HTML = r"""<!doctype html><html lang="tr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sesli Sohbet Paneli</title>
<style>
body{font-family:system-ui,sans-serif;background:#111;color:#eee;margin:0;padding:16px;max-width:640px;margin:auto}
.card{background:#1c1c1c;border-radius:12px;padding:14px;margin-bottom:12px}
h2{font-size:16px;margin:0 0 10px}
button{background:#2b6cb0;color:#fff;border:0;border-radius:8px;padding:10px 14px;margin:4px 4px 4px 0;font-size:14px;cursor:pointer}
button.r{background:#c53030}
textarea,input,select{width:100%;box-sizing:border-box;background:#222;color:#eee;border:1px solid #333;border-radius:8px;padding:8px;margin:6px 0}
label{display:block;margin:6px 0}
.log{font-size:13px;max-height:220px;overflow:auto;white-space:pre-wrap}
#toast{position:fixed;bottom:16px;left:16px;right:16px;background:#333;padding:10px;border-radius:8px;display:none}
</style></head><body>
<div class="card"><h2>Durum</h2><div id="status">Yükleniyor...</div></div>

<div class="card"><h2>Sohbet</h2>
<button id="chatbtn" onclick="chatToggle()">🤖 Sohbeti başlat</button>
<label><input type="checkbox" id="flirt" onchange="mode()"> Yavşama modu</label>
<label><input type="checkbox" id="adminonly" onchange="mode()"> Sadece yönetici ile konuş</label>
<select id="voice">{{VOICES}}</select>
<textarea id="persona" rows="5" placeholder="Karakter (boş bırakırsan varsayılan)"></textarea>
</div>

<div class="card"><h2>Hesaplar ve ses</h2>
<button onclick="joinAll()">👥 Hepsini sesli sohbete sok</button>
<button onclick="ctl('pause')">⏸ Duraklat</button>
<button onclick="ctl('resume')">▶️ Devam</button>
<button class="r" onclick="ctl('stop')">🛑 Bitir ve çık</button>
<button id="micbtn" onclick="micToggle()">🎤 Mikrofonu aç</button>
</div>

<div class="card"><h2>Telegram botu</h2>
<div id="botst">...</div>
<input id="tok" placeholder="BotFather token">
<button onclick="saveTok()">Kaydet ve başlat</button>
</div>

<div class="card"><h2>Kayıt</h2><div class="log" id="log"></div></div>
<div id="toast"></div>

<script>
let S = {}, mic = null;
const $ = id => document.getElementById(id);

function toast(m) {
  const t = $('toast'); t.textContent = m; t.style.display = 'block';
  setTimeout(() => t.style.display = 'none', 3000);
}

async function call(path, body) {
  const r = await fetch(path, {
    method: body === undefined ? 'GET' : 'POST',
    headers: {'Content-Type': 'application/json'},
    body: body === undefined ? undefined : JSON.stringify(body)
  });
  const d = await r.json().catch(() => ({error: 'HTTP ' + r.status}));
  if (d.error) { toast(d.error); return null; }
  return d;
}

function keys() { return (S.accounts || []).map(a => a.key); }

function render() {
  const c = S.chat || {};
  $('status').textContent = `Hesap: ${(S.accounts || []).length} • Sohbet: ${c.on ? 'açık 🟢' : 'kapalı ⚪'}`;
  $('chatbtn').textContent = c.on ? '⏹ Sohbeti durdur' : '🤖 Sohbeti başlat';
  $('chatbtn').className = c.on ? 'r' : '';
  $('flirt').checked = !!c.flirt;
  $('adminonly').checked = !!c.admin_only;
  $('log').textContent = (c.log || []).map(l => l[0] + ': ' + l[1]).join('\n');
}

async function refresh() { const d = await call('/api/state'); if (d) { S = d; render(); } }

async function chatToggle() {
  if (S.chat && S.chat.on) {
    if (await call('/api/chat/stop', {})) toast('Sohbet durdu');
  } else {
    if (await call('/api/chat/start', {voice: $('voice').value, persona: $('persona').value}))
      toast('🤖 Dinliyor, konuşabilirsin');
  }
  refresh();
}

async function mode() {
  await call('/api/chat/mode', {flirt: $('flirt').checked, admin_only: $('adminonly').checked});
}

async function joinAll() {
  const d = await call('/api/joinall', {keys: keys(), gap: 0});
  if (d) toast('Hesaplar giriyor');
  refresh();
}

async function ctl(action) {
  if (await call('/api/ctl', {action})) toast('Tamam ✅');
  refresh();
}

async function micToggle() {
  if (mic) { mic.stop(); return; }
  if (!navigator.mediaDevices || !window.MediaRecorder) return toast('Tarayıcı mikrofonu desteklemiyor');
  const d = await call('/api/mic/start', {});
  if (!d) return;
  let st;
  try { st = await navigator.mediaDevices.getUserMedia({audio: {echoCancellation: true, noiseSuppression: true, autoGainControl: true}}); }
  catch (e) { return toast('Mikrofon izni verilmedi'); }
  const ws = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws/mic?t=' + d.token);
  let rec = null, closed = false;
  const stop = () => {
    if (closed) return; closed = true;
    try { rec && rec.state !== 'inactive' && rec.stop(); } catch (e) {}
    st.getTracks().forEach(t => t.stop());
    try { ws.close(); } catch (e) {}
    mic = null; $('micbtn').textContent = '🎤 Mikrofonu aç'; $('micbtn').className = '';
    refresh();
  };
  mic = {stop};
  ws.onopen = () => {
    const o = {audioBitsPerSecond: 64000};
    if (MediaRecorder.isTypeSupported('audio/webm;codecs=opus')) o.mimeType = 'audio/webm;codecs=opus';
    rec = new MediaRecorder(st, o);
    rec.ondataavailable = e => { if (e.data.size && ws.readyState === 1) ws.send(e.data); };
    rec.start(100);
    $('micbtn').textContent = '⏹ Mikrofonu kapat'; $('micbtn').className = 'r';
  };
  ws.onmessage = e => { try { const m = JSON.parse(e.data); if (m.error) { toast(m.error); stop(); } } catch (x) {} };
  ws.onclose = stop; ws.onerror = stop;
}

async function botStatus() {
  const d = await call('/api/bot');
  if (d) $('botst').textContent = d.on ? '🟢 Bot çalışıyor' : '⚪ Bot kapalı';
}

async function saveTok() {
  const d = await call('/api/bot/token', {token: $('tok').value.trim()});
  if (d) { $('tok').value = ''; toast('Bot başlatıldı'); botStatus(); }
}

setInterval(refresh, 3000);
refresh(); botStatus();
</script></body></html>"""


async def index(request):
    voices = "".join(f"<option>{v}</option>" for v in core.GEMINI_VOICES)
    return web.Response(text=HTML.replace("{{VOICES}}", voices), content_type="text/html")


async def on_startup(_):
    await core.on_start(None)  # kayıtlı hesapları başlat
    tok = load_token()
    if tok:
        start_bot(tok)


def make_app():
    a = web.Application(middlewares=[core.auth], client_max_size=50 * 1024 ** 2)
    a.on_startup.append(on_startup)
    a.add_routes([
        web.get("/", index),
        web.get("/api/state", core.state),
        web.post("/api/joinall", core.joinall),
        web.post("/api/join", core.joinvc),
        web.post("/api/chat/start", core.chat_start),
        web.post("/api/chat/stop", core.chat_stop),
        web.post("/api/chat/mode", core.chat_mode),
        web.post("/api/ctl", core.ctl),
        web.post("/api/mic/start", core.mic_start),
        web.get("/ws/mic", core.mic_ws),
        web.get("/api/bot", bot_status),
        web.post("/api/bot/token", bot_token),
    ])
    return a


if __name__ == "__main__":
    web.run_app(make_app(), port=core.PORT)
