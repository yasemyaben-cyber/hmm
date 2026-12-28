# Şölenler GPT — Aşama 2: Grup hedefi çözümleme

## Güncellemeler
- `/setgroup` komutu sayısal grup ID'si, `@kullaniciadi`, `https://t.me/kullaniciadi`,
  `https://t.me/+DavetKodu` ve eski `joinchat` davet biçimlerini kabul eder.
- KATIL butonu, `API_ID`, `API_HASH` ve `SESSION_STRING` üzerinden Telethon ile hedefi çözmeyi dener.
- `/target` kayıtlı hedefi gösterir.
- Özel davet bağlantıları, oturum hesabının gruba katılmasına izin veriyorsa içe aktarılır.

## Railway
Önceki Railway Variables değerlerini koru. `API_ID`, `API_HASH` ve `SESSION_STRING` artık
KATIL butonunun hedef grubu doğrulaması için de kullanılır. `/data` Volume bağlı olmalı.

## Şeffaf durum
Bu aşama hedef grubu bulur ve erişimi doğrular. Henüz canlı sesli sohbetine katılmaz.
PyTgCalls canlı ses bağlantısı ve Gemini ses akışı ayrı entegrasyon adımıdır.
Özel davet linkiyle gruba katılma, Telegram hesabının daveti kullanma iznine bağlıdır.
