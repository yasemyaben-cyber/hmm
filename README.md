# Şölenler GPT — Aşama 1

Bu sürüm Telegram yönetim botu panelini, yönetici ID kontrolünü, hedef grup ayarını,
yönetici modunu ve SQLite tabanlı kalıcı hafıza komutlarını kurar.

## Railway
1. Bu projeyi GitHub deposuna yükleyin.
2. Railway'de GitHub deposundan yeni servis oluşturun.
3. Variables bölümüne `.env.example` içindeki değişkenleri ekleyin.
4. Servise `/data` mount path'i ile bir Volume bağlayın.
5. Deploy edin.

## Komutlar
- `/start` — yönetim paneli
- `/setgroup -100...` — hedef grup ID'sini kaydet
- `/memory_add USER_ID | bilgi` — hafızaya bilgi ekle
- `/memory_list USER_ID` — hafızayı görüntüle
- `/memory_clear USER_ID` — kişinin hafızasını sil

## Önemli
Bu ilk aşamada KATIL ve AYRIL butonları henüz Telegram sesli sohbetine bağlanmaz.
Ses motoru, kullanıcı hesabının MTProto oturumu ve PyTgCalls ile ikinci aşamada
entegre edilecektir. API anahtarlarını veya SESSION_STRING değerini kimseyle paylaşmayın.
