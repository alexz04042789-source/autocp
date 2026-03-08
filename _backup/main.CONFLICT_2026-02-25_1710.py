# main.py - VERSION 64b (FIX: correct file format for product property + safe logs)
# -*- coding: utf-8 -*-

<<<<<<< HEAD
import base64
import os
import re
import hashlib
import requests
from typing import Dict, List, Optional, Tuple
=======
import base64, os, re, hashlib, requests
from typing import Any, Dict, List, Optional, Tuple
>>>>>>> c530330 (fix: write product photo via crm.product (PROPERTY_2332))
from urllib.parse import urljoin, urlparse
from bs4 import BeautifulSoup
from dotenv import load_dotenv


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
        "график", "магазин", "свернуть", "подбор", "в корзину", "крематорий", "телеком"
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
    # 1) Специфический поиск для der-com.ru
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

    # 2) Общий поиск
    img = soup.select_one(".detail_picture img, .product-main-image img, .js-product-img")
    if img:
        src = img.get("data-src") or img.get("src")
        if src and "logo" not in src.lower():
            return urljoin(base_url, src)

    # 3) OpenGraph
    og = soup.find("meta", property="og:image")
    if og and "logo" not in og.get("content", "").lower():
        return urljoin(base_url, og.get("content", ""))

    return ""


def download_image_as_b24_file(url: str) -> Optional[list]:
    """Возвращает формат Bitrix fileData: ['name.jpg', '<base64>']"""
    if not url:
        return None
    try:
        r = requests.get(url, timeout=20, headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        return ["product.jpg", base64.b64encode(r.content).decode("utf-8")]
    except Exception as e:
        log(f"Image download error: {e}")
        return None


# --- BITRIX WORKFLOW ---
def call_b24(method: str, params: dict) -> dict:
    webhook = os.getenv("B24_WEBHOOK_URL")
    if not webhook:
        raise RuntimeError("B24_WEBHOOK_URL is not set")
    return requests.post(f"{webhook.rstrip('/')}/{method}.json", json=params, timeout=60).json()


def add_to_deal_smart(deal_id: int, product_id: int) -> str:
    cur = call_b24("crm.deal.productrows.get", {"id": deal_id}).get("result") or []
    if not any(int(r.get("PRODUCT_ID", 0)) == product_id for r in cur):
        rows = [{"PRODUCT_ID": int(r["PRODUCT_ID"]), "PRICE": r["PRICE"], "QUANTITY": r["QUANTITY"]} for r in cur]
        rows.append({"PRODUCT_ID": product_id, "PRICE": 0, "QUANTITY": 1})
        call_b24("crm.deal.productrows.set", {"id": deal_id, "rows": rows})
        return "✅ Добавлен в сделку"
    return "ℹ️ Обновлен"

<<<<<<< HEAD
=======
def _looks_like_format_error(res: dict) -> bool:
    err = str(res.get("error", "")).lower()
    desc = str(res.get("error_description", "")).lower()
    text = f"{err} {desc}"
    return "wrong format" in text or "format value" in text or "invalid value" in text

def _contains_field_error(res: dict, field_name: str) -> bool:
    err = str(res.get("error", "")).lower()
    desc = str(res.get("error_description", "")).lower()
    target = field_name.lower()
    return target in err or target in desc

def _safe_file_preview(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, list):
        if len(value) == 2 and isinstance(value[0], str) and isinstance(value[1], str):
            return [value[0], "<base64_hidden>"]
        return [_safe_file_preview(v) for v in value]
    if isinstance(value, dict):
        return {k: _safe_file_preview(v) for k, v in value.items()}
    return value

def set_product_image_fields(fields: dict, b24_file: list, prop_img_id: str, detail_fmt_idx: int, prop_fmt_idx: int) -> dict:
    result = dict(fields)
    detail_variants = [
        {"fileData": b24_file},
        b24_file,
        None,
    ]
    prop_variants = [
        {"fileData": b24_file},
        b24_file,
        [{"fileData": b24_file}],
        None,
    ]
    prop_key = f"property{prop_img_id}" if prop_img_id else None

    detail_payload = detail_variants[min(detail_fmt_idx, len(detail_variants) - 1)]
    prop_payload = prop_variants[min(prop_fmt_idx, len(prop_variants) - 1)]

    if detail_payload is not None:
        result["detailPicture"] = detail_payload
    else:
        result.pop("detailPicture", None)

    if prop_key:
        if prop_payload is not None:
            result[prop_key] = prop_payload
        else:
            result.pop(prop_key, None)

    return result

def detect_product_property_info(prop_img_id: str) -> None:
    if not prop_img_id:
        log("PRODUCT_IMAGE_PROPERTY_ID is empty")
        return
    try:
        prop_id = int(prop_img_id)
    except ValueError:
        log(f"PRODUCT_IMAGE_PROPERTY_ID is not numeric: '{prop_img_id}'")
        return

    methods = ["catalog.productProperty.get", "crm.product.property.get"]
    for method in methods:
        res = call_b24(method, {"id": prop_id})
        if not res.get("error"):
            info = res.get("result") or {}
            log(
                "Property check via "
                f"{method}: id={prop_id}, type={info.get('propertyType') or info.get('PROPERTY_TYPE')}, "
                f"multiple={info.get('multiple') or info.get('MULTIPLE')}"
            )
            return
        log(f"Property check failed via {method}: {res.get('error')} | {res.get('error_description')}")
    log("Could not determine product property type for image field")

def upsert_product_with_image_fallback(method: str, method_params: dict, base_fields: dict, b24_file: Optional[list], prop_img_id: str) -> Tuple[dict, bool, str]:
    if not b24_file:
        params = dict(method_params)
        params["fields"] = base_fields
        log(f"Product call method: {method} (no product image)")
        return call_b24(method, params), True, ""

    detail_fmt_idx, prop_fmt_idx = 0, 0
    last_res: dict = {}
    prop_key = f"property{prop_img_id}" if prop_img_id else ""

    for attempt in range(1, 8):
        fields = set_product_image_fields(base_fields, b24_file, prop_img_id, detail_fmt_idx, prop_fmt_idx)
        params = dict(method_params)
        params["fields"] = fields

        log(f"Product call method: {method}, attempt={attempt}")
        log(
            "Product image payload preview: "
            f"detailPicture={_safe_file_preview(fields.get('detailPicture'))}, "
            f"{prop_key or 'property<empty>'}={_safe_file_preview(fields.get(prop_key) if prop_key else None)}"
        )

        res = call_b24(method, params)
        last_res = res
        log(f"Product API response: error={res.get('error')} | error_description={res.get('error_description')}")

        if not res.get("error"):
            return res, True, ""
        if not _looks_like_format_error(res):
            return res, False, f"{res.get('error')}: {res.get('error_description')}"

        changed = False
        if _contains_field_error(res, "detailPicture"):
            if detail_fmt_idx < 2:
                detail_fmt_idx += 1
                changed = True
                log(f"Fallback detailPicture format -> #{detail_fmt_idx + 1}")
        if prop_key and _contains_field_error(res, prop_key):
            if prop_fmt_idx < 3:
                prop_fmt_idx += 1
                changed = True
                log(f"Fallback {prop_key} format -> #{prop_fmt_idx + 1}")

        if not changed:
            if detail_fmt_idx < 2:
                detail_fmt_idx += 1
                changed = True
                log(f"Generic format fallback detailPicture -> #{detail_fmt_idx + 1}")
            elif prop_key and prop_fmt_idx < 3:
                prop_fmt_idx += 1
                changed = True
                log(f"Generic format fallback {prop_key} -> #{prop_fmt_idx + 1}")

        if not changed:
            break

    return last_res, False, f"{last_res.get('error')}: {last_res.get('error_description')}"
>>>>>>> c530330 (fix: write product photo via crm.product (PROPERTY_2332))

def run_parser_workflow(deal_id: int) -> None:
    try:
        load_dotenv()
<<<<<<< HEAD

        webhook = os.getenv("B24_WEBHOOK_URL")
        uf_url = os.getenv("UF_URL")
        uf_photo = "UF_CRM_1771756215"

        if not webhook or not uf_url:
            raise RuntimeError("B24_WEBHOOK_URL and/or UF_URL are not set")

=======
        webhook, uf_url = os.getenv("B24_WEBHOOK_URL"), os.getenv("UF_URL")
        uf_photo = "UF_CRM_1771756215" 
>>>>>>> c530330 (fix: write product photo via crm.product (PROPERTY_2332))
        deal = call_b24("crm.deal.get", {"id": deal_id}).get("result") or {}
        url = (deal.get(uf_url) or "").strip()
        if not url:
            log(f"D_{deal_id}: empty URL in field {uf_url}")
            return

        log(f"--- D_{deal_id} Processing v64b ---")
        src = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=30).text
        soup = BeautifulSoup(src, "html.parser")
        desc_h, title, ic = _universal_parse(soup)

        img_url = extract_img(soup, url)
        log(f"Detected image URL: {img_url}")
        b24_file = download_image_as_b24_file(img_url)
        prop_img_id = str(os.getenv("PRODUCT_IMAGE_PROPERTY_ID") or "").strip()
        log(f"Resolved PRODUCT_IMAGE_PROPERTY_ID='{prop_img_id}'")
        if b24_file and len(b24_file) == 2:
            log(f"b24_file prepared: filename={b24_file[0]}, base64_present={bool(b24_file[1])}")
        else:
            log("b24_file is empty or invalid")
        detect_product_property_info(prop_img_id)

        xml_id = hashlib.md5(url.encode()).hexdigest()
<<<<<<< HEAD
        exist = call_b24("crm.product.list", {"filter": {"XML_ID": xml_id}, "select": ["ID"]}).get("result") or []

        prop_img_id = str(os.getenv("PRODUCT_IMAGE_PROPERTY_ID") or "").strip()
        iblock_id = str(os.getenv("B24_IBLOCK_ID") or "").strip()

        # ⚠️ ВАЖНО:
        # - Для товара/каталога картинка должна быть в виде массива ["name", "base64"], БЕЗ {"fileData": ...}
        # - Для UF-поля сделки — {"fileData": ["name", "base64"]}
        fields = {
            "name": title,
            "detailText": desc_h,
            "detailTextType": "html",
            "iblockSectionId": 348,
        }

        if b24_file:
            # стандартная детальная картинка товара (если Bitrix примет)
            fields["detailPicture"] = b24_file

            # свойство товара (важно для шаблона {ProductsProductProperty2332})
            if prop_img_id:
                fields[f"property{prop_img_id}"] = b24_file

        pid: Optional[int] = None

        if exist:
            pid = int(exist[0]["ID"])
            res = call_b24("catalog.product.update", {"id": pid, "fields": fields})
            log(f"Product update res: {res}")

            # fallback: если detailPicture не принимается — пробуем только property
            if res.get("error") and "detailPicture" in fields:
                log("Update failed with detailPicture. Retrying without detailPicture...")
                fields2 = dict(fields)
                fields2.pop("detailPicture", None)
                res2 = call_b24("catalog.product.update", {"id": pid, "fields": fields2})
                log(f"Product update retry res: {res2}")

            p_status = "Карточка обновлена"
        else:
            if not iblock_id:
                raise RuntimeError("B24_IBLOCK_ID is not set (required for product.add)")

            fields.update({"iblockId": iblock_id, "xmlId": xml_id})
            res_obj = call_b24("catalog.product.add", {"fields": fields})
            log(f"Product add res: {res_obj}")

            # fallback: если detailPicture не принимается — пробуем только property
            if res_obj.get("error") and "detailPicture" in fields:
                log("Add failed with detailPicture. Retrying without detailPicture...")
                fields2 = dict(fields)
                fields2.pop("detailPicture", None)
                res_obj = call_b24("catalog.product.add", {"fields": fields2})
                log(f"Product add retry res: {res_obj}")

=======
        exist = call_b24("crm.product.list", {"filter": {"XML_ID": xml_id}, "select": ["ID"]}).get("result")
        
        fields = {"name": title, "detailText": desc_h, "detailTextType": "html", "iblockSectionId": 348}

        pid = None
        product_img_ok, product_img_err = True, ""
        if exist:
            pid = int(exist[0]["ID"])
            res, product_img_ok, product_img_err = upsert_product_with_image_fallback(
                "catalog.product.update",
                {"id": pid},
                fields,
                b24_file,
                prop_img_id,
            )
            p_status = "Карточка обновлена"
        else:
            fields.update({"iblockId": os.getenv("B24_IBLOCK_ID"), "xmlId": xml_id})
            res_obj, product_img_ok, product_img_err = upsert_product_with_image_fallback(
                "catalog.product.add",
                {},
                fields,
                b24_file,
                prop_img_id,
            )
            
>>>>>>> c530330 (fix: write product photo via crm.product (PROPERTY_2332))
            res_data = res_obj.get("result")
            pid_val = (res_data.get("id") or res_data.get("element", {}).get("id")) if isinstance(res_data, dict) else res_data
            if not pid_val:
                raise RuntimeError(f"Failed Product ID: {res_obj}")

            pid = int(pid_val)
            p_status = "Карточка создана"

        d_status = add_to_deal_smart(deal_id, pid)
<<<<<<< HEAD

        # update deal photo
        upd_fields = {}
        if b24_file:
            upd_fields[uf_photo] = {"fileData": b24_file}
        if upd_fields:
            deal_upd_res = call_b24("crm.deal.update", {"id": deal_id, "fields": upd_fields})
            log(f"Deal update res: {deal_upd_res}")

        p_url = urlparse(webhook)
        domain = f"{p_url.scheme}://{p_url.netloc}"
        report = (
            f"🤖 [B]Парсер v64b[/B]\n"
            f"🤝 [URL={domain}/crm/deal/details/{deal_id}/]Сделка D_{deal_id}[/URL]: {d_status}\n"
            f"📦 {p_status}: {title}\n"
            f"📝 Характеристик: {ic}\n"
            f"🌐 [URL={url}]Источник[/URL]"
        )
        call_b24(
            "crm.timeline.comment.add",
            {"fields": {"ENTITY_ID": deal_id, "ENTITY_TYPE": "deal", "COMMENT": report}},
        )
=======
        upd_fields = {}
        if b24_file: upd_fields[uf_photo] = {"fileData": b24_file}
        if upd_fields:
            call_b24("crm.deal.update", {"id": deal_id, "fields": upd_fields})

        img_status_line = "картинка в товар записалась"
        if not product_img_ok and b24_file:
            img_status_line = f"картинка в товар НЕ записалась, причина: {product_img_err}"
            log(img_status_line)

        p_url = urlparse(webhook)
        domain = f"{p_url.scheme}://{p_url.netloc}"
        report = (f"🤖 [B]Парсер v64[/B]\n🤝 [URL={domain}/crm/deal/details/{deal_id}/]Сделка D_{deal_id}[/URL]: {d_status}\n"
                  f"📦 {p_status}: {title}\n🖼️ {img_status_line}\n📝 Характеристик: {ic}\n🌐 [URL={url}]Источник[/URL]")
        call_b24("crm.timeline.comment.add", {"fields": {"ENTITY_ID": deal_id, "ENTITY_TYPE": "deal", "COMMENT": report}})
>>>>>>> c530330 (fix: write product photo via crm.product (PROPERTY_2332))
        send_telegram_msg(report)
        log(f"D_{deal_id} Success")

    except Exception as e:
        log(f"Error D_{deal_id}: {str(e)}")
        send_telegram_msg(f"❌ Ошибка D_{deal_id}: {str(e)}")


if __name__ == "__main__":
    load_dotenv()
    run_parser_workflow(int(os.getenv("DEAL_ID") or 0))