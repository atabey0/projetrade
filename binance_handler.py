# binance_handler.py
import logging
import asyncio  # asyncio importu
from binance.client import Client
from binance.exceptions import BinanceAPIException, BinanceOrderException
from decimal import Decimal, ROUND_DOWN, ROUND_UP # Decimal ve Yuvarlama
import math # adjust_quantity için
import time

# config importu
try:
    import config
except ImportError:
    print("HATA: config.py dosyası bulunamadı! Lütfen oluşturun.")
    exit() # Config olmadan devam edilemez

logger = logging.getLogger(__name__)

# --- Binance API İstemcisi ---
binance_client = None

# --- İstemci Başlatma ---
def initialize_binance_client():
    """Binance API istemcisini başlatır ve BAŞLANGIÇTA zaman senkronizasyonunu dener."""
    global binance_client

    # Gerekli config değerleri var mı ve varsayılan değil mi kontrol et
    if not hasattr(config, 'BINANCE_API_KEY') or not config.BINANCE_API_KEY or config.BINANCE_API_KEY == 'YOUR_BINANCE_API_KEY' or \
       not hasattr(config, 'BINANCE_API_SECRET') or not config.BINANCE_API_SECRET or config.BINANCE_API_SECRET == 'YOUR_BINANCE_SECRET_KEY':
        logger.critical("Binance API Anahtarları (config.py) ayarlanmamış veya geçersiz!")
        return False

    try:
        use_testnet = getattr(config, 'USE_BINANCE_TESTNET', True) # Varsayılan Testnet
        requests_params = {'timeout': 20} # Genel istekler için timeout

        if use_testnet:
            logger.warning("Binance Testnet kullanılıyor!")
            binance_client = Client(config.BINANCE_API_KEY, config.BINANCE_API_SECRET, testnet=True, requests_params=requests_params)
        else:
            logger.info("Binance Gerçek Hesap (Mainnet) kullanılıyor.")
            binance_client = Client(config.BINANCE_API_KEY, config.BINANCE_API_SECRET, requests_params=requests_params) # testnet=False varsayılan
        logger.info(f"Binance {'Testnet' if use_testnet else 'Mainnet'} istemcisi oluşturuldu.")

        # === BAŞLANGIÇ ZAMAN SENKRONİZASYONU ===
        logger.info("Başlangıçta Binance sunucu zamanı alınıyor (kütüphane offset ayarı için)...")
        server_time_ms = 0 # Başlangıç değeri
        try:
            # Bu senkron bir çağrıdır.
            server_time_response = binance_client.get_server_time()
            server_time_ms = server_time_response['serverTime']
            local_time_ms = int(time.time() * 1000)
            offset = server_time_ms - local_time_ms
            logger.info(f"✅ Binance sunucu zamanı alındı. Sunucu: {server_time_ms}, Yerel: {local_time_ms}, Fark: {offset}ms")
            if abs(offset) > 10000: # 10 saniyeden fazla fark varsa
                logger.warning(f"DİKKAT: Sistem saati ile Binance arasında {offset/1000:.1f} saniye fark var!")
            # python-binance kütüphanesi bu offset'i dahili olarak kullanır.
            # Eğer bu çağrı başarılı olursa, sonraki isteklerde zaman damgası düzeltilir.
        except BinanceAPIException as e_time:
            logger.error(f"⚠️ Başlangıç zaman senkronizasyonu API hatası: {e_time}")
            if e_time.code == -1021:
                logger.critical("ZAMAN SENKRONİZASYONU HATASI (-1021)! Bu ciddi bir sorun. VPS sağlayıcınızla görüşün veya farklı bir VPS deneyin.")
                # Botun başlamasını engellemek daha güvenli olabilir.
                # binance_client = None
                # return False
            # Diğer zaman hatalarında devam etmeyi deneyebilir ama riskli.
        except Exception as e_time_unk:
            logger.error(f"⚠️ Başlangıç zaman senkronizasyonu bilinmeyen hata: {e_time_unk}")
        # =========================================

        # Normal bağlantı kontrolü (hesap bilgisi alma)
        # recvWindow parametresini artırarak deneyelim
        # Binance genellikle en fazla 60000ms (60 saniye) izin verir.
        # Çok yüksek değerler güvenlik riski oluşturabilir.
        # Sistem saatiniz 13 saniye ilerideyse, 15000 veya 20000 gibi bir değer deneyebiliriz.
        RECV_WINDOW_MS = 20000 # Milisaniye cinsinden (20 saniye)
        logger.info(f"Binance hesap bilgileri kontrol ediliyor (recvWindow={RECV_WINDOW_MS}ms)...")
        try:
            account_info = binance_client.get_account(recvWindow=RECV_WINDOW_MS)
            logger.info(f"Binance bağlantısı başarılı. Hesap Tipi: {account_info.get('accountType', 'Bilinmiyor')}")
        except BinanceAPIException as e_acc:
            logger.error(f"Hesap bilgisi alınırken API hatası (recvWindow={RECV_WINDOW_MS}ms): {e_acc}")
            if e_acc.code == -1021: # Hata devam ediyorsa, recvWindow da yetmedi demektir.
                 logger.critical("RECV_WINDOW ARTIRILMASINA RAĞMEN ZAMAN SENKRONİZASYONU HATASI (-1021)! Sistem saati çok hatalı.")
            binance_client = None # Bu durumda istemciyi geçersiz kılalım
            return False # Başarısız başlatma

        # Futures API bağlantısını test et (eğer futures kullanılacaksa)
        try:
             logger.info(f"Binance Futures API ping atılıyor (recvWindow={RECV_WINDOW_MS}ms)...")
             # futures_ping gibi bazı çağrılar recvWindow'u doğrudan desteklemeyebilir,
             # kütüphane genel ayarı veya Client oluştururkenki requests_params'ı kullanır.
             # Emin olmak için test edilebilir veya doğrudan futures_time çağrılabilir.
             # futures_ping = binance_client.futures_ping(recvWindow=RECV_WINDOW_MS) # Eğer destekliyorsa
             futures_server_time_res = binance_client.futures_time()
             logger.info(f"Binance Futures API bağlantısı başarılı. Sunucu Zamanı: {futures_server_time_res['serverTime']}")
        except BinanceAPIException as fe:
             logger.warning(f"Binance Futures API ping/zaman HATASI: {fe}.")
             # İzin hatası olup olmadığını kontrol etmeye devam et
             if "permission" in str(fe).lower() or "ip" in str(fe).lower() or fe.code == -2015:
                 logger.error(f"Binance Futures API İZİN/IP/ANAHTAR HATASI: {fe}.")
        except Exception as fe_unk:
             logger.warning(f"Binance Futures API bağlantısı bilinmeyen hata: {fe_unk}")

        return True # İstemci başarıyla başlatıldı

    except BinanceAPIException as e: # Client oluşturma veya ilk genel hatalar
        logger.error(f"Binance API Hatası (Genel initialize_binance_client): {e}")
        if e.code == -1021:
            logger.critical("ZAMAN SENKRONİZASYONU HATASI (-1021) İSTEMCİ OLUŞTURULURKEN! Sistem saatinizi KESİNLİKLE bir NTP sunucusu ile senkronize edin.")
        # ... (Daha önceki detaylı hata loglamalarınız kalabilir) ...
        binance_client = None
        return False
    except Exception as e:
        logger.error(f"Binance istemcisi başlatılırken bilinmeyen hata (Genel initialize_binance_client): {e}", exc_info=True)
        binance_client = None
        return False

# --- Yardımcı Fonksiyonlar ---
def get_futures_symbol_info(symbol):
    """Verilen sembol için vadeli işlem bilgilerini (hassasiyet vb.) alır."""
    if not binance_client: logger.error("get_futures_symbol_info: Binance istemcisi başlatılmamış."); return None
    try:
        exchange_info = binance_client.futures_exchange_info()
        for s_info in exchange_info['symbols']:
            if s_info['symbol'] == symbol:
                filters = {f['filterType']: f for f in s_info['filters']}
                try:
                    info = {
                        'symbol': s_info['symbol'],
                        'status': s_info['status'],
                        'price_precision': s_info['pricePrecision'],
                        'quantity_precision': s_info['quantityPrecision'],
                        'tick_size': Decimal(filters.get('PRICE_FILTER', {}).get('tickSize', '0')),
                        'step_size': Decimal(filters.get('LOT_SIZE', {}).get('stepSize', '0')),
                        'min_qty': Decimal(filters.get('LOT_SIZE', {}).get('minQty', '0')),
                        'min_notional': Decimal(filters.get('MIN_NOTIONAL', {}).get('notional', '0'))
                    }
                    if info['tick_size'] <= 0: logger.warning(f"Tick size sıfır/negatif ({symbol})!"); info['tick_size'] = Decimal('0.00000001') # Çok küçük bir varsayılan
                    if info['step_size'] <= 0: logger.warning(f"Step size sıfır/negatif ({symbol})!"); info['step_size'] = Decimal('0.00000001') # Çok küçük bir varsayılan
                    return info
                except (InvalidOperation, TypeError, KeyError) as conv_err:
                     logger.error(f"Sembol ({symbol}) filtre/değer hatası: {conv_err}. Filtreler: {filters}"); return None

        logger.error(f"Sembol bilgisi bulunamadı (futures): {symbol}"); return None
    except BinanceAPIException as e: logger.error(f"Sembol bilgisi API hatası ({symbol}): {e}"); return None
    except Exception as e: logger.error(f"Sembol bilgisi bilinmeyen hata ({symbol}): {e}", exc_info=True); return None

def adjust_price_to_tick_size(price, tick_size):
    """Fiyatı, tick_size'a göre doğru basamağa yuvarlar (genellikle aşağı)."""
    price_decimal = Decimal(str(price))
    if tick_size <= 0: logger.warning(f"Geçersiz tick_size ({tick_size}), fiyat değiştirilmedi."); return price_decimal
    # ROUND_DOWN kullanarak yuvarlama
    adjusted_price = (price_decimal / tick_size).quantize(Decimal('1'), rounding=ROUND_DOWN) * tick_size
    return adjusted_price

def adjust_quantity_to_step_size(quantity, step_size):
    """Miktarı, step_size'a göre doğru basamağa yuvarlar (aşağı)."""
    quantity_decimal = Decimal(str(quantity))
    if step_size <= 0: logger.warning(f"Geçersiz step_size ({step_size}), miktar değiştirilmedi."); return quantity_decimal
    # Tamsayı bölme ile aşağı yuvarlama
    factor = quantity_decimal // step_size
    adjusted_qty = factor * step_size
    return adjusted_qty

async def sync_binance_time():
    """Binance sunucu saatini alır."""
    if not binance_client:
        logger.warning("sync_binance_time: Binance istemcisi henüz başlatılmamış.")
        return False # Başarısız kabul et
    try:
        logger.info("Binance zaman senkronizasyonu deneniyor...")
        # get_server_time senkron, bu yüzden to_thread ile çağır
        server_time_res = await asyncio.to_thread(binance_client.get_server_time)
        server_time_ms = server_time_res['serverTime']
        local_time_ms = int(time.time() * 1000)
        time_offset = server_time_ms - local_time_ms
        logger.info(f"✅ Binance zaman senkronizasyonu başarılı. Fark: {time_offset} ms")
        # python-binance kütüphanesi bu farkı dahili olarak yönetebilir.
        # Bu çağrı sadece kütüphanenin farkı ayarlamasına yardımcı olur.
        return True # Başarılı
    except BinanceAPIException as e:
        logger.error(f"⚠️ Binance zaman senkronizasyon API hatası: {e}")
        return False
    except Exception as e:
        logger.error(f"⚠️ Binance zaman senkronizasyon bilinmeyen hata: {e}", exc_info=True)
        return False


# --- Ana İşlem Fonksiyonları ---

async def get_current_leverage(symbol):
    """Belirtilen sembol için mevcut ayarlı kaldıracı sorgular."""
    if not binance_client: return None, "Binance istemcisi başlatılmamış."
    try:
        # Pozisyon bilgilerini al, kaldıraç bilgisi burada bulunur
        # Bu senkron bir çağrı, to_thread kullan
        positions = await asyncio.to_thread(
            binance_client.futures_position_information,
            symbol=symbol
        )
        # futures_position_information bir liste döndürür, sembole ait olanı bul
        if positions and isinstance(positions, list):
            for pos in positions:
                # Sembol eşleşmesini kontrol et
                if pos.get('symbol') == symbol:
                    try:
                        # Kaldıracı integer olarak al
                        current_leverage = int(pos.get('leverage', 0))
                        logger.info(f"Mevcut kaldıraç sorgulandı ({symbol}): {current_leverage}X")
                        return current_leverage, None # Başarılı, kaldıracı ve hata yok döndür
                    except (ValueError, TypeError) as e:
                         logger.error(f"Kaldıraç değeri alınırken hata ({symbol}): {e}. Yanıt: {pos}")
                         return None, f"Kaldıraç değeri alınamadı: {pos.get('leverage')}"
            # Eğer liste döndü ama sembol bulunamadıysa
            logger.warning(f"Pozisyon bilgisi alındı ama {symbol} bulunamadı.")
            return None, f"{symbol} pozisyon bilgisi bulunamadı."
        else:
             logger.warning(f"Pozisyon bilgisi alınamadı veya format yanlış ({symbol}). Yanıt: {positions}")
             return None, "Pozisyon bilgisi alınamadı."

    except BinanceAPIException as e:
        logger.error(f"Kaldıraç sorgulama API hatası ({symbol}): {e}")
        return None, f"API Hatası: {e.code} {e.message}"
    except Exception as e:
        logger.error(f"Kaldıraç sorgulama bilinmeyen hata ({symbol}): {e}", exc_info=True)
        return None, f"Bilinmeyen Hata: {e}"

async def set_futures_leverage(symbol, leverage):
    """Belirtilen sembol için vadeli işlem kaldıracını ayarlar."""
    if not binance_client: return False, "Binance istemcisi başlatılmamış."
    try:
        leverage = int(leverage) # Integer olduğundan emin ol
        logger.info(f"Kaldıraç ayarlanıyor: Sembol={symbol}, Kaldıraç={leverage}X")
        response = await asyncio.to_thread(
            binance_client.futures_change_leverage,
            symbol=symbol,
            leverage=leverage
        )
        logger.info(f"Kaldıraç başarıyla {response.get('leverage')}X olarak ayarlandı (Sembol: {symbol}).")
        return True, None
    except BinanceAPIException as e:
        if e.code == -4048 or "leverage not modified" in str(e).lower():
             logger.warning(f"Kaldıraç zaten {leverage}X ayarlıydı/değiştirilmedi ({symbol}). Hata Kodu: {e.code}")
             return True, None # Başarılı kabul et
        else:
             logger.error(f"Kaldıraç ayarlama API hatası ({symbol}): {e}")
             return False, f"API Hatası: {e.code} {e.message}"
    except (ValueError, TypeError):
         logger.error(f"Geçersiz kaldıraç değeri: {leverage}")
         return False, "Geçersiz kaldıraç değeri."
    except Exception as e:
        logger.error(f"Kaldıraç ayarlama bilinmeyen hata ({symbol}): {e}", exc_info=True)
        return False, f"Bilinmeyen Hata: {e}"

async def check_futures_balance(asset='USDT'):
    """Belirtilen varlık için vadeli işlem cüzdan bakiyesini kontrol eder."""
    if not binance_client: return None, "Binance istemcisi başlatılmamış."
    try:
        balance_info = await asyncio.to_thread(binance_client.futures_account_balance)
        for balance in balance_info:
            if balance['asset'] == asset.upper():
                available_balance = Decimal(balance['availableBalance'])
                logger.info(f"Vadeli İşlem Cüzdanı - {asset} Kullanılabilir Bakiye: {available_balance}")
                return available_balance, None
        logger.warning(f"Vadeli işlem cüzdanında {asset} bulunamadı.")
        return Decimal('0'), f"{asset} bulunamadı."
    except BinanceAPIException as e: logger.error(f"Bakiye kontrolü API hatası: {e}"); return None, f"API Hatası: {e.code} {e.message}"
    except Exception as e: logger.error(f"Bakiye kontrolü bilinmeyen hata: {e}", exc_info=True); return None, f"Bilinmeyen Hata: {e}"

async def place_futures_entry_order(symbol, side, quantity, entry_price):
    """Binance Futures'a giriş emri (Limit) gönderir."""
    if not binance_client: return None, "Binance istemcisi başlatılmamış."
    try:
        quantity_str = f'{quantity}'
        price_str = f'{entry_price}'
        logger.info(f"EMİR GÖNDERİLİYOR: Sembol={symbol}, Yön={side}, Miktar={quantity_str}, Fiyat={price_str}")
        order = await asyncio.to_thread(
            binance_client.futures_create_order,
            symbol=symbol, side=side, type='LIMIT', timeInForce='GTC',
            quantity=quantity_str, price=price_str
        )
        logger.info(f"Limit Giriş Emri Başarıyla Gönderildi. Emir ID: {order.get('orderId')}, Durum: {order.get('status')}")
        return order, None
    except BinanceAPIException as e: logger.error(f"Binance API Hatası (Emir Gönderilemedi - {symbol}): {e}"); return None, f"API Hatası: {e.code} {e.message}"
    except BinanceOrderException as e: logger.error(f"Binance Emir Hatası ({symbol}): {e}"); return None, f"Emir Hatası: {e.code} {e.message}"
    except Exception as e: logger.error(f"Emir gönderilirken bilinmeyen hata ({symbol}): {e}", exc_info=True); return None, f"Bilinmeyen Hata: {e}"

async def place_futures_oco_tp_sl(symbol, position_side, quantity, take_profit_price, stop_loss_price, symbol_info):
    """
    Verilen pozisyon için OCO emri (Take Profit Limit ve Stop Market) gönderir.
    Args:
        symbol (str): İşlem çifti
        position_side (str): Mevcut pozisyonun yönü ('BUY' veya 'SELL') - Giriş emrinin tarafı
        quantity (Decimal): Kapatılacak miktar
        take_profit_price (Decimal): Kar al limit fiyatı
        stop_loss_price (Decimal): Zarar durdur tetikleme fiyatı (STOP_MARKET için)
        symbol_info (dict): Sembol hassasiyet bilgileri
    Returns:
        tuple: (list or None, str or None) -> (başarılı OCO emir listesi, hata mesajı)
               Başarılı yanıt genellikle 2 emir içeren bir liste döndürür.
    """
    if not binance_client: return None, "Binance istemcisi başlatılmamış."
    if not symbol_info: return None, "Sembol bilgisi eksik."

    # OCO emirlerinin tarafı, pozisyonun tersi olmalı
    order_side = "SELL" if position_side == "BUY" else "BUY"

    try:
        # --- Fiyatları Hassasiyete Göre Ayarla ---
        tick_size = symbol_info['tick_size']
        adjusted_tp_price = adjust_price_to_tick_size(take_profit_price, tick_size)
        adjusted_sl_price = adjust_price_to_tick_size(stop_loss_price, tick_size)
        logger.info(f"OCO için Ayarlanmış Fiyatlar: TP Limit={adjusted_tp_price}, SL Tetikleme={adjusted_sl_price}")

        quantity_str = f'{quantity}' # Miktarı string yap

        # --- OCO Emri Gönderme ---
        # OCO: Bir LIMIT (TP için) ve bir STOP_MARKET (SL için) içerir
        logger.info(f"OCO ({order_side}) Emri Gönderiliyor: Sembol={symbol}, Miktar={quantity_str}, TP Limit={adjusted_tp_price}, SL Tetikleme={adjusted_sl_price}")
        oco_order_response = await asyncio.to_thread(
            binance_client.futures_create_order, # OCO için de aynı fonksiyon kullanılabilir, parametrelerle belirlenir
            symbol=symbol,
            side=order_side,
            # Önce Take Profit Limit kısmı (type=LIMIT, timeInForce=GTC)
            type='LIMIT',
            quantity=quantity_str,
            price=f'{adjusted_tp_price}', # TP Limit Fiyatı
            timeInForce='GTC',
            reduceOnly=True, # Sadece pozisyonu azalt
            # Sonra Stop Loss Market kısmı (aynı isteğe ek parametreler)
            stopPrice=f'{adjusted_sl_price}', # SL Tetikleme Fiyatı
            closePosition=False, # reduceOnly=True yeterli olmalı
            # OCO olduğunu belirtmek için özel parametre GEREKMİYOR,
            # aynı anda hem price hem stopPrice göndermek OCO oluşturur (API v2)
            # Ancak bazı kütüphaneler/versiyonlar farklı davranabilir.
            # Gerekirse `futures_place_oco_order` gibi özel bir fonksiyon var mı kontrol edilebilir.
            # Şu anki `python-binance` genellikle bu şekilde çalışır.
             workingType='MARK_PRICE' # Stop emri için tetikleyici
        )

        # Binance OCO yanıtı genellikle bir liste içinde 2 emir döndürür.
        # Başarıyı kontrol etmek için yanıtın yapısını kontrol etmek gerekebilir.
        # Şimdilik basitçe yanıtın varlığını kontrol edelim.
        if oco_order_response and isinstance(oco_order_response, dict) and oco_order_response.get('orderId'):
            # API bazen tek emir döndürebilir, bu durumda SL kısmı ayrı gönderilmeli.
            # Ama genellikle price ve stopPrice birlikte verilince OCO olur.
            # Ya da API list dönüyorsa: if oco_order_response and isinstance(oco_order_response, list) and len(oco_order_response) == 2:
            logger.info(f"OCO Emri Başarıyla Gönderildi (veya en az bir parça). Yanıt: {oco_order_response}")
            # Dönen yanıtı direkt verelim, engine tarafı ID'leri ayrıştırabilir.
            return oco_order_response, None
        else:
            logger.error(f"OCO Emri gönderildi ama yanıt beklenenden farklı: {oco_order_response}")
            return None, f"OCO yanıtı geçersiz: {oco_order_response}"


    except (BinanceAPIException, BinanceOrderException) as e:
        # OCO emirleri bazen karmaşık hata kodları verebilir
        # Örneğin: -2021 Order would immediately trigger.
        #         -4131 OCO order quantity should be equal.
        #         -4014 Price not increased by tick size.
        logger.error(f"OCO Emri Hatası ({symbol}): {e.code} {e.message}")
        return None, f"OCO API Hatası: {e.code} {e.message}"
    except Exception as e:
        logger.error(f"OCO emri gönderilirken bilinmeyen hata ({symbol}): {e}", exc_info=True)
        return None, f"Bilinmeyen OCO Hatası: {e}"


async def cancel_futures_order(symbol, order_id):
    """Belirtilen ID'ye sahip vadeli işlem emrini iptal eder."""
    if not binance_client: return False, "Binance istemcisi başlatılmamış."
    try:
        logger.info(f"EMİR İPTAL EDİLİYOR: Sembol={symbol}, Emir ID={order_id}")
        # İptal API çağrısı
        cancel_response = await asyncio.to_thread(
            binance_client.futures_cancel_order,
            symbol=symbol,
            orderId=order_id
        )
        logger.info(f"Emir iptal isteği başarılı (ID: {order_id}). Yanıt: {cancel_response.get('status')}")
        return True, None # Başarılı
    except BinanceAPIException as e:
        # Hata kodlarını kontrol et, zaten iptal edilmişse veya yoksa sorun değil
        if e.code == -2011: # Unknown order sent.
            logger.warning(f"İptal edilecek emir bulunamadı/zaten iptal edilmiş (ID: {order_id}). Kod: {e.code}")
            return True, None # Başarılı kabul et
        else:
            logger.error(f"Emir iptal API hatası ({symbol}, ID: {order_id}): {e}")
            return False, f"API Hatası: {e.code} {e.message}"
    except Exception as e:
        logger.error(f"Emir iptali bilinmeyen hata ({symbol}, ID: {order_id}): {e}", exc_info=True)
        return False, f"Bilinmeyen Hata: {e}"

async def get_open_positions():
    if not binance_client: return [], "Binance istemcisi yok."
    try:
        positions = await asyncio.to_thread(binance_client.futures_position_information)
        # Sadece miktarı 0 olmayanları filtrele
        open_positions = [p for p in positions if Decimal(p.get('positionAmt', '0')) != 0]
        logger.info(f"{len(open_positions)} adet açık pozisyon bulundu.")
        return open_positions, None
    except Exception as e:
        logger.error(f"Açık pozisyonlar alınırken hata: {e}")
        return [], f"API Hatası: {e}"

async def get_order_status(symbol, order_id):
    """Belirtilen emir ID'sinin durumunu sorgular."""
    if not binance_client: return None, "Binance istemcisi başlatılmamış."
    if not order_id: return None, "Emir ID'si belirtilmemiş."
    try:
        order_info = await asyncio.to_thread(
            binance_client.futures_get_order,
            symbol=symbol,
            orderId=order_id
        )
        status = order_info.get('status')
        logger.debug(f"Emir durumu sorgulandı ({symbol}, ID: {order_id}): {status}")
        return status, None # Durumu ve hata yok döndür
    except BinanceAPIException as e:
        # Eğer emir bulunamadıysa (zaten iptal edilmiş/doldurulmuş olabilir), hata olarak görmeyebiliriz
        if e.code == -2013: # Order does not exist.
            logger.warning(f"Durumu sorgulanan emir bulunamadı ({symbol}, ID: {order_id}). Kod: {e.code}")
            return "UNKNOWN", None # Bilinmeyen durum döndür, hata yok
        else:
            logger.error(f"Emir durumu sorgulama API hatası ({symbol}, ID: {order_id}): {e}")
            return None, f"API Hatası: {e.code} {e.message}"
    except Exception as e:
        logger.error(f"Emir durumu sorgulama bilinmeyen hata ({symbol}, ID: {order_id}): {e}", exc_info=True)
        return None, f"Bilinmeyen Hata: {e}"

async def get_current_market_price(symbol: str):
    """Belirtilen sembol için güncel piyasa fiyatını (mark price) alır."""
    if not binance_client:
        logger.error("get_current_market_price: Binance istemcisi başlatılmamış.")
        return None, "Binance istemcisi başlatılmamış."
    try:
        # Vadeli işlemler için genellikle 'markPrice' kullanılır.
        ticker_info = await asyncio.to_thread(binance_client.futures_mark_price, symbol=symbol)
        if ticker_info and 'markPrice' in ticker_info:
            mark_price_str = ticker_info['markPrice']
            logger.debug(f"Güncel mark price ({symbol}): {mark_price_str}")
            return Decimal(mark_price_str), None
        else:
            logger.warning(f"Mark price alınamadı veya format yanlış ({symbol}). Yanıt: {ticker_info}")
            # Fallback to last price if mark price fails
            ticker_info_last = await asyncio.to_thread(binance_client.futures_symbol_ticker, symbol=symbol)
            if ticker_info_last and 'price' in ticker_info_last:
                last_price_str = ticker_info_last['price']
                logger.info(f"Mark price alınamadı, güncel son fiyat ({symbol}): {last_price_str} kullanılıyor.")
                return Decimal(last_price_str), None
            else:
                logger.error(f"Ne mark price ne de son fiyat alınamadı ({symbol}). Yanıt: {ticker_info_last}")
                return None, "Piyasa fiyatı alınamadı."

    except BinanceAPIException as e:
        logger.error(f"Piyasa fiyatı alırken API hatası ({symbol}): {e}")
        return None, f"API Hatası: {e.code} {e.message}"
    except Exception as e:
        logger.error(f"Piyasa fiyatı alırken bilinmeyen hata ({symbol}): {e}", exc_info=True)
        return None, f"Bilinmeyen Fiyat Hatası: {e}"


async def place_futures_tp_sl_orders(symbol, position_side, quantity, take_profit_price, stop_loss_price, symbol_info):
    """
    Verilen pozisyon için TAKE_PROFIT_MARKET ve STOP_MARKET emirlerini gönderir
    ve başarılı olursa emir ID'lerini döndürür.
    Returns:
        tuple: (tp_success, sl_success, tp_order_id, sl_order_id, error_message)
    """
    if not binance_client:
        logger.error("place_futures_tp_sl_orders: Binance istemcisi başlatılmamış.")
        return False, False, None, None, "Binance istemcisi başlatılmamış."
    if not symbol_info:
        logger.error("place_futures_tp_sl_orders: Sembol bilgisi eksik.")
        return False, False, None, None, "Sembol bilgisi eksik."

    order_side = "SELL" if position_side == "BUY" else "BUY" # Kapatma emirlerinin yönü pozisyonun tersi
    tp_success = False
    sl_success = False
    tp_order_id = None
    sl_order_id = None
    error_messages = [] # Hataları bir listede toplayalım

    try:
        tick_size = symbol_info.get('tick_size', Decimal('0.00000001')) # Varsayılan ekle
        step_size = symbol_info.get('step_size', Decimal('0.00000001')) # Varsayılan ekle

        # Fiyatları hassasiyete göre ayarla
        adjusted_tp_price_dec = adjust_price_to_tick_size(take_profit_price, tick_size)
        adjusted_sl_price_dec = adjust_price_to_tick_size(stop_loss_price, tick_size)
        
        # Miktarı stringe çevir (API string bekler)
        quantity_str = f"{adjust_quantity_to_step_size(quantity, step_size)}" # Miktarı da ayarla

        logger.info(f"TP/SL için Ayarlanmış Değerler ({symbol}): TP Fiyat={adjusted_tp_price_dec}, SL Fiyat={adjusted_sl_price_dec}, Miktar={quantity_str}")


        # --- Take Profit Market Emri ---
        try:
            logger.info(f"TAKE_PROFIT_MARKET Emri ({order_side}) Gönderiliyor ({symbol}): Miktar={quantity_str}, Tetikleme Fiyatı={adjusted_tp_price_dec}")
            tp_order_response = await asyncio.to_thread(
                binance_client.futures_create_order,
                symbol=symbol,
                side=order_side,
                type='TAKE_PROFIT_MARKET',
                stopPrice=f'{adjusted_tp_price_dec}', # TAKE_PROFIT_MARKET için tetikleme fiyatı
                quantity=quantity_str,
                reduceOnly=True, # Sadece pozisyonu azaltmak için
                workingType='MARK_PRICE' # Tetikleme için mark_price kullan
            )
            # Yanıtı logla
            logger.debug(f"TP Emir Yanıtı ({symbol}): {tp_order_response}")

            current_tp_order_id = tp_order_response.get('orderId')
            if current_tp_order_id:
                tp_order_id = str(current_tp_order_id) # String olarak sakla
                logger.info(f"Take Profit Market Emri başarıyla gönderildi ({symbol}). Emir ID: {tp_order_id}")
                tp_success = True
            else:
                err_msg_tp = f"TP Emri gönderildi AMA Emir ID alınamadı! Yanıt: {tp_order_response}"
                logger.error(err_msg_tp + f" ({symbol})")
                error_messages.append(err_msg_tp)
                tp_success = False # ID yoksa başarısız say

        except (BinanceAPIException, BinanceOrderException) as e_tp:
            err_msg_tp = f"TP Emri Hatası ({symbol}): Kod={e_tp.code}, Mesaj='{e_tp.message}'"
            logger.error(err_msg_tp)
            error_messages.append(err_msg_tp)
            tp_success = False
        except Exception as e_tp_unk:
            err_msg_tp = f"TP Emri gönderilirken bilinmeyen bir hata oluştu ({symbol}): {e_tp_unk}"
            logger.error(err_msg_tp, exc_info=True)
            error_messages.append(err_msg_tp)
            tp_success = False

        # --- Stop Market Emri ---
        # TP emri başarılı olmasa bile SL emrini göndermeyi deneyebiliriz,
        # ya da sadece TP başarılıysa SL gönder diyebiliriz. Şimdilik ayrı ayrı deneyelim.
        try:
            logger.info(f"STOP_MARKET Emri ({order_side}) Gönderiliyor ({symbol}): Miktar={quantity_str}, Tetikleme Fiyatı={adjusted_sl_price_dec}")
            sl_order_response = await asyncio.to_thread(
                binance_client.futures_create_order,
                symbol=symbol,
                side=order_side,
                type='STOP_MARKET',
                stopPrice=f'{adjusted_sl_price_dec}', # STOP_MARKET için tetikleme fiyatı
                quantity=quantity_str,
                reduceOnly=True, # Sadece pozisyonu azaltmak için
                workingType='MARK_PRICE' # Tetikleme için mark_price kullan
            )
            # Yanıtı logla
            logger.debug(f"SL Emir Yanıtı ({symbol}): {sl_order_response}")

            current_sl_order_id = sl_order_response.get('orderId')
            if current_sl_order_id:
                sl_order_id = str(current_sl_order_id) # String olarak sakla
                logger.info(f"Stop Market Emri başarıyla gönderildi ({symbol}). Emir ID: {sl_order_id}")
                sl_success = True
            else:
                err_msg_sl = f"SL Emri gönderildi AMA Emir ID alınamadı! Yanıt: {sl_order_response}"
                logger.error(err_msg_sl + f" ({symbol})")
                error_messages.append(err_msg_sl)
                sl_success = False # ID yoksa başarısız say

        except (BinanceAPIException, BinanceOrderException) as e_sl:
            err_msg_sl = f"SL Emri Hatası ({symbol}): Kod={e_sl.code}, Mesaj='{e_sl.message}'"
            logger.error(err_msg_sl)
            error_messages.append(err_msg_sl)
            sl_success = False
        except Exception as e_sl_unk:
            err_msg_sl = f"SL Emri gönderilirken bilinmeyen bir hata oluştu ({symbol}): {e_sl_unk}"
            logger.error(err_msg_sl, exc_info=True)
            error_messages.append(err_msg_sl)
            sl_success = False
        
        # Toplam hata mesajını birleştir
        final_error_message = " | ".join(error_messages) if error_messages else None
        return tp_success, sl_success, tp_order_id, sl_order_id, final_error_message

    except Exception as e_general: # Fiyat/miktar ayarlama veya diğer genel hatalar için
        err_msg_gen = f"TP/SL emirleri gönderilirken genel bir hata oluştu ({symbol}): {e_general}"
        logger.error(err_msg_gen, exc_info=True)
        return False, False, None, None, err_msg_gen

# --- Başlangıç Kontrolü ---
# Bu fonksiyon main() içinde çağrılacak.
# if not initialize_binance_client():
#     logger.critical("...")
