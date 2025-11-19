# engine.py
# -*- coding: utf-8 -*-

# --- Gerekli Kütüphaneler ---
import logging
import asyncio
import json
import os
import re
import sys
import sqlite3 # SQLite için eklendi
from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_UP
import math
import time

# --- Proje Modülleri ---
try:
    import config
    import gemini_processor
    import telegram_notifier
    import binance_handler
    import db_handler # YENİ: Veritabanı modülümüzü import ediyoruz
except ImportError as e:
    print(f"[HATA] Gerekli modüller import edilemedi: {e}")
    sys.exit(1)

# --- Telegram Kütüphanesi ---
try:
    from telethon import TelegramClient, events, errors as telethon_errors
except ImportError:
    print("[HATA] telethon kütüphanesi bulunamadı. Lütfen yükleyin: pip install telethon")
    sys.exit(1)

# --- Google API Hataları (Opsiyonel) ---
try:
    from google.api_core import exceptions as google_exceptions
except ImportError:
    google_exceptions = None

# --- Logging Ayarları ---
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO,
    handlers=[logging.StreamHandler(sys.stdout)]
)
logging.getLogger('telethon').setLevel(logging.WARNING)
logging.getLogger('binance').setLevel(logging.WARNING)
logging.getLogger('urllib3').setLevel(logging.WARNING) # Binance kütüphanesinin içindeki gürültüyü azaltmak için
logger = logging.getLogger(__name__)

# --- Özel Hata Sınıfı ---
class CriticalApiError(Exception):
    pass

#Global Degiskenler
ENTRY_ORDER_FILL_CHECK_INTERVAL = 1800
ACTIVE_TRADE_MONITOR_INTERVAL = 3600

# --- Ayar Okuma --- (Bu fonksiyon aynı kalıyor)
def load_settings():
    settings_path = getattr(config, 'SETTINGS_FILE', 'settings.json')
    default_settings = {'trade_amount_usdt': 10.0, 'leverage': 5, 'trading_enabled': True}
    try:
        if not os.path.exists(settings_path) or os.path.getsize(settings_path) == 0:
             logger.warning(f"Ayar dosyası '{settings_path}' yok/boş. Varsayılanlar: {default_settings}")
             return default_settings
        with open(settings_path, 'r', encoding='utf-8') as f: settings = json.load(f)
        settings.setdefault('trade_amount_usdt', default_settings['trade_amount_usdt'])
        settings.setdefault('leverage', default_settings['leverage'])
        settings.setdefault('trading_enabled', default_settings['trading_enabled'])
        return settings
    except Exception as e: logger.error(f"Ayarlar yüklenirken hata: {e}. Varsayılanlar.", exc_info=False); return default_settings

# --- Gemini Veri Doğrulama --- (Bu fonksiyon aynı kalıyor)
def validate_extracted_data(data):
    if not isinstance(data, dict): return False, "Veri formatı sözlük değil."
    required_keys = ["sembol", "giris", "hedefler", "stop_loss"]
    for key in required_keys:
        if key not in data or data[key] is None or data[key] == '':
            if key == 'hedefler' and isinstance(data.get(key), list) and not data.get(key): logger.warning("Uyarı: 'hedefler' listesi boş."); continue
            return False, f"Zorunlu alan eksik/boş: '{key}'"
    if not isinstance(data["sembol"], str) or not data["sembol"].strip(): return False, "'sembol' geçersiz."
    if not isinstance(data["giris"], str) or not data["giris"].strip(): return False, "'giris' geçersiz."
    if not isinstance(data["hedefler"], list): return False, "'hedefler' liste değil."
    try:
        sl_price = Decimal(str(data["stop_loss"])); assert sl_price > 0
        if data["hedefler"]:
            for target in data["hedefler"]: assert Decimal(str(target)) > 0
    except: return False, f"Hedef/Stop geçersiz sayı: {data['hedefler']}, {data['stop_loss']}"
    return True, "Doğrulama başarılı."

# --- Giriş Fiyatı İşleme --- (Bu fonksiyon aynı kalıyor, önceki isteğinize göre güncellenmişti)
def process_entry_price(entry_str, direction):
    entry_str = str(entry_str).strip()
    prices = []
    normalized_entry_str = re.sub(r'\s+', ' ', entry_str)
    parts = re.split(r'\s*[-–_]\s*', normalized_entry_str)
    logger.debug(f"process_entry_price: Orijinal='{entry_str}', Normalize='{normalized_entry_str}', Parçalar={parts}")

    for part in parts:
        cleaned_part = part.strip()
        if not cleaned_part: continue
        try:
            decimal_ready_part = cleaned_part.replace(',', '.')
            if not re.fullmatch(r'\d+(\.\d+)?', decimal_ready_part):
                raise ValueError(f"Parça '{cleaned_part}' geçerli bir sayı formatında değil.")
            prices.append(Decimal(decimal_ready_part))
        except (InvalidOperation, ValueError, TypeError) as e:
             logger.error(f"Giriş fiyatı parçası '{part}' -> '{decimal_ready_part}' işlenemedi: {e}")
             return None, f"Giriş fiyatı '{entry_str}' işlenemedi (hatalı parça: '{part}')."

    if not prices: return None, f"'{entry_str}' geçerli sayı içermiyor."

    if len(prices) == 1:
        entry_price = prices[0]
        logger.info(f"Tek giriş fiyatı: {entry_price}")
        return entry_price, "Tek fiyat."
    elif len(prices) == 2:
        # İki fiyat varsa, metindeki sıraya göre İLKİNİ al (önceki isteğinize göre güncellendi).
        entry_price = prices[0]
        msg = f"Aralıktaki ilk fiyat ({entry_price}) seçildi."
        logger.info(f"Giriş aralığı '{entry_str}' -> {entry_price} ({msg})")
        return entry_price, msg
    else:
        logger.warning(f"Giriş fiyatı formatında ikiden fazla sayısal parça bulundu: '{entry_str}'. Bu durum beklenmiyor.")
        return None, f"Giriş fiyatı formatı anlaşılamadı (ikiden fazla fiyat bölümü): '{entry_str}'"


# --- YENİ/GÜNCELLENMİŞ: GİRİŞ EMRİ YAŞAM DÖNGÜSÜNÜ İZLEME GÖREVİ ---
async def handle_entry_order_lifecycle(
    entry_order_id: str,
    symbol: str,
    position_side: str,
    original_quantity: Decimal,
    planned_entry_price: Decimal,
    signal_tp_price_for_position: Decimal or None,
    signal_sl_price_for_position: Decimal or None,
    symbol_info: dict,
    leverage: int,
    original_message_id: int
):
    task_description = f"[YaşamDöngüsü {entry_order_id} ({symbol})]"
    logger.info(f"{task_description} İzleme başlatıldı. Plan. Giriş: {planned_entry_price}")
    check_interval = ENTRY_ORDER_FILL_CHECK_INTERVAL

    # Erken TP kontrolü için pending_entries'den sinyaldeki ilk TP'yi al
    # Bu, fonksiyonun başında bir kere yapılır.
    pending_entry_list_for_this = db_handler.get_all_pending_entries() # Bu hala tüm listeyi çekiyor, optimize edilebilir.
    current_pending_info = None
    for p_entry in pending_entry_list_for_this:
        if p_entry["order_id"] == entry_order_id:
            current_pending_info = p_entry
            break
    
    if not current_pending_info:
        logger.warning(f"{task_description} Başlangıçta pending_entries'de bulunamadı. Görev sonlandırılıyor.")
        return

    signal_tp_price_for_early_check = current_pending_info["tp_price"]

    try:
        while not stop_bot_flag.is_set(): # Ana izleme döngüsü
            await asyncio.sleep(check_interval)

            # Her döngüde, emrin hala pending_entries'de olup olmadığını kontrol et.
            # Eğer başka bir mekanizma (veya manuel) tarafından silindiyse, görevi sonlandır.
            if not next((item for item in db_handler.get_all_pending_entries() if item["order_id"] == entry_order_id), None):
                logger.info(f"{task_description} Emir pending_entries'de artık yok. Görev sonlandırılıyor.")
                return

            order_status, status_error = await binance_handler.get_order_status(symbol, entry_order_id)

            if status_error:
                logger.error(f"{task_description} Durum alınamadı: {status_error}")
                if "Order does not exist" in status_error: # Emir Binance'te yoksa
                    logger.warning(f"{task_description} Emir Binance'te bulunamadı. pending_entries'den siliniyor.")
                    db_handler.remove_pending_entry(entry_order_id)
                    return # Görevi sonlandır
                continue # API hatası, bir sonraki döngüde tekrar dene

            logger.info(f"{task_description} Durum: {order_status}")

            # --- DURUM KONTROLLERİ ---
            if order_status == "NEW":
                # "ERKEN TP" KONTROLÜ
                if signal_tp_price_for_early_check:
                    current_market_price, price_error = await binance_handler.get_current_market_price(symbol)
                    if not price_error and current_market_price is not None:
                        tp_hit_early = False
                        if position_side == "BUY" and current_market_price >= signal_tp_price_for_early_check and planned_entry_price < signal_tp_price_for_early_check:
                            tp_hit_early = True
                        elif position_side == "SELL" and current_market_price <= signal_tp_price_for_early_check and planned_entry_price > signal_tp_price_for_early_check:
                            tp_hit_early = True
                        
                        if tp_hit_early:
                            logger.warning(f"{task_description} GİRİŞE GELMEDEN TP'YE ULAŞILDI! Piyasa: {current_market_price}, Erken TP: {signal_tp_price_for_early_check}. Giriş emri iptal ediliyor...")
                            cancel_success, cancel_err_msg = await binance_handler.cancel_futures_order(symbol, entry_order_id)
                            db_handler.remove_pending_entry(entry_order_id)
                            
                            notification_msg = (f"⚠️ *Giriş Yapmadan TP'ye Ulaşıldı!*\n\n"
                                                f"Sembol: `{symbol}` ({position_side})\n"
                                                f"Plan. Giriş: `{planned_entry_price}` -> İptal Edildi (ID: `{entry_order_id}`)\n"
                                                f"Sinyal TP (Erken Kontrol): `{signal_tp_price_for_early_check}`\n"
                                                f"Güncel Fiyat: `{current_market_price}`\n")
                            if not cancel_success:
                                notification_msg += f"\nİPTAL HATASI: {cancel_err_msg}"
                                logger.error(f"{task_description} 'Erken TP' nedeniyle iptal edilemedi: {cancel_err_msg}!")
                            else:
                                logger.info(f"{task_description} 'Erken TP' nedeniyle başarıyla iptal edildi.")
                            telegram_notifier.send_notification(notification_msg)
                            return # Görevi sonlandır

            elif order_status == "FILLED":
                order_info_filled = await asyncio.to_thread(binance_handler.binance_client.futures_get_order, symbol=symbol, orderId=entry_order_id)
                actual_filled_price_str = order_info_filled.get('avgPrice', str(planned_entry_price))
                actual_filled_quantity_str = order_info_filled.get('executedQty', str(original_quantity))
                actual_filled_price = Decimal(actual_filled_price_str)
                actual_filled_quantity = Decimal(actual_filled_quantity_str)

                if actual_filled_price <= Decimal('0'): actual_filled_price = planned_entry_price
                if actual_filled_quantity <= Decimal('0'): actual_filled_quantity = original_quantity

                logger.info(f"{task_description} GİRİŞ EMRİ DOLDU! Gerçekleşen Fiyat: {actual_filled_price}, Miktar: {actual_filled_quantity}")
                db_handler.remove_pending_entry(entry_order_id)

                tp_order_id_for_active = None
                sl_order_id_for_active = None
                tp_sl_status_for_notification = "❔ TP/SL durumu bilinmiyor."

                if signal_tp_price_for_position and signal_sl_price_for_position:
                    valid_tp_sl_for_pos = False
                    if position_side == "BUY" and (signal_tp_price_for_position > actual_filled_price and signal_sl_price_for_position < actual_filled_price):
                        valid_tp_sl_for_pos = True
                    elif position_side == "SELL" and (signal_tp_price_for_position < actual_filled_price and signal_sl_price_for_position > actual_filled_price):
                        valid_tp_sl_for_pos = True
                    
                    if valid_tp_sl_for_pos:
                        logger.info(f"{task_description} Pozisyon açıldı. TP ({signal_tp_price_for_position}) ve SL ({signal_sl_price_for_position}) emirleri gönderiliyor...")
                        tp_s, sl_s, tp_id, sl_id, err_msg_tp_sl = await binance_handler.place_futures_tp_sl_orders(
                            symbol, position_side, actual_filled_quantity,
                            signal_tp_price_for_position, signal_sl_price_for_position, symbol_info
                        )
                        tp_order_id_for_active = tp_id
                        sl_order_id_for_active = sl_id
                        if tp_s and sl_s: tp_sl_status_for_notification = f"✅ TP (ID: {tp_id}) ve SL (ID: {sl_id}) emirleri gönderildi."
                        elif tp_s: tp_sl_status_for_notification = f"⚠️ Sadece TP (ID: {tp_id}) gönderildi, SL başarısız! {err_msg_tp_sl or ''}"
                        elif sl_s: tp_sl_status_for_notification = f"⚠️ Sadece SL (ID: {sl_id}) gönderildi, TP başarısız! {err_msg_tp_sl or ''}"
                        else: tp_sl_status_for_notification = f"❌ TP ve SL emirleri gönderilemedi! {err_msg_tp_sl or ''}"
                    else:
                        tp_sl_status_for_notification = "❌ TP/SL gönderilmedi (Gerçekleşen Girişe Göre Geçersiz Fiyatlar)"
                else:
                    tp_sl_status_for_notification = "❔ Sinyalde pozisyon için TP veya SL fiyatı eksik, TP/SL gönderilmedi."

                db_handler.add_active_trade(
                    symbol=symbol, position_side=position_side,
                    entry_price=actual_filled_price, quantity=actual_filled_quantity,
                    entry_order_id=entry_order_id,
                    take_profit_order_id=tp_order_id_for_active,
                    stop_loss_order_id=sl_order_id_for_active,
                    signal_tp_level=signal_tp_price_for_position,
                    signal_sl_level=signal_sl_price_for_position
                )
                telegram_notifier.send_notification(
                    f"🔄 *Giriş Emri Doldu & Pozisyon Açıldı!*\n\n"
                    f"Sembol: `{symbol}` ({position_side})\n"
                    f"Giriş Fiyatı (Ort.): `{actual_filled_price}`\nMiktar: `{actual_filled_quantity}`\n"
                    f"Giriş Emir ID: `{entry_order_id}`\n\n"
                    f"*{tp_sl_status_for_notification}*")
                return # Görev başarıyla tamamlandı

            elif order_status not in ["NEW", "PARTIALLY_FILLED", "PENDING_CANCEL"]:
                logger.warning(f"{task_description} Beklenmedik bir son duruma geçti: {order_status}. İzleme sonlandırılıyor.")
                db_handler.remove_pending_entry(entry_order_id)
                telegram_notifier.send_notification(f"ℹ️ Giriş emri `{entry_order_id}` ({symbol}) durumu `{order_status}` olarak değişti. Pozisyon açılmadı.")
                return # Görev sonlandı
            # PARTIALLY_FILLED durumu için özel bir işlem yok, döngü devam eder.

    except asyncio.CancelledError:
        logger.info(f"{task_description} Görev iptal edildi (muhtemelen bot kapanıyor).")
        # İptal durumunda, eğer emir hala pending_entries'de ise, orada kalır.
        # Bot yeniden başladığında tekrar ele alınır.
    except Exception as e_task_main:
        logger.error(f"{task_description} Ana izleme döngüsünde HATA: {e_task_main}", exc_info=True)
        # Kritik bir hata durumunda, emniyet olarak pending_entries'den silinebilir.
        # Ancak bu, hatanın nedenine bağlı. Şimdilik silmiyoruz, bot yeniden başladığında tekrar ele alınır.
        # if db_handler.get_all_pending_entries() and next((item for item in db_handler.get_all_pending_entries() if item["order_id"] == entry_order_id), None):
        #     db_handler.remove_pending_entry(entry_order_id)
    finally:
        logger.info(f"{task_description} İzleme görevi sonlandı/tamamlandı.")

# --- `handle_entry_order_lifecycle` FONKSİYONU SONU ---

# --- AKTİF POZİSYONLARI İZLEME VE TP/SL YÖNETİM GÖREVİ ---
async def monitor_open_trades_and_manage_tp_sl():
    logger.info(f"Aktif İşlem İzleme görevi başlatıldı (Kontrol Aralığı: {ACTIVE_TRADE_MONITOR_INTERVAL} sn).")
    while not stop_bot_flag.is_set():
        await asyncio.sleep(ACTIVE_TRADE_MONITOR_INTERVAL)
        try:
            open_trades_from_db = db_handler.get_open_trades() # DB'den 'OPEN' statüsündeki işlemleri al
            if not open_trades_from_db:
                logger.debug("monitor_open_trades: İzlenecek açık işlem yok.")
                continue

            logger.info(f"monitor_open_trades: {len(open_trades_from_db)} adet açık işlem kontrol ediliyor...")

            # Binance'ten tüm açık pozisyonları bir kere çekmek daha verimli olabilir
            all_binance_positions, pos_error = await binance_handler.get_open_positions()
            if pos_error:
                logger.error(f"monitor_open_trades: Binance'ten pozisyon bilgileri alınamadı: {pos_error}")
                continue # Bu döngüyü atla, bir sonrakinde tekrar dene

            # Binance pozisyonlarını sembole göre bir sözlüğe alalım
            binance_positions_map = {pos.get('symbol'): pos for pos in all_binance_positions}


            for trade in open_trades_from_db:
                trade_db_id = trade["trade_db_id"]
                symbol = trade["symbol"]
                db_tp_order_id = trade.get("take_profit_order_id")
                db_sl_order_id = trade.get("stop_loss_order_id")
                position_side = trade["position_side"] # DB'deki pozisyon yönü
                # Sinyaldeki orijinal TP/SL seviyelerini DB'den alıyoruz (db_handler'da eklemiştik)
                signal_tp_level_from_db = trade.get("signal_tp_level")
                signal_sl_level_from_db = trade.get("signal_sl_level")
                entry_price_from_db = trade["entry_price"]
                quantity_from_db = trade["quantity"]


                logger.debug(f"monitor_open_trades: {symbol} (DB ID: {trade_db_id}) kontrol ediliyor. DB TP ID: {db_tp_order_id}, SL ID: {db_sl_order_id}")

                # --- A) BOT YENİDEN BAŞLADIĞINDA EKSİK TP/SL EMİRLERİNİ GÖNDERME ---
                if (db_tp_order_id is None or db_sl_order_id is None) and \
                   signal_tp_level_from_db and signal_sl_level_from_db:
                    
                    # Pozisyon Binance'te hala açık mı diye kontrol et
                    current_pos_on_binance = binance_positions_map.get(symbol)
                    if not current_pos_on_binance or Decimal(current_pos_on_binance.get('positionAmt', '0')) == Decimal('0'):
                        logger.warning(f"{symbol} (DB ID: {trade_db_id}) için eksik TP/SL gönderilecekti ama pozisyon Binance'te kapalı görünüyor. DB durumu güncellenecek.")
                        # Bu durumu aşağıda pozisyon kapandı mı kontrolü ele alacak.
                    else:
                        logger.warning(f"İşlem {trade_db_id} ({symbol}) için TP/SL emir ID'leri DB'de eksik. Sinyal seviyeleriyle gönderilmeye çalışılacak: TP={signal_tp_level_from_db}, SL={signal_sl_level_from_db}")
                        
                        symbol_info_monitor = binance_handler.get_futures_symbol_info(symbol) # Senkron
                        if not symbol_info_monitor:
                            logger.error(f"Eksik TP/SL için sembol bilgisi ({symbol}) alınamadı.")
                            continue

                        # Fiyatların geçerliliğini kontrol et
                        can_send_tp_sl_retry = False
                        if position_side == "BUY" and (signal_tp_level_from_db > entry_price_from_db and signal_sl_level_from_db < entry_price_from_db):
                            can_send_tp_sl_retry = True
                        elif position_side == "SELL" and (signal_tp_level_from_db < entry_price_from_db and signal_sl_level_from_db > entry_price_from_db):
                            can_send_tp_sl_retry = True
                        
                        if can_send_tp_sl_retry:
                            logger.info(f"Eksik TP/SL emirleri için gönderme denemesi ({symbol})...")
                            tp_s, sl_s, new_tp_id, new_sl_id, err_msg = await binance_handler.place_futures_tp_sl_orders(
                                symbol, position_side, quantity_from_db, # DB'deki miktar ve giriş fiyatı
                                signal_tp_level_from_db, signal_sl_level_from_db, symbol_info_monitor
                            )
                            ids_updated = False
                            if tp_s and new_tp_id and db_tp_order_id is None:
                                db_tp_order_id = new_tp_id; ids_updated = True
                            if sl_s and new_sl_id and db_sl_order_id is None:
                                db_sl_order_id = new_sl_id; ids_updated = True
                            
                            if ids_updated:
                                db_handler.update_trade_tp_sl_ids(trade_db_id, db_tp_order_id, db_sl_order_id)
                                telegram_notifier.send_notification(f"ℹ️ Eksik TP/SL emirleri tamamlandı (Bot Yeniden Başlatıldı).\nSembol: `{symbol}`\nTP ID: `{db_tp_order_id or 'Yok'}`\nSL ID: `{db_sl_order_id or 'Yok'}`")
                            if err_msg and not (tp_s and sl_s):
                                logger.error(f"Eksik TP/SL gönderiminde hata ({symbol}): {err_msg}")
                                telegram_notifier.send_notification(f"⚠️ Eksik TP/SL gönderiminde hata.\nSembol: `{symbol}`\nHata: {err_msg}")
                        else:
                            logger.error(f"Eksik TP/SL için DB'deki sinyal seviyeleri geçersiz ({symbol}). Gönderilmedi.")
                # --- EKSİK TP/SL KONTROLÜ SONU ---


                # --- B) POZİSYON KAPANDI MI KONTROLÜ VE KALAN EMİRLERİ İPTAL ---
                current_binance_pos = binance_positions_map.get(symbol)
                position_is_closed_on_binance = True # Varsayım
                
                if current_binance_pos and Decimal(current_binance_pos.get('positionAmt', '0')) != Decimal('0'):
                    position_is_closed_on_binance = False # Hala açık pozisyon var
                elif not current_binance_pos: # Sembol API yanıtında hiç yoksa, pozisyon yoktur.
                    position_is_closed_on_binance = True
                    logger.info(f"Pozisyon {symbol} (DB ID: {trade_db_id}) Binance'te aktif pozisyonlar arasında bulunamadı, kapalı varsayılıyor.")
                
                if position_is_closed_on_binance:
                    logger.warning(f"POZİSYON KAPANDI (Binance'e göre): {symbol} (DB ID: {trade_db_id}). Kalan TP/SL emirleri kontrol ediliyor...")
                    closed_reason_determined = "bilinmiyor (muhtemelen manuel veya API dışı)"
                    
                    # Kalan TP emrini iptal et
                    if db_tp_order_id:
                        tp_status, _ = await binance_handler.get_order_status(symbol, db_tp_order_id)
                        if tp_status == "FILLED": closed_reason_determined = "TP ile kapandı"
                        elif tp_status in ["NEW", "PARTIALLY_FILLED"]:
                            logger.info(f"Pozisyon kapandı, açık kalan TP emri (ID: {db_tp_order_id}) iptal ediliyor ({symbol})...")
                            await binance_handler.cancel_futures_order(symbol, db_tp_order_id)
                    
                    # Kalan SL emrini iptal et
                    if db_sl_order_id:
                        sl_status, _ = await binance_handler.get_order_status(symbol, db_sl_order_id)
                        if sl_status == "FILLED": closed_reason_determined = "SL ile kapandı"
                        elif sl_status in ["NEW", "PARTIALLY_FILLED"]:
                            logger.info(f"Pozisyon kapandı, açık kalan SL emri (ID: {db_sl_order_id}) iptal ediliyor ({symbol})...")
                            await binance_handler.cancel_futures_order(symbol, db_sl_order_id)
                    
                    # Veritabanındaki durumu güncelle
                    db_handler.update_trade_status(trade_db_id, f"CLOSED_AUTO ({closed_reason_determined.split()[0] if ' ' in closed_reason_determined else closed_reason_determined})")
                    telegram_notifier.send_notification(
                        f"ℹ️ Pozisyon `{symbol}` (DB ID: {trade_db_id}) kapandı (Neden: {closed_reason_determined}).\n"
                        f"İlişkili açık kalmış olabilecek TP/SL emirleri iptal edildi."
                    )
                else: # Pozisyon Binance'te hala açıksa
                    logger.debug(f"Pozisyon {symbol} (DB ID: {trade_db_id}) Binance'te hala açık (Miktar: {current_binance_pos.get('positionAmt', '0')}).")
        
        except Exception as e_monitor_loop:
            logger.error(f"monitor_open_trades_and_manage_tp_sl döngüsünde hata: {e_monitor_loop}", exc_info=True)
    # while döngüsü sonu
# fonksiyon sonu


# --- Ana İşleyici (message_handler) ---
stop_bot_flag = asyncio.Event() # Bu global değişken aynı kalıyor

@events.register(events.NewMessage(chats=config.SOURCE_GROUP_ID))
async def message_handler(event):
    global stop_bot_flag
    if stop_bot_flag.is_set():
        logger.info("Bot durdurma bayrağı aktif, yeni mesaj işlenmiyor.")
        return

    message = event.message
    if not message or not message.text or not message.chat_id: return
    if message.chat_id != config.SOURCE_GROUP_ID: return

    logger.info(f"----- Yeni Mesaj Algılandı (ID: {message.id}) -----")
    signal_text = message.text

    # === A. İPTAL MESAJI KONTROLÜ ===
    try:
        is_cancel, cancel_symbol, cancel_reason_en, cancel_reason_tr, cancel_error = await gemini_processor.check_for_cancellation(signal_text)
        if cancel_error: logger.error(f"İptal kontrolü hatası: {cancel_error}")
        elif is_cancel and cancel_symbol:
            logger.warning(f"İPTAL/KAPATMA MESAJI TESPİT EDİLDİ! Sembol: {cancel_symbol}")
            notification_text = f"⚠️ *Sinyal İptali/Kapatma Algılandı!*\n\nSembol: `{cancel_symbol}`\n"
            if cancel_reason_tr: notification_text += f"Kapatma Nedeni: *{cancel_reason_tr}*\n"
            elif cancel_reason_en: notification_text += f"Neden (EN): `{cancel_reason_en}`\n"
            else: notification_text += f"Neden: Belirtilmemiş.\n"
            notification_text += f"\nLütfen `{cancel_symbol}` sembolüne ait açık emirlerinizi **manuel olarak kontrol edip gerekiyorsa Binance'ten iptal edin/kapatın!**"
            telegram_notifier.send_notification(notification_text)
            return
    except Exception as e: logger.error(f"İptal mesajı işlenirken genel hata: {e}", exc_info=True)

    # === B. NORMAL SİNYAL İŞLEME ===
    logger.info("Mesaj iptal değil, normal sinyal olarak işleniyor...")
    settings = load_settings()
    logger.info(f"Kullanılan ayarlar (Sinyal İşleme): {settings}")

    extracted_data = {} # Hata durumunda referans için
    try:
        # 1. Gemini Veri Çıkarma
        extracted_data, gemini_error, stop_signal = await gemini_processor.extract_signal_data_with_gemini(signal_text)
        if stop_signal: raise CriticalApiError(gemini_error)
        if gemini_error: logger.error(f"Gemini hatası: {gemini_error}"); return

        # 2. Veri Doğrulama
        is_valid, validation_message = validate_extracted_data(extracted_data)
        if not is_valid: logger.error(f"Geçersiz sinyal ({extracted_data.get('sembol')}): {validation_message}. Mesaj ID: {message.id}"); return

        # 3. Giriş Fiyatı İşleme
        direction = extracted_data.get("yon")
        entry_price_decimal, entry_message = process_entry_price(extracted_data["giris"], direction)
        if entry_price_decimal is None: logger.error(f"Giriş fiyatı hatası ({extracted_data.get('sembol')}): {entry_message}. Mesaj ID: {message.id}"); return

        # 4. Ayarları Kontrol Et
        if not settings.get('trading_enabled', False):
            logger.warning(f"İşlem yapma ayarı kapalı. Sinyal ({extracted_data.get('sembol')}) işlenmeyecek.")
            return
        user_margin_amount = Decimal(str(settings.get('trade_amount_usdt', 10.0)))
        leverage_from_settings = int(settings.get('leverage', 5)) # Ayarlardan gelen kaldıraç
        logger.info(f"Ayarlardan gelen kaldıraç kullanılacak: {leverage_from_settings}X")
        
        signal_leverage_in_signal_text = extracted_data.get('kaldirac') # Sinyaldeki kaldıraç (sadece loglama için)
        if signal_leverage_in_signal_text:
            try: logger.info(f"Sinyalde belirtilen kaldıraç (dikkate alınmayacak): {int(signal_leverage_in_signal_text)}X")
            except (ValueError, TypeError): logger.info(f"Sinyalde geçersiz bir kaldıraç değeri belirtilmiş (dikkate alınmayacak): {signal_leverage_in_signal_text}")
        
        logger.info(f"İşlem için kullanılacak başlangıç değerleri: Marjin={user_margin_amount} USDT, Kaldıraç={leverage_from_settings}X")

        # 5. Binance Hazırlık
        symbol_raw = extracted_data["sembol"].strip().upper(); symbol = symbol_raw.replace('/', '').replace('-', '')
        direction_processed = str(direction).upper() if direction else None
        if not direction_processed or direction_processed not in ["LONG", "SHORT"]:
            logger.error(f"Yön belirsiz veya geçersiz ({symbol}): {direction}. Mesaj ID: {message.id}")
            return
        side = "BUY" if direction_processed == "LONG" else "SELL"
        logger.info(f"İşlem için Hazırlık ({symbol}): Yön={direction_processed} ({side}), Planlanan Giriş Fiyatı={entry_price_decimal}")

        # 6. Binance Sembol Bilgisi
        symbol_info = binance_handler.get_futures_symbol_info(symbol) # Bu senkron çağrı
        if not symbol_info or symbol_info.get('status') != 'TRADING':
            status_msg = symbol_info.get('status') if symbol_info else 'Bilgi Alınamadı'
            error_text = f"❌ Sembol İşlemde Değil! ❌\nSembol: `{symbol}`\nDurum: `{status_msg}`\nBu sembol için işlem yapılamıyor."
            logger.error(error_text.replace("\n", " - "))
            telegram_notifier.send_notification(error_text)
            return
        tick_size=symbol_info['tick_size']; step_size=symbol_info['step_size']; min_qty=symbol_info['min_qty']; min_notional=symbol_info['min_notional']

        # 7. Kaldıracı Ayarla ve Doğrula
        leverage_to_set = leverage_from_settings # Her zaman ayarlardan gelen kaldıracı kullan
        leverage_set_success, leverage_error = await binance_handler.set_futures_leverage(symbol, leverage_to_set)
        if not leverage_set_success:
            logger.error(f"Kaldıraç ayarlanamadı ({symbol}): {leverage_error}. İşlem durduruldu.")
            telegram_notifier.send_notification(f"🔥 Kaldıraç Ayarlanamadı! 🔥\nSembol: `{symbol}`\nAyarlanan: {leverage_to_set}X\nHata: {leverage_error}")
            return
        
        await asyncio.sleep(0.5)
        verified_leverage_from_binance, leverage_check_error = await binance_handler.get_current_leverage(symbol)
        
        # Doğrulanan kaldıracı işlem için kullanacağımız son değer olarak belirleyelim
        final_leverage_for_trade = leverage_to_set 

        if leverage_check_error:
            logger.warning(f"Kaldıraç doğrulanamadı ({symbol}): {leverage_check_error}. Ayarlanan {leverage_to_set}X ile devam ediliyor.")
            # final_leverage_for_trade zaten leverage_to_set olarak ayarlı
        elif verified_leverage_from_binance != leverage_to_set:
            if verified_leverage_from_binance == 0:
                logger.warning(f"Kaldıraç doğrulamada Binance 0X döndürdü (muhtemelen pozisyon yok). Ayarlanan {leverage_to_set}X geçerli kabul ediliyor. ({symbol})")
                # final_leverage_for_trade zaten leverage_to_set olarak ayarlı
            else:
                error_msg_leverage = f"KRİTİK KALDIRAÇ UYUŞMAZLIĞI! Ayarlanan: {leverage_to_set}X, Binance'teki: {verified_leverage_from_binance}X. Sembol: {symbol}. İşlem durduruldu."
                logger.error(error_msg_leverage)
                telegram_notifier.send_notification(f"🔥 KRİTİK KALDIRAÇ UYUŞMAZLIĞI! 🔥\n{error_msg_leverage}")
                return
        logger.info(f"Kaldıraç Başarıyla Ayarlandı ve/veya Doğrulandı: {final_leverage_for_trade}X ({symbol})")
        
        # 8. Bakiye Kontrolü (Aynı)
        required_margin_check = user_margin_amount * Decimal('1.01')
        available_balance, balance_error = await binance_handler.check_futures_balance()
        if balance_error: logger.error(f"Bakiye kontrol hatası ({symbol}): {balance_error}"); return
        if available_balance is None or available_balance < required_margin_check:
            err_msg_balance = f"Yetersiz Bakiye! Gerekli (min): {required_margin_check:.2f} USDT, Var: {available_balance} USDT"
            logger.error(err_msg_balance + f" ({symbol})")
            telegram_notifier.send_notification(f"💰 Yetersiz Bakiye! 💰\n{err_msg_balance}\nSembol: `{symbol}`")
            return

        # 9. Miktar ve Fiyatı Ayarlama (Aynı)
        order_quantity=Decimal('0'); order_price=Decimal('0'); final_calculated_margin=user_margin_amount
        try:
            order_price = binance_handler.adjust_price_to_tick_size(entry_price_decimal, tick_size)
            if order_price <= 0: raise ValueError(f"Ayarlanmış fiyat ({order_price}) sıfır veya negatif olamaz.")
            position_value_usdt = user_margin_amount * Decimal(str(final_leverage_for_trade))
            quantity_raw = position_value_usdt / order_price
            order_quantity = binance_handler.adjust_quantity_to_step_size(quantity_raw, step_size)
            if order_quantity < min_qty:
                logger.warning(f"Hesaplanan miktar ({order_quantity}) min. ({min_qty}) altında. Min. ayarlanıyor. ({symbol})")
                order_quantity = min_qty
            current_notional = order_quantity * order_price
            if current_notional < min_notional:
                logger.warning(f"Notional düşük ({current_notional:.4f} < {min_notional}) ({symbol}). Miktar artırılacak...")
                required_qty_for_min_notional = (min_notional / order_price) * Decimal('1.001')
                adjusted_qty_for_min_notional = binance_handler.adjust_quantity_to_step_size(required_qty_for_min_notional, step_size)
                if adjusted_qty_for_min_notional < min_qty: adjusted_qty_for_min_notional = min_qty
                new_required_margin_for_notional = (adjusted_qty_for_min_notional * order_price / Decimal(str(final_leverage_for_trade))) * Decimal('1.01')
                if available_balance >= new_required_margin_for_notional:
                    logger.info(f"Miktar, min. notional için {adjusted_qty_for_min_notional}'e güncellendi. ({symbol})")
                    order_quantity = adjusted_qty_for_min_notional
                else:
                    err_msg_notional = f"Min. notional için bakiye yetersiz! Gerekli Marjin: {new_required_margin_for_notional:.2f}, Var: {available_balance}"
                    logger.error(err_msg_notional + f" ({symbol})")
                    telegram_notifier.send_notification(f"💰 Min. Notional Bakiye Yetersiz! 💰\n{err_msg_notional}\nSembol: `{symbol}`")
                    return
            final_calculated_margin = (order_quantity * order_price) / Decimal(str(final_leverage_for_trade))
            logger.info(f"✅ Son Emir Detayları ({symbol}): Miktar={order_quantity}, Fiyat={order_price}, Gerçek Marjin: {final_calculated_margin:.4f} USDT")
            if available_balance < final_calculated_margin * Decimal('1.005'):
                err_msg_final_balance = f"Son bakiye kontrolü BAŞARISIZ! Gerekli Marjin: {final_calculated_margin:.2f}, Var: {available_balance}"
                logger.error(err_msg_final_balance + f" ({symbol})")
                telegram_notifier.send_notification(f"💰 Son Bakiye Kontrolü Başarısız! 💰\n{err_msg_final_balance}\nSembol: `{symbol}`")
                return
        except Exception as e_calc: logger.error(f"Miktar/Fiyat hesaplama hatası ({symbol}): {e_calc}", exc_info=True); return

        # 10. SADECE GİRİŞ EMRİNİ GÖNDERME
        order_result, order_error = await binance_handler.place_futures_entry_order(
            symbol=symbol, side=side, quantity=order_quantity, entry_price=order_price
        )
        if order_error:
            logger.error(f"Giriş emri gönderilemedi ({symbol}): {order_error}")
            telegram_notifier.send_notification(f"❌ Giriş Emri Gönderilemedi! ❌\n{order_error}\nSembol: `{symbol}`")
            return

        entry_order_id = None
        entry_order_status = None

        if order_result and order_result.get('orderId'):
            entry_order_id = str(order_result.get('orderId'))
            entry_order_status = order_result.get('status')
            logger.info(f"Giriş emri başarıyla gönderildi ({symbol}): ID={entry_order_id}, Durum={entry_order_status}")

            # "Erken TP" izlemesi için sinyaldeki ilk TP fiyatını alalım
            signal_tp_price_for_early_check_db = None
            if extracted_data.get("hedefler"): # Hedefler listesi boş değilse
                try:
                    signal_tp_price_for_early_check_db = Decimal(str(extracted_data["hedefler"][0]))
                except (IndexError, InvalidOperation, ValueError): # Daha spesifik hatalar
                    logger.error(f"Sinyalden 'erken TP' için TP fiyatı alınamadı veya geçersiz ({symbol}).")
            
            # Pozisyon açılırsa kullanılacak TP ve SL fiyatlarını da alalım (handle_entry_order_lifecycle'a göndereceğiz)
            signal_tp_for_position_task = None
            signal_sl_for_position_task = None
            if extracted_data.get("hedefler"):
                try: signal_tp_for_position_task = Decimal(str(extracted_data["hedefler"][0]))
                except: pass # Hata zaten yukarıda benzer şekilde loglandı
            try:
                signal_sl_for_position_task = Decimal(str(extracted_data["stop_loss"]))
            except (InvalidOperation, ValueError, TypeError):
                logger.error(f"Sinyalden pozisyon SL fiyatı alınamadı veya geçersiz ({symbol}).")


            # Giriş emri "NEW" ise ve "erken TP" kontrolü için TP fiyatı varsa pending_entries'e ekle
            if entry_order_status == "NEW" and signal_tp_price_for_early_check_db:
                db_handler.add_pending_entry(
                    order_id=entry_order_id, symbol=symbol, side=side,
                    entry_price=order_price,  # Planlanan giriş fiyatı
                    tp_price=signal_tp_price_for_early_check_db, # Erken TP kontrolü için
                    quantity=order_quantity
                )
            elif entry_order_status != "NEW":
                logger.warning(f"Giriş emri {entry_order_id} ({symbol}) 'NEW' durumunda değil ({entry_order_status}). pending_entries'e eklenmeyecek ve 'erken TP' için izlenmeyecek.")
            
            # GİRİŞ EMRİNİN YAŞAM DÖNGÜSÜNÜ İZLEME GÖREVİNİ BAŞLAT
            # Bu görev, erken TP'yi de kontrol edecek ve dolunca TP/SL gönderecek.
            if entry_order_status == "NEW": # Sadece NEW ise izleme görevini başlat
                asyncio.create_task(
                    handle_entry_order_lifecycle( # Güncellenmiş fonksiyon adı ve parametreler
                        entry_order_id=entry_order_id,
                        symbol=symbol,
                        position_side=side, 
                        original_quantity=order_quantity,
                        planned_entry_price=order_price,
                        # handle_entry_order_lifecycle, erken TP için TP'yi DB'den okuyacak.
                        # Pozisyon açıldığında kullanılacak TP ve SL'i gönderiyoruz:
                        signal_tp_price_for_position=signal_tp_for_position_task,
                        signal_sl_price_for_position=signal_sl_for_position_task,
                        symbol_info=symbol_info,
                        leverage=final_leverage_for_trade, # İşlem için son belirlenen kaldıraç
                        original_message_id=message.id
                    )
                )
            
            # KULLANICIYA İLK BİLDİRİM (TP/SL'in sonra ayarlanacağını belirtir)
            initial_tp_sl_status_msg = "❔ (Giriş emri dolduktan sonra TP/SL ayarlanacak)"
            final_notification = (f"✅ *Giriş Emri Gönderildi!*\n\n"
                                f"Sembol: `{symbol}`\n" f"Yön: `{direction_processed}`\n"
                                f"Miktar: `{order_quantity}`\n" f"Plan. Giriş Fiyatı: `{order_price}`\n"
                                f"Kull. Marjin: `{final_calculated_margin:.2f} USDT` (Yaklaşık)\n"
                                f"Kaldıraç: `{final_leverage_for_trade}X`\n" f"Giriş Emir ID: `{entry_order_id}`\n"
                                f"Giriş Durumu: `{entry_order_status}`\n\n" f"*{initial_tp_sl_status_msg}*")
            telegram_notifier.send_notification(final_notification)
        else:
             logger.error(f"Giriş emri gönderildi ama sonuç alınamadı veya ID yok ({symbol}). Yanıt: {order_result}")
             telegram_notifier.send_notification(f"⚠️ Giriş Emri Gönderildi AMA Yanıt Alınamadı!\nSembol: `{symbol}`\nLütfen manuel kontrol edin.")
    
    except CriticalApiError as e_crit:
        logger.critical(f"message_handler içinde Kritik API Hatası ({getattr(e_crit, 'message', e_crit)}) ({extracted_data.get('sembol', 'Bilinmeyen Sembol') if extracted_data else 'Veri Yok'})")
        raise 
    except Exception as e_msg:
        logger.error(f"Mesaj (ID: {message.id}, Sembol: {extracted_data.get('sembol', 'Bilinmiyor') if extracted_data else 'Veri Çıkarılamadı'}) işlenirken genel hata: {e_msg}", exc_info=True)
        try:
            telegram_notifier.send_notification(f"⚠️ Bir sinyal işlenirken beklenmedik bir hata oluştu. Lütfen logları kontrol edin.\nMesaj ID: {message.id}")
        except Exception: pass

# --- ANA PROGRAM (main fonksiyonu) ---
async def main():
    global stop_bot_flag
    logger.info("Bot başlatılıyor... Ayarlar ve bağlantılar kontrol ediliyor...")

    # Başlangıç Kurulumları
    if not db_handler.setup_database():
        logger.critical("Veritabanı kurulumu BAŞARISIZ! Bot durduruluyor.")
        return
    if not gemini_processor.setup_gemini():
        logger.critical("Gemini API istemcisi başlatılamadı! Bot durduruluyor.")
        return
    if not binance_handler.initialize_binance_client():
        logger.critical("Binance API istemcisi başlatılamadı! Bot durduruluyor.")
        return

    client = TelegramClient(config.SESSION_NAME_ENGINE, config.API_ID, config.API_HASH,
                            connection_retries=None, retry_delay=10)
    
    # early_tp_task artık kullanılmıyor.
    active_trade_monitor_task = None # Sadece bu periyodik görevimiz kaldı.
    main_exception = None

    try:
        logger.info("Telegram İstemcisi bağlanmaya çalışıyor...")
        await client.connect()
        if not await client.is_user_authorized():
            logger.info("Telegram'a giriş yapmanız gerekiyor...")
            await client.send_code_request(config.PHONE_NUMBER)
            try:
                await client.sign_in(config.PHONE_NUMBER, input('Telegram kodunu girin: '))
            except telethon_errors.SessionPasswordNeededError:
                await client.sign_in(password=input('İki adımlı doğrulama şifrenizi girin: '))
        logger.info("Telegram İstemcisi başarıyla bağlandı.")
        
        client.add_event_handler(message_handler)
        logger.info(f"Kaynak grup ID'si ({config.SOURCE_GROUP_ID}) dinlenmeye başlandı.")

        # --- BOT YENİDEN BAŞLADIĞINDA BEKLEYEN GİRİŞ EMİRLERİ İÇİN İZLEME GÖREVLERİNİ YENİDEN BAŞLAT ---
        logger.info("Yarım kalmış olabilecek bekleyen giriş emirleri kontrol ediliyor...")
        try:
            existing_pending_entries = db_handler.get_all_pending_entries()
            if existing_pending_entries:
                logger.info(f"{len(existing_pending_entries)} adet yarım kalmış bekleyen giriş emri bulundu. Yaşam döngüsü izleme görevleri yeniden başlatılıyor...")
                for entry_db in existing_pending_entries:
                    # Bu görevlerin, giriş emri dolduğunda TP/SL gönderebilmesi için
                    # orijinal sinyaldeki TP ve SL fiyatlarına ihtiyacı var.
                    # Bu bilgiler pending_entries tablosunda şu an yok (sadece erken TP için TP var).
                    # Bu yüzden, yeniden başlatılan görevler TP/SL GÖNDEREMEYECEK.
                    # Sadece "erken TP" kontrolü yapacaklar ve emir dolduğunda
                    # pozisyonu active_trades'e (TP/SL ID'leri ve signal_tp/sl_level None olarak) kaydedecekler.
                    # Sonrasında monitor_open_trades_and_manage_tp_sl görevi bu eksikliği gidermeye çalışacak.

                    current_symbol_info_startup = binance_handler.get_futures_symbol_info(entry_db["symbol"]) # Senkron çağrı
                    current_settings_startup = load_settings()
                    current_leverage_startup = int(current_settings_startup.get('leverage', 5))

                    if current_symbol_info_startup:
                        logger.info(f"Yarım kalan giriş emri {entry_db['order_id']} ({entry_db['symbol']}) için yaşam döngüsü izleme görevi yeniden başlatılıyor.")
                        asyncio.create_task(
                            handle_entry_order_lifecycle(
                                entry_order_id=entry_db["order_id"],
                                symbol=entry_db["symbol"],
                                position_side=entry_db["side"],
                                original_quantity=entry_db["quantity"],
                                planned_entry_price=entry_db["entry_price"],
                                # Yeniden başlatmada, bu görev TP/SL gönderemez, çünkü orijinal sinyal SL'i yok.
                                # signal_tp_price_for_position ve signal_sl_price_for_position None olacak.
                                # handle_entry_order_lifecycle, TP/SL göndermeden önce bu değerleri kontrol etmeli.
                                signal_tp_price_for_position=None, # Ya da entry_db["tp_price"] kullanılabilir ama SL ne olacak?
                                signal_sl_price_for_position=None,
                                symbol_info=current_symbol_info_startup,
                                leverage=current_leverage_startup,
                                original_message_id=0 # Bilinmiyor, veya DB'ye eklenebilir
                            )
                        )
                    else:
                        logger.error(f"Yarım kalan emir {entry_db['order_id']} ({entry_db['symbol']}) için symbol_info alınamadı. İzleme başlatılamıyor.")
            else:
                logger.info("Yarım kalmış bekleyen giriş emri bulunamadı.")
        except Exception as e_startup_check:
            logger.error(f"Yarım kalan emirler kontrol edilirken hata: {e_startup_check}", exc_info=True)
        # ------------------------------------------------------------------------------------
        
        # SADECE active_trade_monitor_task başlatılacak
        active_trade_monitor_task = asyncio.create_task(monitor_open_trades_and_manage_tp_sl())
        logger.info(f"Aktif işlemler ve TP/SL yönetimi için izleme görevi ({ACTIVE_TRADE_MONITOR_INTERVAL}sn) başlatıldı.")

        try:
            telegram_notifier.send_notification(
                f"✅ **Bot Motoru Başarıyla Başlatıldı!** ✅\n"
                f"Kaynak Grup: `{config.SOURCE_GROUP_ID}`\n"
                f"Giriş Emri İzleme Aralığı: `{ENTRY_ORDER_FILL_CHECK_INTERVAL}`sn\n"
                f"Aktif İşlem İzleme Aralığı: `{ACTIVE_TRADE_MONITOR_INTERVAL}`sn"
            )
        except Exception as notify_err: logger.error(f"Başlangıç Telegram bildirimi gönderilemedi: {notify_err}")

        logger.info("Bot aktif ve Telegram mesajlarını dinliyor...")
        await client.disconnected

    except (KeyboardInterrupt, SystemExit):
        logger.info("Kullanıcı/sistem tarafından kapatma isteği alındı.")
        stop_bot_flag.set()
    except ConnectionError as e_conn:
        logger.critical(f"Telegram bağlantı hatası: {e_conn}. Bot durduruluyor.", exc_info=True)
        main_exception = e_conn
        stop_bot_flag.set()
    except CriticalApiError as e_crit_main:
        logger.critical(f"KRİTİK API HATASI (main): {e_crit_main}. Bot durduruluyor.")
        main_exception = e_crit_main
        stop_bot_flag.set()
    except Exception as e_main:
        logger.critical(f"Ana program döngüsünde beklenmedik HATA: {e_main}", exc_info=True)
        main_exception = e_main
        stop_bot_flag.set()
    finally:
        logger.info("Bot kapatma işlemleri başlatılıyor...")
        stop_bot_flag.set()

        # early_tp_task ile ilgili blok tamamen kaldırıldı.
        # if early_tp_task and not early_tp_task.done(): ...

        if active_trade_monitor_task and not active_trade_monitor_task.done():
            logger.info("Aktif işlem izleme görevi iptal ediliyor...")
            active_trade_monitor_task.cancel()
            try: await active_trade_monitor_task
            except asyncio.CancelledError: logger.info("Aktif işlem izleme görevi başarıyla iptal edildi.")
            except Exception as e_cancel_atm: logger.error(f"Aktif işlem izleme görevi iptal edilirken hata: {e_cancel_atm}")
        
        if main_exception:
            try: telegram_notifier.send_notification(f"💥 **KRİTİK BOT HATASI - Kapanış** 💥\nBot beklenmedik bir şekilde durdu!\n*Hata:* `{str(main_exception)[:1000]}`")
            except Exception: pass # Bildirim hatası olursa görmezden gel

        if client and client.is_connected():
            logger.info("Telegram istemcisi bağlantısı kesiliyor...")
            await client.disconnect()
            logger.info("Telegram istemcisi bağlantısı başarıyla kesildi.")
        
        logger.info("Tüm bekleyen asyncio görevleri iptal ediliyor (eğer varsa)...")
        tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        if tasks:
            logger.info(f"{len(tasks)} adet kalan görev iptal ediliyor...")
            for task in tasks: task.cancel()
            try: # İptallerin tamamlanmasını beklerken oluşabilecek hataları yakala
                await asyncio.gather(*tasks, return_exceptions=True)
            except Exception as e_gather:
                 logger.error(f"Görevler toplanırken hata: {e_gather}")
            logger.info("Kalan asyncio görevleri iptal edildi.")
        else:
            logger.info("İptal edilecek başka asyncio görevi yok.")

# --- Çalıştırma Bloğu --- (Aynı kalıyor)
if __name__ == '__main__':
    print(f"--- Otomatik Al-Sat Bot Motoru Başlatılıyor (İdeal Akış v1) ---") # Versiyon adı güncellenebilir
    settings_file_path = getattr(config, 'SETTINGS_FILE', 'settings.json')
    if not os.path.exists(settings_file_path):
        print(f"Uyarı: Ayar dosyası ({settings_file_path}) bulunamadı. Varsayılan ayarlar kullanılacak.")
        load_settings()
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n--- Program kullanıcı tarafından ana başlatma bloğunda durduruldu ---")
    except Exception as e_startup:
        print(f"\n--- Beklenmedik HATA (ana başlatma bloğu): {e_startup} ---")
        logger.exception("Ana program başlatma/çalıştırma sırasında kritik hata.")
    finally:
        print("--- Program sonlandırıldı. ---")
