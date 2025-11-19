# gemini_processor.py içinde (diğer importlar ve setup_gemini aynı kalır)

import json # json importunu eklemeyi unutmayın
import logging
import asyncio
import google.generativeai as genai
import config # config importu

logger = logging.getLogger(__name__)
gemini_model = None # Bu setup_gemini ile doldurulacak

# Google API Hataları (Opsiyonel)
try:
    from google.api_core import exceptions as google_exceptions
except ImportError:
    google_exceptions = None

# Basit çeviri fonksiyonu (check_for_cancellation tarafından kullanılabilir)
async def translate_text_with_gemini(text_to_translate, target_language="tr"):
    if not gemini_model or not text_to_translate: return None
    prompt = f"Translate the following English text to {target_language}. Respond only with the translation, no extra text:\n\n{text_to_translate}"
    try:
        response = await asyncio.to_thread(gemini_model.generate_content, prompt, safety_settings={'HARASSMENT':'block_none', 'HATE_SPEECH':'block_none', 'SEXUAL':'block_none', 'DANGEROUS':'block_none'})
        if response and response.text:
            return response.text.strip()
        else: logger.warning(f"Gemini çeviri (basit) için boş yanıt: {response}"); return None
    except Exception as e: logger.error(f"Gemini basit çeviri hatası: {e}"); return None

# İptal kontrol fonksiyonu (Güncellenmiş Prompt ile)
async def check_for_cancellation(signal_text):
    if not gemini_model: return False, None, None, None, "Gemini modeli yüklenemedi."
    if not signal_text or len(signal_text) < 10: return False, None, None, None, None
    cancel_keywords = ['cancel', 'iptal', 'closed', 'kapatıldı', 'stoplandı', 'invalidated', 'exit', 'çıktık', 'kapandı', 'achieved']
    if not any(keyword in signal_text.lower() for keyword in cancel_keywords): return False, None, None, None, None
    logger.info("Potensiyel iptal/kapatma mesajı Gemini'ye soruluyor...")
    prompt = f"""
    Aşağıdaki metni analiz et. Bu metin bir kripto para işlem sinyalinin İPTAL edildiğini veya HEDEFE ULAŞTIĞINI/KAPATILDIĞINI mı belirtiyor?

    Eğer İPTAL veya KAPATMA belirtiyorsa:
    1. İlgili işlem çiftinin sembolünü (örn: "BTC/USDT", "#ETH") çıkar. Temizle (Hashtag kaldır, varsa /USDT ekle).
    2. İptal veya kapatma nedenini belirten İngilizce cümleyi (varsa) çıkar. Neden yoksa null döndür.
    3. JSON formatında {{"is_cancel": true, "symbol": "ÇIKARILAN_SEMBOL", "reason_en": "ÇIKARILAN_NEDEN_EN"}} şeklinde yanıt ver.

    Eğer bir İPTAL/KAPATMA belirtmiyorsa:
    1. JSON formatında {{"is_cancel": false, "symbol": null, "reason_en": null}} şeklinde yanıt ver.

    SADECE JSON döndür.

    Metin:
    ---
    {signal_text}
    ---

    JSON Çıktısı:
    """
    try:
        response = await asyncio.to_thread(gemini_model.generate_content, prompt, safety_settings={'HARASSMENT':'block_none', 'HATE_SPEECH':'block_none', 'SEXUAL':'block_none', 'DANGEROUS':'block_none'})
        if response and response.text:
            raw_json_text = response.text.strip()
            if raw_json_text.startswith("```json"): raw_json_text = raw_json_text[7:].strip()
            if raw_json_text.endswith("```"): raw_json_text = raw_json_text[:-3].strip()
            logger.debug(f"Gemini İptal Yanıtı: {raw_json_text}")
            try:
                cancel_data = json.loads(raw_json_text)
                is_cancel = cancel_data.get("is_cancel", False)
                symbol_extracted = cancel_data.get("symbol")
                reason_en = cancel_data.get("reason_en")
                if is_cancel and symbol_extracted:
                    symbol_temp = str(symbol_extracted).strip().lstrip('#')
                    if '/' not in symbol_temp and not symbol_temp.endswith('USDT'): symbol_temp += 'USDT'
                    cleaned_symbol = symbol_temp.upper()
                    reason_tr = None
                    if reason_en and isinstance(reason_en, str) and reason_en.strip():
                         logger.info(f"İptal nedeni çevriliyor: '{reason_en}'")
                         reason_tr = await translate_text_with_gemini(reason_en)
                    logger.info(f"Gemini iptal/kapatma mesajı tespit etti: Sembol={cleaned_symbol}, Neden={reason_en}, Çeviri={reason_tr}")
                    return True, cleaned_symbol, reason_en, reason_tr, None
                else: logger.debug("Gemini iptal mesajı tespit etmedi."); return False, None, None, None, None
            except Exception as e: logger.error(f"Gemini iptal yanıtı işlenemedi: {e}. Yanıt: {raw_json_text}"); return False, None, None, None, f"Yanıt işleme hatası: {e}"
        else: logger.warning("Gemini iptal kontrolünden boş yanıt."); return False, None, None, None, "Gemini'den boş yanıt."
    except Exception as e: logger.error(f"Gemini iptal kontrolü API hatası: {e}"); return False, None, None, None, f"Gemini API hatası: {e}"


# <<< ANA VERİ ÇIKARMA FONKSİYONU (Piyasa Türü ile Güncellenmiş Prompt) >>>
async def extract_signal_data_with_gemini(signal_text):
    """
    Verilen sinyal metninden işlem bilgilerini çıkarır, piyasa türünü belirler ve JSON döndürür.
    """
    if not gemini_model: return None, "Gemini modeli yüklenemedi.", False
    if not signal_text: return None, "Boş sinyal metni alındı.", False

    prompt = f"""
    Aşağıdaki kripto para işlem sinyali metnini analiz et ve bilgileri JSON formatında çıkar.

    JSON Anahtarları ve Açıklamaları:
    - "sembol": İşlem çifti (örn: "BTC/USDT", "#BTC"). Temizle (Hashtag kaldır, varsa /USDT ekle).#COİNİSMİ Buy veya Short şeklinde ise #Coinİsmi/Usdt ekle. Zorunlu.
    - "piyasa_turu": Metinde "Spot" kelimesi geçiyorsa "SPOT" yaz. "Futures" veya kaldıraç (örn: 5X, 10X) geçiyorsa "FUTURES" yaz. İkisi de yoksa "FUTURES" varsay. Zorunlu.
    - "yon": İşlem yönü ("LONG" veya "SHORT"). Metinden çıkar ("BUY"->LONG, "SELL"->SHORT). Spot için null olabilir. Çıkarılamıyorsa null döndür.
    - "giris": Giriş fiyatı/aralığı (örn: "93500-94500", "2.50", "0.1458 _ 0.1442"). String olarak al. Zorunlu.
    - "hedefler": Hedef fiyatların listesi (örn: [91000, 89000]). Sayı listesi. Zorunlu (boş olabilir).
    - "stop_loss": Zarar durdurma fiyatı. Sayı olarak al. Zorunlu.
    - "kaldirac": Önerilen kaldıraç (örn: 5). Sayı veya null.

    KURALLAR:
    1. Sembolleri ve fiyatları metindeki gibi DEĞİŞTİRMEDEN al (sembol temizleme hariç).
    2. Bilgi yoksa null veya boş liste ([]) döndür (Zorunlu alanlar hariç).
    3. SADECE JSON döndür.

    Analiz Edilecek Metin:
    ---
    {signal_text}
    ---

    JSON Çıktısı:
    """
    try:
        logger.info("Gemini'ye sinyal verisi çıkarma isteği gönderiliyor (Piyasa Türü ile)...")
        response = await asyncio.to_thread(gemini_model.generate_content, prompt, safety_settings={'HARASSMENT':'block_none', 'HATE_SPEECH':'block_none', 'SEXUAL':'block_none', 'DANGEROUS':'block_none'})

        if response and response.text:
            raw_json_text = response.text.strip()
            if raw_json_text.startswith("```json"): raw_json_text = raw_json_text[7:].strip()
            if raw_json_text.endswith("```"): raw_json_text = raw_json_text[:-3].strip()
            logger.debug(f"Gemini Ham Yanıtı: {raw_json_text}")
            try:
                extracted_data = json.loads(raw_json_text)
                # Ekstra İşleme ve Düzeltmeler
                if 'sembol' in extracted_data and isinstance(extracted_data['sembol'], str):
                    symbol_temp = extracted_data['sembol'].strip().lstrip('#')
                    if '/' not in symbol_temp and not symbol_temp.endswith('USDT'): symbol_temp += 'USDT'
                    extracted_data['sembol'] = symbol_temp.upper()
                if 'piyasa_turu' not in extracted_data or extracted_data.get('piyasa_turu') not in ['SPOT', 'FUTURES']: extracted_data['piyasa_turu'] = 'FUTURES'
                else: extracted_data['piyasa_turu'] = extracted_data['piyasa_turu'].upper()
                if 'yon' in extracted_data and isinstance(extracted_data['yon'], str):
                    direction_temp = extracted_data['yon'].upper()
                    if direction_temp == 'BUY': extracted_data['yon'] = 'LONG'
                    elif direction_temp == 'SELL': extracted_data['yon'] = 'SHORT'
                    elif direction_temp in ['LONG', 'SHORT']: extracted_data['yon'] = direction_temp
                    else: extracted_data['yon'] = None
                elif 'yon' not in extracted_data: extracted_data['yon'] = None
                logger.info(f"Gemini verisi çıkarıldı/işlendi: {extracted_data}")
                return extracted_data, None, False # Başarılı
            except Exception as e: logger.error(f"JSON işlenemedi: {e}. Yanıt: {raw_json_text}"); return None, f"Yanıt işleme hatası: {e}", False
        else: logger.warning("Gemini'den boş/geçersiz yanıt."); return None, "Gemini'den boş yanıt.", False
    except google_exceptions.ResourceExhausted as e: error_message = "API Kotası Aşıldı!"; logger.error(f"Gemini Hatası: {e}"); return None, error_message, True
    except google_exceptions.PermissionDenied as e: error_message = "API İzin Hatası!"; logger.error(f"Gemini Hatası: {e}"); return None, error_message, True
    except google_exceptions.Unauthenticated as e: error_message = "API Kimlik Hatası!"; logger.error(f"Gemini Hatası: {e}"); return None, error_message, True
    except Exception as e: error_message = f"Bilinmeyen Gemini API Hatası: {type(e).__name__}"; logger.error(f"Gemini Hatası: {e}"); return None, error_message, False

# setup_gemini fonksiyonu aynı kalır
def setup_gemini():
    global gemini_model
    if not config.GEMINI_API_KEY or config.GEMINI_API_KEY == 'YOUR_GEMINI_API_KEY': logger.error("Gemini API Anahtarı ayarlanmamış!"); return False
    try:
        genai.configure(api_key=config.GEMINI_API_KEY)
        gemini_model = genai.GenerativeModel(config.GEMINI_MODEL_NAME)
        logger.info(f"Gemini modeli '{config.GEMINI_MODEL_NAME}' yüklendi."); return True
    except Exception as e: logger.error(f"Gemini API kurulum hatası: {e}"); return False
