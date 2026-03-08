# main.py - VERSION 69 (AI optional via server2; product gets original image, deal gets AI image if enabled)
# -*- coding: utf-8 -*-

import base64
import os
import re
import hashlib
import requests
from typing import Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
from dotenv import load_dotenv

from ai_processor import call_ai_server


def log(msg: str) -> None:
    print(msg, flush=True)


# --- УВЕДОМЛЕНИЯ ---
def send_telegram_msg(text: str) -> None:
    token, chat_id = os.getenv("TELEGRAM_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        return
    try:
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        clean_text = text.replace("[B]", "<b>").replace("[/B]", "</b>")
        clean_text = re.sub(r"\[URL=(.*?)\](.*?)\[/URL\]", r'<a href="\1">\2</a>', clean_text)
        requests.post(
            url,
            data={"chat_id": chat_id, "text": clean_text, "parse_mode": "HTML"},
            timeout=10,
        )
    except Exception as e:
        log(f"Telegram Error: {e}")


# --- ПАРСИНГ ТЕКСТА (v63 STABLE) ---
def _is_bad(k: str, v: str) -> bool:
    bad_phrases = [
        "наличие", "заказ", "вакансии", "новости", "каталог", "запчасти",
        "руб/кВт", "лизинг", "оплаты", "поставка", "отгрузка", "оформить",
        "график", "магазин", "свернуть", "подбор", "в корзину",
        "крематорий", "телеком",
    ]
    c = (k + v).lower()
    if any(x in c for x in ["руб", "нагрузка", "ресурс двигателя"]):
        return True
    return len(v) > 400 or any(w in c for w in bad_phrases)


def _universal_parse(soup: BeautifulSoup) -> Tuple[str, str, int]:
    h1 = soup.find("h1")
    title = re.sub(r"\s+", " ", (h1.get_text() if h1 else "Товар")).strip()
    title = re.sub(r"\s+в\s+[А-Я][а-я]+.*", "", title)

    groups: Dict[str, List[str]] = {}
    elems = (
        soup.find_all(["div", "tr", "li", "dt", "p"], class_=re.compile(r"prop|char|attr|item|detail|spec", re.I))
        + soup.find_all(["tr", "dt"])
    )

    for item in elems:
        if item.find("table") and len(item.find_all("tr")) > 1:
            continue
        parts = item.find_all(recursive=False)
        if len(parts) >= 2:
            k = parts[0].get_text(strip=True).strip(" :")
            v = parts[1].get_text(strip=True)
            if k and v and 2 < len(k) < 80 and not _is_bad(k, v):
                kl = k.lower()
                sec = "Общие данные"
                if any(x in kl for x in ["двигател", "цилиндр"]):
                    sec = "Двигатель"
                elif any(x in kl for x in ["генератор", "альтернатор"]):
                    sec = "Альтернатор"
                elif any(x in kl for x in ["длина", "ширина", "высота", "вес"]):
                    sec = "Габариты и вес"

                kv_line = f"{k}: {v}"
                groups.setdefault(sec, [])
                if not any(kv_line[:15].lower() in ex.lower() for ex in groups[sec]):
                    groups[sec].append(kv_line)

    res_h: List[str] = []
    ic = 0
    for s in ["Общие данные", "Двигатель", "Альтернатор", "Габариты и вес"]:
        items = groups.get(s)
        if items:
            res_h.append(f"<b>{s}</b><br>")
            for i in items:
                ic += 1
                res_h.append(f"&bull; {i}<br>")
            res_h.append("<br>")

    return "\n".join(res_h), title, ic


# --- ФОТО (УЛУЧШЕННЫЙ ПОИСК v64) ---
def extract_img(soup: BeautifulSoup, base_url: str) -> str:
    main_img_container = soup.select_one(".catalog-element-main-image")
    if main_img_container:
        img_tag = main_img_container.find("img")
        if img_tag:
            src = img_tag.get("data-src") or img_tag.get("src")
            if src and "logo" not in src.lower():
                return urljoin(base_url, src)
        link_tag = main_img_container.find("a", href=True)
        if link_tag and any(ext in link_tag["href"].lower() for ext in [".jpg", ".jpeg", ".png", ".webp"]):
            return urljoin(base_url, link_tag["href"])

    img = soup.select_one(".detail_picture img, .product-main-image img, .js-product-img")
    if img:
        src = img.get("data-src") or img.get("src")
        if src and "logo" not in src.lower():
            return urljoin(base_url, src)

    og = soup.find("meta", property="og:image")
    if og and "logo" not in og.get("content", "").lower():
        return urljoin(base_url, og.get("content", ""))

    return ""


def download_image_bytes(url: str) -> Optional[bytes]:
    if not url:
        return None
    try:
        r = requests.get(url, timeout=20, headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        return r.content
    except Exception as e:
        log(f"Image download error: {e}")
        return None


def bytes_to_b24_file(content: bytes, filename: str = "product.jpg") -> list:
    return [filename, base64.b64encode(content).decode("utf-8")]


# --- AI / SERVER2 ---
def _is_ai_enabled_value(v: object) -> bool:
    """
    Bitrix enumeration может вернуть:
    - "Да"
    - "да"
    - "Y"
    - "1"
    - ID варианта (строкой/числом)
    - list/dict в некоторых кейсах

    Временная безопасная логика:
    - всё, что явно похоже на "нет"/пусто -> False
    - всё остальное непустое -> True, если менеджер выбрал не "Нет"
    """
    if v is None:
        return False

    if isinstance(v, (list, tuple, set)):
        if not v:
            return False
        v = next(iter(v), None)
        if v is None:
            return False

    if isinstance(v, dict):
        # если вдруг Bitrix вернёт структуру
        for key in ("VALUE", "value", "NAME", "name", "ID", "id"):
            if key in v and v[key] not in (None, ""):
                v = v[key]
                break

    s = str(v).strip().lower()

    if s in {"", "0", "нет", "no", "n", "false", "не выбрано", "null", "none"}:
        return False

    if s in {"да", "yes", "y", "true", "1"}:
        return True

    # ВАЖНО:
    # для enumeration Bitrix очень часто приходит ID выбранного пункта.
    # Если значение непустое и это не "нет" — считаем, что флаг включен.
    return True


def process_image_via_ai_server(image_bytes: bytes, manager_prompt: str) -> Optional[bytes]:
    """Делегирует обработку изображения Серверу 2 через ai_processor.call_ai_server."""
    result = call_ai_server(image_bytes, manager_prompt=manager_prompt)
    if result.bytes_png is image_bytes:
        # call_ai_server вернул fallback — значит AI не сработал
        log("AI server skipped or failed; using original image")
        return None
    log(
        "AI server success: "
        f"remove={result.used_step_remove_overlays} "
        f"bg={result.used_step_background} "
        f"bg_desc={result.bg_description_en[:120]}"
    )
    return result.bytes_png


# --- BITRIX WORKFLOW ---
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


def write_product_file_property_via_crm(product_id: int, property_id: int, b24_file: list) -> bool:
    """
    Рабочий формат (подтвержден логами):
    crm.product.update fields: { "PROPERTY_<id>": {"fileData": ["name.jpg","base64"]} }
    """
    if not product_id or not property_id or not b24_file:
        return False
    fields = {f"PROPERTY_{int(property_id)}": {"fileData": b24_file}}
    resp = call_b24("crm.product.update", {"id": int(product_id), "fields": fields})
    log(f"[photo{property_id}][crm] resp={resp}")
    return not (isinstance(resp, dict) and resp.get("error"))


def run_parser_workflow(deal_id: int) -> None:
    load_dotenv()

    # env
    webhook = os.getenv("B24_WEBHOOK_URL")
    uf_url = os.getenv("UF_URL")
    uf_res = os.getenv("UF_RESULT")

    uf_photo_deal = os.getenv("UF_DEAL_PHOTO_FIELD", "UF_CRM_1771756215")

    product_image_property_id = int(os.getenv("PRODUCT_IMAGE_PROPERTY_ID", "2332"))
    duplicate_to_detail_picture = os.getenv("DUPLICATE_TO_DETAIL_PICTURE", "0") == "1"

    ai_enable_field_code = os.getenv("AI_ENABLE_FIELD_CODE", "UF_CRM_1772960770212").strip()
    ai_prompt_field_code = os.getenv("AI_PROMPT_FIELD_CODE", "UF_CRM_1771432739854").strip()

    try:
        deal = call_b24("crm.deal.get", {"id": deal_id}).get("result") or {}
        url = (deal.get(uf_url) or "").strip()
        if not url:
            return

        ai_flag_raw = deal.get(ai_enable_field_code)
        ai_prompt = (deal.get(ai_prompt_field_code) or "").strip()
        ai_enabled = _is_ai_enabled_value(ai_flag_raw)
        log(f"AI raw type={type(ai_flag_raw).__name__}, raw value={repr(ai_flag_raw)}")

        log(f"--- D_{deal_id} Processing v69 ---")
        log(f"AI flag raw={ai_flag_raw!r}, enabled={ai_enabled}, prompt={ai_prompt!r}")

        src = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=30).text
        soup = BeautifulSoup(src, "html.parser")
        desc_h, title, ic = _universal_parse(soup)

        img_url = extract_img(soup, url)
        log(f"Detected image URL: {img_url}")

        # Исходная картинка
        original_image_bytes = download_image_bytes(img_url)

        # Логика разделения:
        # - в товар всегда идёт исходник
        # - в сделку идёт AI-версия, если включено и успешно отработало
        product_image_bytes = original_image_bytes
        deal_image_bytes = original_image_bytes

        if original_image_bytes and ai_enabled:
            ai_bytes = process_image_via_ai_server(original_image_bytes, ai_prompt)
            if ai_bytes:
                deal_image_bytes = ai_bytes
                log(f"D_{deal_id}: AI image applied for deal, bytes={len(deal_image_bytes)}")
            else:
                log(f"D_{deal_id}: AI image skipped/fallback to original for deal")
        elif original_image_bytes:
            log(f"D_{deal_id}: AI disabled, using original image")

        product_b24_file = bytes_to_b24_file(product_image_bytes, filename="product.jpg") if product_image_bytes else None
        deal_b24_file = bytes_to_b24_file(deal_image_bytes, filename="product.png") if deal_image_bytes else None

        xml_id = hashlib.md5(url.encode()).hexdigest()
        exist = call_b24("crm.product.list", {"filter": {"XML_ID": xml_id}, "select": ["ID"]}).get("result")

        fields = {
            "name": title,
            "detailText": desc_h,
            "detailTextType": "html",
            "iblockSectionId": 348,
        }

        # detailPicture по желанию через env, и туда тоже только исходник
        if product_b24_file and duplicate_to_detail_picture:
            fields["detailPicture"] = {"fileData": product_b24_file}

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
            if not pid:
                raise RuntimeError(f"Failed Product ID: {res_obj}")
            pid = int(pid)
            p_status = "Карточка создана"

        # Товар: всегда исходник
        if product_b24_file and pid:
            okp = write_product_file_property_via_crm(pid, product_image_property_id, product_b24_file)
            log(f"[photo{product_image_property_id}] write_result={okp}")

        d_status = add_to_deal_smart(deal_id, pid)

        # Сделка: AI-версия, если она есть; иначе исходник
        upd_fields = {}
        if deal_b24_file:
            upd_fields[uf_photo_deal] = {"fileData": deal_b24_file}

        # НЕ пишем текст в поле комментария (uf_res)
        if upd_fields:
            call_b24("crm.deal.update", {"id": deal_id, "fields": upd_fields})

        # таймлайн/телега: безопасный report
        p_url = urlparse(webhook)
        domain = f"{p_url.scheme}://{p_url.netloc}"
        ai_status = "Да" if ai_enabled else "Нет"

        report = (
            f"🤖 [B]Парсер v69[/B]\n"
            f"🤝 [URL={domain}/crm/deal/details/{deal_id}/]Сделка D_{deal_id}[/URL]: {d_status}\n"
            f"📦 {p_status}: {title}\n"
            f"📝 Характеристик: {ic}\n"
            f"🖼 AI фото: {ai_status}\n"
            f"🌐 [URL={url}]Источник[/URL]"
        )

        call_b24(
            "crm.timeline.comment.add",
            {"fields": {"ENTITY_ID": deal_id, "ENTITY_TYPE": "deal", "COMMENT": report}},
        )
        send_telegram_msg(report)

        log(f"D_{deal_id} Success")

    except Exception as e:
        log(f"Error D_{deal_id}: {str(e)}")
        send_telegram_msg(f"❌ Ошибка D_{deal_id}: {str(e)}")


if __name__ == "__main__":
    load_dotenv()
    run_parser_workflow(int(os.getenv("DEAL_ID") or 0))