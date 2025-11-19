# user_interface_bot.py
import logging
import json
import os
import threading # Dosya erişimi için kilit mekanizması
from telegram import Update, ReplyKeyboardMarkup, KeyboardButton
from telegram.ext import Application, CommandHandler, MessageHandler, filters, ContextTypes
from decimal import Decimal, InvalidOperation

# Proje içindeki config'i import et
import config
# Bildirim gönderme fonksiyonunu da import edelim (engine'den gelenleri loglamak için belki?)
import telegram_notifier

# --- Logging Ayarları ---
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
# httpx loglarını susturmak için (isteğe bağlı)
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

# --- Ayar Dosyası Kilidi ---
# Birden fazla isteğin aynı anda dosyaya yazmasını önlemek için
settings_lock = threading.Lock()

# --- Ayar Okuma/Yazma Fonksiyonları ---
def load_settings():
    """settings.json dosyasını güvenli bir şekilde okur."""
    with settings_lock: # Kilidi al
        try:
            # Eğer dosya yoksa veya boşsa, varsayılanlarla yeniden oluştur
            if not os.path.exists(config.SETTINGS_FILE) or os.path.getsize(config.SETTINGS_FILE) == 0:
                logger.warning(f"Ayar dosyası '{config.SETTINGS_FILE}' bulunamadı veya boş. Varsayılanlarla oluşturuluyor.")
                default_settings = {'trade_amount_usdt': 10.0, 'leverage': 5, 'trading_enabled': False}
                save_settings(default_settings) # Kaydetme fonksiyonunu çağır
                return default_settings

            with open(config.SETTINGS_FILE, 'r') as f:
                settings = json.load(f)
                # Eksik anahtarlar için varsayılanları ekle
                settings.setdefault('trade_amount_usdt', 10.0)
                settings.setdefault('leverage', 5)
                settings.setdefault('trading_enabled', False)
                return settings
        except json.JSONDecodeError:
            logger.error(f"AYAR DOSYASI BOZUK: '{config.SETTINGS_FILE}'. Varsayılanlar kullanılıyor.")
            return {'trade_amount_usdt': 10.0, 'leverage': 5, 'trading_enabled': False}
        except Exception as e:
            logger.error(f"Ayarlar yüklenirken bilinmeyen hata: {e}")
            return {'trade_amount_usdt': 10.0, 'leverage': 5, 'trading_enabled': False}

def save_settings(settings_data):
    """Ayarları settings.json dosyasına güvenli bir şekilde yazar."""
    with settings_lock: # Kilidi al
        try:
            with open(config.SETTINGS_FILE, 'w') as f:
                json.dump(settings_data, f, indent=2)
            logger.info(f"Ayarlar kaydedildi: {settings_data}")
            return True
        except Exception as e:
            logger.error(f"Ayarlar kaydedilirken hata: {e}")
            return False

# --- Yetkilendirme Kontrolü ---
async def is_admin(update: Update) -> bool:
    """Mesajın admin kullanıcıdan gelip gelmediğini kontrol eder."""
    if update.effective_user.id == config.ADMIN_USER_ID:
        return True
    else:
        logger.warning(f"Yetkisiz erişim denemesi: Kullanıcı ID {update.effective_user.id}")
        await update.message.reply_text("❌ Bu komutu kullanma yetkiniz yok.")
        return False

# --- Komut İşleyicileri ---
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/start komutu için hoşgeldin mesajı ve yardım."""
    if not await is_admin(update): return
    user_name = update.effective_user.first_name
    help_text = (
        f"Merhaba {user_name}! 👋 Ben senin Al-Sat Botu Yönetim Arayüzünüm.\n\n"
        "Kullanabileceğin komutlar:\n"
        "/miktar <sayı> - İşlem başına kullanılacak USDT miktarını ayarlar (örn: /miktar 50).\n"
        # "/miktar yuzde <sayı> - İşlem başına kullanılacak bakiye yüzdesini ayarlar (örn: /miktar yuzde 2). (Henüz Aktif Değil)\n"
        "/kaldirac <sayı> - Kullanılacak kaldıracı ayarlar (örn: /kaldirac 5).\n"
        "/baslat - Botun yeni sinyallerle işlem yapmasını etkinleştirir.\n"
        "/durdur - Botun yeni sinyallerle işlem yapmasını durdurur (mevcut işlemleri etkilemez).\n"
        "/durum - Mevcut ayarları ve işlem durumunu gösterir.\n"
        "/acil_durdur - Botun işlem yapmasını HEMEN durdurur ve bildirim gönderir.\n"
        "/help - Bu yardım mesajını gösterir."
    )
    await update.message.reply_text(help_text)

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/help komutu için."""
    await start(update, context) # /start ile aynı işlevi görsün

async def set_miktar(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """İşlem miktarını ayarlar."""
    if not await is_admin(update): return

    if not context.args:
        await update.message.reply_text("Lütfen bir miktar belirtin. Örnek: `/miktar 50`")
        return

    try:
        amount_str = context.args[0].replace(',', '.') # Virgülü noktaya çevir
        amount = Decimal(amount_str)
        if amount <= 0:
            await update.message.reply_text("❌ Miktar sıfırdan büyük olmalı.")
            return

        settings = load_settings()
        settings['trade_amount_usdt'] = float(amount) # JSON float kabul eder

        if save_settings(settings):
            await update.message.reply_text(f"✅ İşlem miktarı başarıyla `{amount}` USDT olarak ayarlandı.")
        else:
            await update.message.reply_text("❌ Ayarlar kaydedilirken bir hata oluştu.")

    except (InvalidOperation, ValueError):
        await update.message.reply_text("❌ Geçersiz miktar. Lütfen sadece sayı girin. Örnek: `/miktar 50.5`")
    except Exception as e:
        logger.error(f"/miktar işlenirken hata: {e}")
        await update.message.reply_text("❌ Miktar ayarlanırken bir hata oluştu.")

async def set_kaldirac(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Kaldıracı ayarlar."""
    if not await is_admin(update): return

    if not context.args:
        await update.message.reply_text("Lütfen bir kaldıraç değeri belirtin. Örnek: `/kaldirac 5`")
        return

    try:
        leverage = int(context.args[0])
        # Binance kaldıraç limitleri genellikle 1-125 arasındadır, basit bir kontrol ekleyelim
        if not 1 <= leverage <= 125:
            await update.message.reply_text("❌ Kaldıraç 1 ile 125 arasında olmalı.")
            return

        settings = load_settings()
        settings['leverage'] = leverage

        if save_settings(settings):
            await update.message.reply_text(f"✅ Kaldıraç başarıyla `{leverage}X` olarak ayarlandı.")
        else:
            await update.message.reply_text("❌ Ayarlar kaydedilirken bir hata oluştu.")

    except ValueError:
        await update.message.reply_text("❌ Geçersiz kaldıraç. Lütfen sadece tam sayı girin. Örnek: `/kaldirac 10`")
    except Exception as e:
        logger.error(f"/kaldirac işlenirken hata: {e}")
        await update.message.reply_text("❌ Kaldıraç ayarlanırken bir hata oluştu.")

async def get_durum(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Botun mevcut durumunu ve ayarlarını gösterir."""
    if not await is_admin(update): return

    settings = load_settings()
    status_text = "Aktif (Yeni Sinyalleri İşliyor)" if settings.get('trading_enabled') else "Pasif (Yeni Sinyalleri İşlemiyor)"
    amount = settings.get('trade_amount_usdt')
    leverage = settings.get('leverage')

    reply_text = f"⚙️ *Bot Durumu ve Ayarları* ⚙️\n\n" \
                 f"🔸 **İşlem Durumu:** {status_text}\n" \
                 f"🔸 **İşlem Miktarı:** `{amount}` USDT\n" \
                 f"🔸 **Kaldıraç:** `{leverage}X`\n\n" \
                 f"_(Not: Aktif pozisyon PNL bilgisi bu arayüzde henüz gösterilmemektedir.)_"

    await update.message.reply_text(reply_text, parse_mode='Markdown')

async def enable_trading(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """İşlem yapmayı etkinleştirir."""
    if not await is_admin(update): return
    settings = load_settings()
    settings['trading_enabled'] = True
    if save_settings(settings):
        await update.message.reply_text("✅ Bot **AKTİF**! Yeni sinyallerle işlem yapılacak.")
        logger.info("Trading enabled by user.")
    else:
        await update.message.reply_text("❌ Ayarlar kaydedilirken bir hata oluştu.")

async def disable_trading(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """İşlem yapmayı durdurur."""
    if not await is_admin(update): return
    settings = load_settings()
    settings['trading_enabled'] = False
    if save_settings(settings):
        await update.message.reply_text("✅ Bot **PASİF**! Yeni sinyallerle işlem yapılmayacak.")
        logger.info("Trading disabled by user.")
    else:
        await update.message.reply_text("❌ Ayarlar kaydedilirken bir hata oluştu.")

async def emergency_stop(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Botun işlem yapmasını hemen durdurur ve bildirim gönderir."""
    if not await is_admin(update): return
    settings = load_settings()
    settings['trading_enabled'] = False
    if save_settings(settings):
        alert_message = (
            "🚨🚨 ACİL DURDURMA AKTİF! 🚨🚨\n\n"
            "Botun yeni sinyallerle işlem yapması *durduruldu*.\n"
            "**ÖNEMLİ:** Bu komut, Binance üzerindeki *mevcut açık emirleri veya pozisyonları* otomatik olarak kapatmaz!\n"
            "Lütfen Binance hesabınızı manuel olarak kontrol edin ve gerekiyorsa müdahale edin."
        )
        await update.message.reply_text(alert_message, parse_mode='Markdown')
        # Engine tarafına da bildirim gönderelim (engine loglarında görünür)
        telegram_notifier.send_notification(alert_message)
        logger.warning("!!! ACİL DURDURMA KOMUTU ALINDI !!! Trading disabled.")
    else:
        await update.message.reply_text("❌ Ayarlar kaydedilirken bir hata oluştu, acil durdurma başarısız olabilir!")


# --- Ana Fonksiyon ---
def main() -> None:
    """Botu başlatır."""
    # Token kontrolü
    if not config.USER_BOT_TOKEN or config.USER_BOT_TOKEN == 'YOUR_BOTFATHER_BOT_TOKEN':
        logger.critical("Kullanıcı Arayüz Bot Token (config.py) ayarlanmamış! Bot başlatılamıyor.")
        return
    if not config.ADMIN_USER_ID or config.ADMIN_USER_ID == 123456789:
        logger.critical("Admin Kullanıcı ID (config.py) ayarlanmamış! Bot başlatılamıyor.")
        return

    # Uygulamayı oluştur
    application = Application.builder().token(config.USER_BOT_TOKEN).build()

    # Komut işleyicilerini ekle
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("miktar", set_miktar))
    application.add_handler(CommandHandler("kaldirac", set_kaldirac))
    application.add_handler(CommandHandler("durum", get_durum))
    application.add_handler(CommandHandler("baslat", enable_trading))
    application.add_handler(CommandHandler("durdur", disable_trading))
    application.add_handler(CommandHandler("acil_durdur", emergency_stop))

    # Bilinmeyen komutlar için (opsiyonel)
    # async def unknown(update: Update, context: ContextTypes.DEFAULT_TYPE):
    #     if await is_admin(update): await update.message.reply_text("❓ Anlamadım? Yardım için /help yazın.")
    # application.add_handler(MessageHandler(filters.COMMAND, unknown))

    # Botu başlat
    logger.info("Kullanıcı Arayüz Botu başlatılıyor...")
    application.run_polling()
    logger.info("Kullanıcı Arayüz Botu durduruldu.")


if __name__ == '__main__':
    main()