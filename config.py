# config.py
import os

# --- Telegram Hesap Bilgileri (Telethon için) ---
API_ID = 22475141
API_HASH = 'c96c46076101debf0bd78942a7c4ca84'
PHONE_NUMBER = '+905349184439'
SESSION_NAME_ENGINE = 'trading_engine_session'

# --- Kaynak ve Hedef Gruplar ---
SOURCE_GROUP_ID = -1001878414449

# --- Gemini API ---
GEMINI_API_KEY = 'AIzaSyBOlyg0o2uf_KM8aW72uekRZqcgMsxWvxE'
GEMINI_MODEL_NAME = "gemini-1.5-flash-latest"

# --- Binance API ---
BINANCE_API_KEY = 'Fl5eQNIncBGmmPj1B93iMP3gnVnpbhRcrfw4pHhaJHTnBxgBdFmv3Eog1fmi5lO1'
BINANCE_API_SECRET = 'QqIEFxQxyZpmPP1deFxYlbNxr206Qm0SeYpfAQFEPDsF31gS9RA2pKhWX0LRu3b1'
USE_BINANCE_TESTNET = False # GERÇEK İŞLEM İÇİN False YAPIN!

# --- Kullanıcı Arayüz Botu (Bildirimler ve Ayarlar için) ---
USER_BOT_TOKEN = '7194881298:AAEFBTmLvol2X76oDFm_Dl64Jf_kuAZ7sDQ'
ADMIN_USER_ID = 928741075

# --- Diğer Ayarlar ---
SETTINGS_FILE = 'settings.json'
# DATABASE_FILE = 'message_map.db' # Bu satır artık kullanılmıyor veya farklı bir amaçla kullanılabilir.
                                   # Yeni veritabanı için aşağıdaki DATABASE_NAME kullanılacak.

# === YENİ EKLENEN AYARLAR (Veritabanı ve Periyodik Kontrol İçin) ===
# SQLite veritabanı dosyasının adı
DATABASE_NAME = 'pending_orders.db'

# Bekleyen giriş emirlerinin TP'ye erken ulaşıp ulaşmadığını
# kontrol etme sıklığı (saniye cinsinden).
# 1 saat = 3600 saniye
# EARLY_TP_CHECK_INTERVAL_SECONDS = 1800
# ===================================================================
