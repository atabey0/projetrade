# telegram_notifier.py
import requests
import config # config.py dosyasını import ediyoruz

def send_notification(message_text):
    """Belirtilen mesajı admin kullanıcıya gönderir."""
    bot_token = config.USER_BOT_TOKEN
    chat_id = config.ADMIN_USER_ID

    if not bot_token or bot_token == 'YOUR_BOTFATHER_BOT_TOKEN':
        print("UYARI: Kullanıcı Bot Token ayarlanmamış, bildirim gönderilemiyor.")
        return False
    if not chat_id or chat_id == 123456789:
        print("UYARI: Admin Kullanıcı ID ayarlanmamış, bildirim gönderilemiyor.")
        return False

    # Basit Telegram Bot API gönderme URL'si
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = {
        'chat_id': chat_id,
        'text': message_text,
        'parse_mode': 'Markdown' # Hata mesajlarında formatlama için
    }
    try:
        response = requests.post(url, data=payload, timeout=10) # 10 saniye timeout
        response.raise_for_status() # HTTP hatalarını kontrol et (4xx, 5xx)
        print(f"Bildirim gönderildi: {message_text[:50]}...")
        return True
    except requests.exceptions.RequestException as e:
        print(f"HATA: Bildirim gönderilemedi! URL: {url}, Hata: {e}")
        return False
    except Exception as e:
        print(f"HATA: Bildirim gönderilirken beklenmedik hata: {e}")
        return False

# Test için:
# if __name__ == '__main__':
#     send_notification("Bu bir test bildirimidir.\n*Kalın* ve _italik_.")