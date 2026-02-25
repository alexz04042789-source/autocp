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
