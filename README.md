# Şölenler GPT — Aşama 3: Gerçek sesli sohbete katılma

## Bu aşamadaki özellikler
- Yönetim botunun KATIL butonu hedef grubu MTProto hesabıyla çözer.
- PyTgCalls `play(chat_id)` çağrısıyla dosya/ses göndermeden sessiz katılımcı olarak
  açık sesli sohbete katılmayı dener.
- AYRIL butonu `leave_call(chat_id)` ile gerçek bağlantıyı kapatır.
- Aynı anda tek hedef sesli sohbet bağlantısı yönetilir.
- Telethon oturumu ve PyTgCalls tek bir uzun ömürlü istemci olarak çalışır.

## Railway güncellemesi
1. ZIP içindeki dosyaları GitHub deposunun kök dizinine yükleyip eskileri değiştir.
2. Railway Variables içindeki mevcut değerleri koru:
   `BOT_TOKEN`, `ADMIN_ID`, `API_ID`, `API_HASH`, `SESSION_STRING`, `DB_PATH`.
3. Railway yeniden deploy etsin.
4. Hedef grup sesli sohbeti açıkken yönetim botunda KATIL'a bas.
5. Ayrılmak için AYRIL'a bas.

## Notlar
- Bu sürüm yalnızca sesli sohbete sessiz katılım ve ayrılma bağlantısını kurar.
- Gemini'ye ses aktarma, konuşmayı yazıya çevirme ve Gemini'nin sesli cevap üretmesi
  henüz bu aşamada yoktur.
- PyTgCalls ve Telethon'un güncel sürümleri Python 3.10+ gerektirir.
- Session String gizlidir; GitHub'a veya sohbetlere koymayın.
