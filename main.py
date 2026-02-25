# main.py - VERSION 64 (FIX: TARGETED PHOTO EXTRACTION FOR DER-COM)
# -*- coding: utf-8 -*-

import base64, os, re, hashlib, requests
from typing import Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse
from bs4 import BeautifulSoup
from dotenv import load_dotenv

def log(msg: str) -> None: print(msg, flush=True)

# --- УВЕДОМЛЕНИЯ ---
def send_telegram_msg(text: str) -> None:
    token, chat_id = os.getenv("TELEGRAM_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat_id: return
    try:
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        clean_text = text.replace("[B]", "<b>").replace("[/B]", "</b>")
        clean_text = re.sub(r"\[URL=(.*?)\](.*?)\[/URL\]", r'<a href="\1">\2</a>', clean_text)
        requests.post(url, data={"chat_id": chat_id, "text": clean_text, "parse_mode": "HTML"}, timeout=10)
    except Exception as e: log(f"Telegram Error: {e}")

# --- ПАРСИНГ ТЕКСТА (v63 STABLE) ---
def _is_bad(k: str, v: str) -> bool:
    bad_phrases = ["наличие", "заказ", "вакансии", "новости", "каталог", "запчасти", "руб/кВт", "лизинг", "оплаты", "поставка", "отгрузка", "оформить", "график", "магазин", "свернуть", "подбор", "в корзину", "крематорий", "телеком"]
    c = (k + v).lower()
    if any(x in c for x in ["руб", "нагрузка", "ресурс двигателя"]): return True
    return len(v) > 400 or any(w in c for w in bad_phrases)

def _universal_parse(soup: BeautifulSoup) -> Tuple[str, str, int]:
    h1 = soup.find("h1")
    title = re.sub(r"\s+", " ", (h1.get_text() if h1 else "Товар")).strip()
    title = re.sub(r"\s+в\s+[А-Я][а-я]+.*", "", title) 
    groups: Dict[str, List[str]] = {}
    elems = soup.find_all(["div", "tr", "li", "dt", "p"], class_=re.compile(r"prop|char|attr|item|detail|spec", re.I)) + soup.find_all(["tr", "dt"])
    for item in elems:
        if item.find("table") and len(item.find_all("tr")) > 1: continue 
        parts = item.find_all(recursive=False)
        if len(parts) >= 2:
            k, v = parts[0].get_text(strip=True).strip(" :"), parts[1].get_text(strip=True)
            if k and v and 2 < len(k) < 80 and not _is_bad(k, v):
                kl = k.lower()
                sec = "Общие данные"
                if any(x in kl for x in ["двигател", "цилиндр"]): sec = "Двигатель"
                elif any(x in kl for x in ["генератор", "альтернатор"]): sec = "Альтернатор"
                elif any(x in kl for x in ["длина", "ширина", "высота", "вес"]): sec = "Габариты и вес"
                kv_line = f"{k}: {v}"
                groups.setdefault(sec, [])
                if not any(kv_line[:15].lower() in ex.lower() for ex in groups[sec]): groups[sec].append(kv_line)
    res_h, ic = [], 0
    for s in ["Общие данные", "Двигатель", "Альтернатор", "Габариты и вес"]:
        if items := groups.get(s):
            res_h.append(f"<b>{s}</b><br>")
            for i in items: ic += 1; res_h.append(f"&bull; {i}<br>")
            res_h.append("<br>")
    return "\n".join(res_h), title, ic

# --- ФОТО (УЛУЧШЕННЫЙ ПОИСК v64) ---
def extract_img(soup: BeautifulSoup, base_url: str) -> str:
    # 1. Специфический поиск для der-com.ru (блок основной картинки)
    main_img_container = soup.select_one('.catalog-element-main-image')
    if main_img_container:
        img_tag = main_img_container.find('img')
        if img_tag:
            # Проверяем data-src (для lazy load) или src
            src = img_tag.get('data-src') or img_tag.get('src')
            if src and 'logo' not in src.lower():
                return urljoin(base_url, src)
        # Если в img не нашли, смотрим ссылку вокруг (часто ведет на оригинал)
        link_tag = main_img_container.find('a', href=True)
        if link_tag and any(ext in link_tag['href'].lower() for ext in ['.jpg', '.jpeg', '.png', '.webp']):
            return urljoin(base_url, link_tag['href'])

    # 2. Общий поиск по классам товара
    img = soup.select_one('.detail_picture img, .product-main-image img, .js-product-img')
    if img:
        src = img.get('data-src') or img.get('src')
        if src and 'logo' not in src.lower():
            return urljoin(base_url, src)
            
    # 3. Крайний случай - OpenGraph
    og = soup.find("meta", property="og:image")
    if og and 'logo' not in og.get("content", "").lower():
        return urljoin(base_url, og.get("content", ""))
        
    return ""

def download_image_as_b24_file(url: str) -> Optional[list]:
    if not url: return None
    try:
        r = requests.get(url, timeout=20, headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        # Для Битрикса принудительно делаем jpg, чтобы избежать проблем с форматами
        return ["product.jpg", base64.b64encode(r.content).decode("utf-8")]
    except: return None

# --- BITRIX WORKFLOW (v63 STABLE) ---
def call_b24(method: str, params: dict) -> dict:
    webhook = os.getenv("B24_WEBHOOK_URL")
    return requests.post(f"{webhook.rstrip('/')}/{method}.json", json=params, timeout=60).json()

def add_to_deal_smart(deal_id: int, product_id: int) -> str:
    cur = call_b24("crm.deal.productrows.get", {"id": deal_id}).get("result") or []
    if not any(int(r.get("PRODUCT_ID", 0)) == product_id for r in cur):
        rows = [{"PRODUCT_ID": int(r["PRODUCT_ID"]), "PRICE": r["PRICE"], "QUANTITY": r["QUANTITY"]} for r in cur]
        rows.append({"PRODUCT_ID": product_id, "PRICE": 0, "QUANTITY": 1})
        call_b24("crm.deal.productrows.set", {"id": deal_id, "rows": rows})
        return "✅ Добавлен в сделку"
    return "ℹ️ Обновлен"

def run_parser_workflow(deal_id: int) -> None:
    try:
        load_dotenv()
        webhook, uf_url, uf_res = os.getenv("B24_WEBHOOK_URL"), os.getenv("UF_URL"), os.getenv("UF_RESULT")
        uf_photo = "UF_CRM_1771756215" 
        deal = call_b24("crm.deal.get", {"id": deal_id}).get("result") or {}
        url = (deal.get(uf_url) or "").strip()
        if not url: return

        log(f"--- D_{deal_id} Processing v64 ---")
        src = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=30).text
        soup = BeautifulSoup(src, "html.parser")
        desc_h, title, ic = _universal_parse(soup)
        
        # Получаем картинку с улучшенным поиском
        img_url = extract_img(soup, url)
        log(f"Detected image URL: {img_url}")
        b24_file = download_image_as_b24_file(img_url)

        xml_id = hashlib.md5(url.encode()).hexdigest()
        exist = call_b24("crm.product.list", {"filter": {"XML_ID": xml_id}, "select": ["ID"]}).get("result")
        
        fields = {"name": title, "detailText": desc_h, "detailTextType": "html", "iblockSectionId": 348}
        if b24_file: fields["detailPicture"] = b24_file

        pid = None
        if exist:
            pid = int(exist[0]["ID"])
            res = call_b24("catalog.product.update", {"id": pid, "fields": fields})
            if res.get("error") and "detailPicture" in fields:
                del fields["detailPicture"]
                call_b24("catalog.product.update", {"id": pid, "fields": fields})
            p_status = "Карточка обновлена"
        else:
            fields.update({"iblockId": os.getenv("B24_IBLOCK_ID"), "xmlId": xml_id})
            res_obj = call_b24("catalog.product.add", {"fields": fields})
            if res_obj.get("error") and "detailPicture" in fields:
                del fields["detailPicture"]
                res_obj = call_b24("catalog.product.add", {"fields": fields})
            
            res_data = res_obj.get("result")
            pid = (res_data.get("id") or res_data.get("element", {}).get("id")) if isinstance(res_data, dict) else res_data
            if not pid: raise RuntimeError(f"Failed Product ID: {res_obj}")
            pid = int(pid)
            p_status = "Карточка создана"

        d_status = add_to_deal_smart(deal_id, pid)
        upd_fields = {uf_res: desc_h}
        if b24_file: upd_fields[uf_photo] = {"fileData": b24_file}
        call_b24("crm.deal.update", {"id": deal_id, "fields": upd_fields})

        p_url = urlparse(webhook)
        domain = f"{p_url.scheme}://{p_url.netloc}"
        report = (f"🤖 [B]Парсер v64[/B]\n🤝 [URL={domain}/crm/deal/details/{deal_id}/]Сделка D_{deal_id}[/URL]: {d_status}\n"
                  f"📦 {p_status}: {title}\n📝 Характеристик: {ic}\n🌐 [URL={url}]Источник[/URL]")
        call_b24("crm.timeline.comment.add", {"fields": {"ENTITY_ID": deal_id, "ENTITY_TYPE": "deal", "COMMENT": report}})
        send_telegram_msg(report)
        log(f"D_{deal_id} Success")
    except Exception as e:
        log(f"Error D_{deal_id}: {str(e)}"); send_telegram_msg(f"❌ Ошибка D_{deal_id}: {str(e)}")

if __name__ == "__main__":
    load_dotenv(); run_parser_workflow(int(os.getenv("DEAL_ID") or 0))