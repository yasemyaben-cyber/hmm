# Şölenler GPT — Aşama 4 (ses akışı + Gemini Live)

Bu sürüm, Aşama 3'te test edilen Telethon + Aiogram yönetim panelini korur ve PyTgCalls üzerinden sesli sohbetten gelen PCM karelerini Gemini Live'a aktarır. Gemini'nin ürettiği 24 kHz PCM ses tekrar Telegram sesli sohbetine gönderilir.

## Railway değişkenleri

Aşama 3'teki değişkenleri koruyun:

- `BOT_TOKEN`
- `ADMIN_ID`
- `API_ID`
- `API_HASH`
- `SESSION_STRING`
- `DB_PATH=/data/solenler.db`

Ekleyin:

- `GEMINI_API_KEY` — Google AI Studio API anahtarı
- `GEMINI_MODEL=gemini-2.5-flash-native-audio-preview-12-2025`
- `GEMINI_API_VERSION=v1alpha` (gönderdiğin kapsamlı Buse dosyasındaki Live API sürümüyle aynı)
- `GEMINI_VOICE=Aoede`
- `GEMINI_PERSONA` — isteğe bağlı karakter talimatı
- `REC_CHANNELS=1` — gelen akış mono ise; stereo akışta `2` yapın
- `VAD_THRESHOLD=250` — ses algılama eşiği

Railway Volume `/data` yoluna bağlı kalmalı. Session String ve API anahtarlarını kaynak koda yazmayın.

## Kullanım

1. ZIP içeriğini GitHub deposundaki Aşama 3 dosyalarının yerine yükleyin.
2. Railway Variables değerlerini kontrol edin ve yeniden deploy edin.
3. Bot panelinde `/start` açın, gerekirse `/setgroup -100...` ile hedefi kaydedin.
4. Önce grupta sesli sohbetin açık olduğundan emin olun.
5. `KATIL` düğmesine basın. Bot, sesin Gemini'ye aktarılacağını gruba mesajla bildirir; ardından gelen ses akışını açar.
6. `AYRIL` düğmesi Gemini görevlerini kapatır ve sesli sohbetten çıkar.

## Bu aşamada yapılan güncelleme

- Önceki hatalı `gemini-live-2.5-flash-native-audio` model adı kaldırıldı. Varsayılan model, gönderdiğin dosyada kullanılan `gemini-2.5-flash-native-audio-preview-12-2025` olarak ayarlandı.
- Gemini API sürümü `v1alpha` yapıldı; `GEMINI_API_VERSION` ile Railway üzerinden değiştirilebilir.
- Varsayılan persona Buse karakterine göre güncellendi. Railway Variables içinde eski `GEMINI_PERSONA` değişkeni varsa, o değer kodun varsayılanını ezer; Buse talimatlarının devreye girmesi için bu değişkeni güncelle veya kaldır.
- Bu paket kaynak kodu ve yapılandırma güncellemesidir; Railway üzerinde canlı Gemini bağlantısı henüz doğrulanmadı.

## Önemli sınırlamalar — bu aşama

- Bu sürüm gerçek gelen ses → Gemini → Telegram ses çıkışı prototipidir. Telegram SSRC kaynağını doğrulanmış Telegram kullanıcı ID'sine eşleyen katman henüz ekli değildir. Bu nedenle konuşmacı adıyla hitap etme ve yöneticiye özel konuşma henüz tamamlanmış değildir.
- Güvenlik için `YÖNETİCİ MODU` açıldığında kimliği doğrulanamayan ses işlenmez; mod açıkken bot cevap vermeyecektir.
- Sesli sohbet katılımcıları, seslerinin Gemini hizmetine aktarıldığını bilmelidir. Bot ham ses dosyası kaydetmez.
- İlk testte kısa bir cümle söyleyin. Railway loglarında `Gelen ses kaydı` ve `Gemini Live bağlantısı kuruldu` kayıtlarını kontrol edin.
- PyTgCalls sürümüne/akış kanal sayısına göre `REC_CHANNELS` ayarı gerekebilir. Ses algılanmıyorsa logları paylaşın; Session String veya API anahtarı paylaşmayın.

## Hafıza

Aşama 3'teki yönetici hafıza komutları korunmuştur. Bu sürüm henüz sesli konuşmaları otomatik olarak kalıcı hafızaya yazmaz.
