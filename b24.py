# b24.py
from __future__ import annotations

import base64
import json
from typing import Any, Dict, List, Optional

import requests


class B24Error(RuntimeError):
    pass


def _method_url(webhook_url: str, method: str) -> str:
    return webhook_url.rstrip("/") + "/" + method + ".json"


def call_post(webhook_url: str, method: str, payload: Dict[str, Any] | None = None, timeout: int = 60) -> Dict[str, Any]:
    url = _method_url(webhook_url, method)
    try:
        r = requests.post(url, json=(payload or {}), timeout=timeout)
    except requests.RequestException as e:
        raise B24Error(f"HTTP request failed for {method}: {e}") from e

    # бывает 200 с error внутри
    try:
        data = r.json()
    except Exception:
        raise B24Error(f"Non-JSON response for {method}: HTTP {r.status_code}, body={r.text[:500]}")

    if r.status_code >= 400:
        raise B24Error(f"HTTP {r.status_code} for {method}: {data}")

    if isinstance(data, dict) and data.get("error"):
        raise B24Error(f"{method}: {data}")

    return data


def make_file_data(filename: str, content: bytes) -> List[str]:
    b64 = base64.b64encode(content).decode("ascii")
    return [filename, b64]


# -------- CRM DEAL --------

def deal_get(webhook_url: str, deal_id: str | int) -> Dict[str, Any]:
    data = call_post(webhook_url, "crm.deal.get", {"id": int(deal_id)})
    return data.get("result") or {}


def deal_update(webhook_url: str, deal_id: str | int, fields: Dict[str, Any]) -> bool:
    data = call_post(webhook_url, "crm.deal.update", {"id": int(deal_id), "fields": fields})
    return bool(data.get("result"))


def deal_productrows_get(webhook_url: str, deal_id: str | int) -> List[Dict[str, Any]]:
    data = call_post(webhook_url, "crm.deal.productrows.get", {"id": int(deal_id)})
    return data.get("result") or []


def deal_productrows_set(webhook_url: str, deal_id: str | int, rows: List[Dict[str, Any]]) -> bool:
    data = call_post(webhook_url, "crm.deal.productrows.set", {"id": int(deal_id), "rows": rows})
    return bool(data.get("result"))


def timeline_comment_add(webhook_url: str, deal_id: str | int, text: str) -> int:
    payload = {"fields": {"ENTITY_TYPE": "deal", "ENTITY_ID": int(deal_id), "COMMENT": text}}
    data = call_post(webhook_url, "crm.timeline.comment.add", payload)
    # обычно result = id
    res = data.get("result")
    try:
        return int(res)
    except Exception:
        return 0


# -------- CATALOG --------

def catalog_list(webhook_url: str) -> List[Dict[str, Any]]:
    data = call_post(webhook_url, "catalog.catalog.list", {"select": ["id", "name", "iblockId"]})
    return data.get("result", {}).get("catalogs") or data.get("result") or []


def catalog_get(webhook_url: str, catalog_id: int) -> Dict[str, Any]:
    data = call_post(webhook_url, "catalog.catalog.get", {"id": int(catalog_id)})
    # у кого-то result.catalog, у кого-то result
    res = data.get("result") or {}
    if isinstance(res, dict) and "catalog" in res:
        return res.get("catalog") or {}
    return res if isinstance(res, dict) else {}


def product_list(
    webhook_url: str,
    *,
    iblock_id: int,
    xml_id: str,
    select: Optional[List[str]] = None,
    limit: int = 5,
) -> List[Dict[str, Any]]:
    sel = list(select or [])
    # ВАЖНО: Bitrix требует минимум id и iblockId
    if "id" not in [s.lower() for s in sel]:
        sel.append("id")
    if not any(s.lower() == "iblockid" for s in sel):
        sel.append("iblockId")

    payload = {
        "filter": {"iblockId": int(iblock_id), "xmlId": xml_id},
        "select": sel,
        "order": {"id": "DESC"},
    }
    data = call_post(webhook_url, "catalog.product.list", payload)
    items = data.get("result", {}).get("products") or data.get("result", {}).get("items") or data.get("result") or []
    return (items[:limit] if isinstance(items, list) else [])


def product_add(webhook_url: str, fields: Dict[str, Any]) -> int:
    data = call_post(webhook_url, "catalog.product.add", {"fields": fields})
    res = data.get("result")

    # варианты формата ответа
    if isinstance(res, int) or (isinstance(res, str) and res.isdigit()):
        return int(res)
    if isinstance(res, dict):
        # часто: {"element":{"id":123}}
        if isinstance(res.get("element"), dict) and res["element"].get("id") is not None:
            return int(res["element"]["id"])
        if res.get("id") is not None:
            return int(res["id"])

    raise B24Error(f"catalog.product.add: cannot read id from response: {data}")


def product_update(webhook_url: str, product_id: int, fields: Dict[str, Any]) -> bool:
    data = call_post(webhook_url, "catalog.product.update", {"id": int(product_id), "fields": fields})
    return bool(data.get("result"))


# -------- OPTIONAL: product images (можно не трогать) --------
def product_image_add(webhook_url: str, product_id: int, file_data: List[str], sort: int = 100) -> int:
    """
    Опционально. На части порталов параметры отличаются.
    Я оставил как best-effort:
      fields: { fileName, fileContent, sort }
    """
    filename, b64 = file_data[0], file_data[1]
    payload = {
        "productId": int(product_id),
        "fields": {
            "fileName": filename,
            "fileContent": b64,
            "sort": int(sort),
        },
    }
    data = call_post(webhook_url, "catalog.productImage.add", payload)
    res = data.get("result")
    try:
        return int(res)
    except Exception:
        if isinstance(res, dict) and res.get("id") is not None:
            return int(res["id"])
        return 0
        
def get_document_content(webhook_url: str, document_id: str | int, timeout: int = 120) -> bytes:
    """
    Получить байты .docx из Bitrix Document Generator:
    1) crm.documentgenerator.document.get
    2) скачать файл по downloadUrlMachine / downloadUrl
    Поддерживаем оба формата ответа:
       - result.downloadUrlMachine
       - result.document.downloadUrlMachine
    """
    data = call_post(
        webhook_url,
        "crm.documentgenerator.document.get",
        {"id": int(document_id)},
        timeout=timeout,
    )

    res = data.get("result") or {}
    doc = res.get("document") if isinstance(res, dict) else None

    url = None
    if isinstance(doc, dict):
        url = doc.get("downloadUrlMachine") or doc.get("downloadUrl")
    if not url and isinstance(res, dict):
        url = res.get("downloadUrlMachine") or res.get("downloadUrl")

    if not url:
        raise B24Error(f"document.get: no downloadUrlMachine in response: {data}")

    try:
        r = requests.get(url, timeout=timeout)
        r.raise_for_status()
        return r.content
    except requests.RequestException as e:
        raise B24Error(f"Failed to download document from download URL: {e}") from e


def upload_kp_to_deal(
    webhook_url: str,
    deal_id: str | int,
    file_content: bytes,
    filename: str,
    field_code: str,
) -> bool:
    """
    Загрузить файл в file-поле сделки через crm.deal.update.
    Формат для single file field:
      UF_CRM_xxx: { fileData: [filename, base64] }
    """
    file_data = make_file_data(filename, file_content)

    payload = {
        "id": int(deal_id),
        "fields": {
            field_code: {
                "fileData": file_data
            }
        },
        "params": {
            "REGISTER_SONET_EVENT": "N"
        }
    }

    data = call_post(webhook_url, "crm.deal.update", payload)
    return bool(data.get("result"))

def download_document_by_url(url: str, timeout: int = 120) -> bytes:
    """
    Скачать docx по прямой ссылке/URL, которую отдает BP Bitrix (DocumentDocx).
    """
    if not url or not str(url).strip():
        raise B24Error("Empty document URL")

    try:
        r = requests.get(str(url).strip(), timeout=timeout)
        r.raise_for_status()
        return r.content
    except requests.RequestException as e:
        raise B24Error(f"Failed to download document by url: {e}") from e

def document_list(
    webhook_url: str,
    *,
    entity_type_id: int,
    entity_id: int,
    timeout: int = 120,
) -> list[dict]:
    """
    Получить список документов генератора по CRM-сущности.
    Для сделки entity_type_id = 2.
    """
    data = call_post(
        webhook_url,
        "crm.documentgenerator.document.list",
        {
            "filter": {
                "entityTypeId": int(entity_type_id),
                "entityId": int(entity_id),
            }
        },
        timeout=timeout,
    )

    res = data.get("result") or {}
    if isinstance(res, dict):
        return res.get("documents") or res.get("items") or []
    if isinstance(res, list):
        return res
    return []


def get_latest_deal_document_content(
    webhook_url: str,
    deal_id: int,
    timeout: int = 120,
) -> bytes:
    """
    Находит самый свежий документ по сделке и скачивает его содержимое.
    """
    docs = document_list(
        webhook_url,
        entity_type_id=2,   # deal
        entity_id=int(deal_id),
        timeout=timeout,
    )

    if not docs:
        raise B24Error(f"No generated documents found for deal {deal_id}")

    def _doc_id(doc: dict) -> int:
        raw = doc.get("id") or doc.get("ID") or 0
        try:
            return int(raw)
        except Exception:
            return 0

    latest = max(docs, key=_doc_id)
    latest_id = _doc_id(latest)

    if not latest_id:
        raise B24Error(f"Could not determine latest document id for deal {deal_id}: {latest}")

    return get_document_content(webhook_url, latest_id, timeout=timeout)

def document_template_list(webhook_url: str, timeout: int = 120) -> list[dict]:
    """
    Получить список шаблонов генератора документов.
    """
    data = call_post(
        webhook_url,
        "crm.documentgenerator.template.list",
        {},
        timeout=timeout,
    )

    res = data.get("result") or {}
    if isinstance(res, dict):
        return res.get("templates") or res.get("items") or []
    if isinstance(res, list):
        return res
    return []

def document_add(
    webhook_url: str,
    *,
    template_id: int,
    entity_type_id: int,
    entity_id: int,
    values: dict | None = None,
    timeout: int = 120,
) -> int:
    """
    Создать документ генератора по шаблону и CRM-сущности.
    Для сделки entity_type_id = 2.
    """
    payload = {
        "templateId": int(template_id),
        "entityTypeId": int(entity_type_id),
        "entityId": int(entity_id),
    }
    if values:
        payload["values"] = values

    data = call_post(
        webhook_url,
        "crm.documentgenerator.document.add",
        payload,
        timeout=timeout,
    )

    res = data.get("result")
    if isinstance(res, int) or (isinstance(res, str) and str(res).isdigit()):
        return int(res)

    if isinstance(res, dict):
        if res.get("id") is not None:
            return int(res["id"])
        if isinstance(res.get("document"), dict) and res["document"].get("id") is not None:
            return int(res["document"]["id"])

    raise B24Error(f"document.add: cannot read id from response: {data}")


def create_and_get_document_content(
    webhook_url: str,
    *,
    template_id: int,
    deal_id: int,
    timeout: int = 120,
) -> bytes:
    """
    Создать документ по шаблону для сделки и сразу скачать его содержимое.
    """
    document_id = document_add(
        webhook_url,
        template_id=int(template_id),
        entity_type_id=2,   # deal
        entity_id=int(deal_id),
        timeout=timeout,
    )
    return get_document_content(webhook_url, document_id, timeout=timeout)