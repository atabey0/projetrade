# db_handler.py
import sqlite3
import logging
import os
from decimal import Decimal
import time

try:
    import config
except ImportError:
    print("HATA: config.py dosyası bulunamadı! Lütfen oluşturun.")
    exit()

logger = logging.getLogger(__name__)

DATABASE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), config.DATABASE_NAME) # os.path.abspath(__file__) eklendi

def get_db_connection():
    """Veritabanı bağlantısını oluşturur ve döner."""
    try:
        # Veritabanı dosyasının bulunduğu dizin yoksa oluştur
        db_dir = os.path.dirname(DATABASE_PATH)
        if not os.path.exists(db_dir):
            os.makedirs(db_dir)
            logger.info(f"Veritabanı dizini oluşturuldu: {db_dir}")

        conn = sqlite3.connect(DATABASE_PATH, timeout=10) # Timeout eklendi
        conn.row_factory = sqlite3.Row # Sütun adlarıyla erişim için
        conn.execute("PRAGMA journal_mode=WAL;")  # WAL modunu etkinleştir (performans ve eşzamanlılık için)
        return conn
    except sqlite3.Error as e:
        logger.error(f"Veritabanı bağlantısı alınırken HATA: {e}", exc_info=True)
        raise # Hatayı yukarıya fırlat ki bot durumu fark etsin

def setup_database():
    """
    Veritabanını ve gerekli tabloları (eğer yoksa) oluşturur.
    Bot her başladığında çağrılmalıdır.
    """
    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()

        # 1. pending_entries tablosu
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS pending_entries (
                order_id TEXT PRIMARY KEY,
                symbol TEXT NOT NULL,
                side TEXT NOT NULL,
                entry_price TEXT NOT NULL,
                tp_price TEXT NOT NULL,
                quantity TEXT NOT NULL,
                timestamp REAL NOT NULL
            )
        ''')

        # 2. active_trades tablosu
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS active_trades (
                trade_db_id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL,
                position_side TEXT NOT NULL,
                entry_price TEXT NOT NULL,
                quantity TEXT NOT NULL,
                entry_order_id TEXT UNIQUE,
                take_profit_order_id TEXT,
                stop_loss_order_id TEXT,
                status TEXT NOT NULL DEFAULT 'OPEN',
                opened_timestamp REAL NOT NULL,
                closed_timestamp REAL
            )
        ''')
        # entry_order_id için bir indeks oluşturmak performansı artırabilir (eğer sık sorgulanıyorsa)
        cursor.execute('''
            CREATE INDEX IF NOT EXISTS idx_active_trades_entry_order_id
            ON active_trades (entry_order_id)
        ''')
        cursor.execute('''
            CREATE INDEX IF NOT EXISTS idx_active_trades_status
            ON active_trades (status)
        ''')


        conn.commit()
        logger.info(f"Veritabanı '{DATABASE_PATH}' başarıyla kuruldu/kontrol edildi (pending_entries ve active_trades tabloları).")
        return True
    except sqlite3.Error as e:
        logger.error(f"Veritabanı kurulum hatası: {e}", exc_info=True)
        return False
    finally:
        if conn:
            conn.close()

def add_pending_entry(order_id: str, symbol: str, side: str, entry_price: Decimal, tp_price: Decimal, quantity: Decimal):
    """Yeni bir bekleyen giriş emrini veritabanına ekler."""
    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        current_timestamp = time.time()
        cursor.execute('''
            INSERT INTO pending_entries (order_id, symbol, side, entry_price, tp_price, quantity, timestamp)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        ''', (order_id, symbol, side, str(entry_price), str(tp_price), str(quantity), current_timestamp))
        conn.commit()
        logger.info(f"Bekleyen giriş emri {order_id} ({symbol}) veritabanına eklendi.")
        return True
    except sqlite3.IntegrityError:
        logger.warning(f"Bekleyen giriş emri {order_id} ({symbol}) zaten veritabanında mevcut. Eklenmedi.")
        return False
    except sqlite3.Error as e:
        logger.error(f"Bekleyen giriş emri ({order_id}) veritabanına eklenirken hata: {e}", exc_info=True)
        return False
    finally:
        if conn:
            conn.close()

def get_all_pending_entries():
    """Veritabanındaki tüm bekleyen giriş emirlerini bir sözlük listesi olarak döner."""
    pending_orders_list = []
    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT order_id, symbol, side, entry_price, tp_price, quantity, timestamp FROM pending_entries ORDER BY timestamp ASC")
        rows = cursor.fetchall()
        for row in rows:
            pending_orders_list.append({
                "order_id": row["order_id"],
                "symbol": row["symbol"],
                "side": row["side"],
                "entry_price": Decimal(row["entry_price"]),
                "tp_price": Decimal(row["tp_price"]),
                "quantity": Decimal(row["quantity"]),
                "timestamp": row["timestamp"]
            })
        logger.debug(f"{len(pending_orders_list)} adet bekleyen giriş emri veritabanından çekildi.")
    except sqlite3.Error as e:
        logger.error(f"Bekleyen giriş emirleri veritabanından çekilirken hata: {e}", exc_info=True)
    finally:
        if conn:
            conn.close()
    return pending_orders_list

def remove_pending_entry(order_id: str):
    """Belirtilen order_id'ye sahip bekleyen emri veritabanından siler."""
    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("DELETE FROM pending_entries WHERE order_id = ?", (order_id,))
        conn.commit()
        if cursor.rowcount > 0:
            logger.info(f"Bekleyen giriş emri {order_id} veritabanından silindi.")
            return True
        else:
            logger.warning(f"Silinecek bekleyen giriş emri {order_id} veritabanında bulunamadı.")
            return False
    except sqlite3.Error as e:
        logger.error(f"Bekleyen giriş emri ({order_id}) veritabanından silinirken hata: {e}", exc_info=True)
        return False
    finally:
        if conn:
            conn.close()

# === YENİ FONKSİYONLAR (active_trades tablosu için) ===

def add_active_trade(symbol: str, position_side: str, entry_price: Decimal, quantity: Decimal,
                     entry_order_id: str, take_profit_order_id: str = None, stop_loss_order_id: str = None):
    """Giriş emri dolduktan sonra oluşan yeni aktif işlemi veritabanına ekler."""
    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        current_timestamp = time.time()
        cursor.execute('''
            INSERT INTO active_trades (symbol, position_side, entry_price, quantity, entry_order_id,
                                     take_profit_order_id, stop_loss_order_id, status, opened_timestamp)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (symbol, position_side, str(entry_price), str(quantity), entry_order_id,
              take_profit_order_id, stop_loss_order_id, 'OPEN', current_timestamp))
        conn.commit()
        trade_db_id = cursor.lastrowid
        logger.info(f"Aktif işlem (DB ID: {trade_db_id}, Entry Order ID: {entry_order_id}) {symbol} için veritabanına 'OPEN' olarak eklendi.")
        return trade_db_id
    except sqlite3.IntegrityError as ie:
        logger.warning(f"Aktif işlem (Entry Order ID: {entry_order_id}) {symbol} için veritabanına eklenemedi (muhtemelen zaten var): {ie}")
        # Bu durumda mevcut trade'in ID'sini bulup döndürmek veya None dönmek engine tarafında ele alınmalı
        existing_trade = get_trade_by_entry_order_id(entry_order_id)
        return existing_trade['trade_db_id'] if existing_trade else None
    except sqlite3.Error as e:
        logger.error(f"Aktif işlem (Entry Order ID: {entry_order_id}) {symbol} için veritabanına eklenirken hata: {e}", exc_info=True)
        return None
    finally:
        if conn:
            conn.close()

def get_open_trades():
    """Durumu 'OPEN' olan tüm aktif işlemleri veritabanından çeker."""
    open_trades_list = []
    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("""
            SELECT trade_db_id, symbol, position_side, entry_price, quantity, entry_order_id,
                   take_profit_order_id, stop_loss_order_id, status, opened_timestamp
            FROM active_trades
            WHERE status = 'OPEN'
            ORDER BY opened_timestamp ASC
        """)
        rows = cursor.fetchall()
        for row in rows:
            open_trades_list.append({
                "trade_db_id": row["trade_db_id"],
                "symbol": row["symbol"],
                "position_side": row["position_side"],
                "entry_price": Decimal(row["entry_price"]),
                "quantity": Decimal(row["quantity"]),
                "entry_order_id": row["entry_order_id"],
                "take_profit_order_id": row["take_profit_order_id"],
                "stop_loss_order_id": row["stop_loss_order_id"],
                "status": row["status"],
                "opened_timestamp": row["opened_timestamp"]
            })
        logger.debug(f"{len(open_trades_list)} adet açık ('OPEN') işlem veritabanından çekildi.")
    except sqlite3.Error as e:
        logger.error(f"Açık işlemler veritabanından çekilirken hata: {e}", exc_info=True)
    finally:
        if conn:
            conn.close()
    return open_trades_list

def update_trade_status(trade_db_id: int, new_status: str):
    """Belirtilen trade_db_id'ye sahip işlemin durumunu ve kapanış zamanını günceller."""
    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        current_timestamp = time.time()
        cursor.execute('''
            UPDATE active_trades
            SET status = ?, closed_timestamp = ?
            WHERE trade_db_id = ? AND status = 'OPEN'
        ''', (new_status, current_timestamp, trade_db_id))
        conn.commit()
        if cursor.rowcount > 0:
            logger.info(f"İşlem (DB ID: {trade_db_id}) durumu '{new_status}' olarak güncellendi.")
            return True
        else:
            # Belki zaten güncellenmiş veya ID yanlış
            logger.warning(f"Durumu güncellenecek açık işlem (DB ID: {trade_db_id}, Yeni Durum: {new_status}) bulunamadı veya zaten kapatılmış.")
            return False
    except sqlite3.Error as e:
        logger.error(f"İşlem (DB ID: {trade_db_id}) durumu güncellenirken hata: {e}", exc_info=True)
        return False
    finally:
        if conn:
            conn.close()

def update_trade_tp_sl_ids(trade_db_id: int, tp_order_id: str = None, sl_order_id: str = None):
    """Bir aktif işlemin TP ve/veya SL emir ID'lerini günceller. Sadece status='OPEN' ise yapar."""
    if not tp_order_id and not sl_order_id:
        logger.warning(f"update_trade_tp_sl_ids çağrıldı ama güncellenecek TP/SL ID'si yok (trade_db_id: {trade_db_id}).")
        return False
    
    conn = None
    fields_to_update = []
    params = []

    if tp_order_id is not None: # None değilse güncellemeye çalış (boş string de olabilir)
        fields_to_update.append("take_profit_order_id = ?")
        params.append(tp_order_id)
    if sl_order_id is not None:
        fields_to_update.append("stop_loss_order_id = ?")
        params.append(sl_order_id)
    
    if not fields_to_update: # Eğer her ikisi de None ise, bir şey yapma
        logger.debug(f"update_trade_tp_sl_ids için güncellenecek alan yok (trade_db_id: {trade_db_id}).")
        return True # Başarılı kabul edilebilir

    params.append(trade_db_id)

    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        # Sadece status='OPEN' olanları güncelle
        query = f"UPDATE active_trades SET {', '.join(fields_to_update)} WHERE trade_db_id = ? AND status = 'OPEN'"
        
        cursor.execute(query, tuple(params))
        conn.commit()

        if cursor.rowcount > 0:
            updated_fields_log = []
            if tp_order_id is not None: updated_fields_log.append(f"TP ID: '{tp_order_id}'")
            if sl_order_id is not None: updated_fields_log.append(f"SL ID: '{sl_order_id}'")
            logger.info(f"İşlem (DB ID: {trade_db_id}) için {', '.join(updated_fields_log)} güncellendi.")
            return True
        else:
            logger.warning(f"TP/SL ID'leri güncellenecek açık işlem (DB ID: {trade_db_id}) bulunamadı veya status 'OPEN' değil.")
            return False
    except sqlite3.Error as e:
        logger.error(f"İşlem (DB ID: {trade_db_id}) TP/SL ID'leri güncellenirken hata: {e}", exc_info=True)
        return False
    finally:
        if conn:
            conn.close()

def get_trade_by_entry_order_id(entry_order_id: str):
    """Verilen giriş emri ID'sine sahip işlemi (durumu ne olursa olsun) veritabanından çeker."""
    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("""
            SELECT trade_db_id, symbol, position_side, entry_price, quantity, entry_order_id,
                   take_profit_order_id, stop_loss_order_id, status, opened_timestamp, closed_timestamp
            FROM active_trades
            WHERE entry_order_id = ?
        """, (entry_order_id,))
        row = cursor.fetchone()
        if row:
            return {
                "trade_db_id": row["trade_db_id"],
                "symbol": row["symbol"],
                "position_side": row["position_side"],
                "entry_price": Decimal(row["entry_price"]),
                "quantity": Decimal(row["quantity"]),
                "entry_order_id": row["entry_order_id"],
                "take_profit_order_id": row["take_profit_order_id"],
                "stop_loss_order_id": row["stop_loss_order_id"],
                "status": row["status"],
                "opened_timestamp": row["opened_timestamp"],
                "closed_timestamp": row["closed_timestamp"]
            }
    except sqlite3.Error as e:
        logger.error(f"Giriş emri ID'si ({entry_order_id}) ile işlem çekilirken hata: {e}", exc_info=True)
    finally:
        if conn:
            conn.close()
    return None

# === YENİ FONKSİYONLAR SONU ===


if __name__ == '__main__':
    print("db_handler.py test modunda çalıştırılıyor...")
    if setup_database():
        print("Veritabanı kurulumu başarılı.")

        print("\n--- pending_entries Testleri ---")
        add_pending_entry("PENDING_1", "BTCUSDT", "BUY", Decimal("60000"), Decimal("65000"), Decimal("0.001"))
        add_pending_entry("PENDING_2", "ETHUSDT", "SELL", Decimal("3000"), Decimal("2800"), Decimal("0.01"))
        pending = get_all_pending_entries()
        print(f"Bekleyen girişler: {len(pending)}")
        if pending: print(f"  İlk bekleyen: {pending[0]['symbol']}")
        remove_pending_entry("PENDING_1")
        pending_after = get_all_pending_entries()
        print(f"Silme sonrası bekleyen girişler: {len(pending_after)}")

        print("\n--- active_trades Testleri ---")
        trade1_id = add_active_trade("BTCUSDT", "LONG", Decimal("61000"), Decimal("0.01"), "ENTRY_BTC_REAL_1", "TP_ID_BTC_1", "SL_ID_BTC_1")
        trade2_id = add_active_trade("ETHUSDT", "SHORT", Decimal("2900"), Decimal("0.1"), "ENTRY_ETH_REAL_1") # TP/SL ID'leri olmadan
        
        if trade2_id:
             update_trade_tp_sl_ids(trade2_id, tp_order_id="TP_ID_ETH_NEW", sl_order_id="SL_ID_ETH_NEW")

        open_trades = get_open_trades()
        print(f"Açık işlemler: {len(open_trades)}")
        for trade in open_trades:
            print(f"  Trade DB ID: {trade['trade_db_id']}, Symbol: {trade['symbol']}, TP ID: {trade['take_profit_order_id']}, SL ID: {trade['stop_loss_order_id']}")

        if trade1_id:
            update_trade_status(trade1_id, "CLOSED_BY_TP")
        
        trade_by_entry = get_trade_by_entry_order_id("ENTRY_ETH_REAL_1")
        if trade_by_entry:
            print(f"\nENTRY_ETH_REAL_1 ile bulunan işlem: {trade_by_entry['symbol']}, Durum: {trade_by_entry['status']}")

        open_trades_after_close = get_open_trades()
        print(f"Kapatma sonrası açık işlemler: {len(open_trades_after_close)}")
    else:
        print("Veritabanı kurulumu BAŞARISIZ.")
