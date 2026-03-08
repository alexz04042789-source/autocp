# ai_processor.py — Server 1
"""
Сервер 1: делегирует обработку изображений Серверу 2 (AI Worker) через HTTP.

Все настройки берутся из переменных окружения:
  AI_IMAGE_SERVER_URL   — URL эндпоинта /process-image на Сервере 2
  AI_IMAGE_SERVER_TOKEN — токен авторизации (заголовок X-API-Token)
  OPENAI_IMAGE_ENABLED  — глобальный флаг включения AI (0 = отключить)
  OPENAI_IMAGE_TIMEOUT  — таймаут запроса в секундах (по умолчанию 180)
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional

import requests


@dataclass
class AIImageProcessResult:
    bytes_png: bytes
    used_step_remove_overlays: bool
    used_step_background: bool
    bg_description_en: str


def _fallback(image_bytes: bytes) -> AIImageProcessResult:
    return AIImageProcessResult(
        bytes_png=image_bytes,
        used_step_remove_overlays=False,
        used_step_background=False,
        bg_description_en="",
    )


def call_ai_server(
    image_bytes: bytes,
    *,
    industry: Optional[str] = None,
    manager_prompt: Optional[str] = None,
) -> AIImageProcessResult:
    """
    Отправляет изображение на Сервер 2 и возвращает обработанный результат.
    При любой ошибке или отключённом флаге возвращает исходные байты.
    """
    ai_url = os.getenv("AI_IMAGE_SERVER_URL", "").strip()
    ai_token = os.getenv("AI_IMAGE_SERVER_TOKEN", "").strip()
    enabled = os.getenv("OPENAI_IMAGE_ENABLED", "1").strip() != "0"
    timeout = int(os.getenv("OPENAI_IMAGE_TIMEOUT", "180").strip() or "180")

    if not enabled or not ai_url or not ai_token or not image_bytes:
        return _fallback(image_bytes)

    try:
        resp = requests.post(
            ai_url,
            files={"file": ("product.jpg", image_bytes, "image/jpeg")},
            data={
                "industry": industry or "",
                "manager_prompt": manager_prompt or "",
            },
            headers={"X-API-Token": ai_token},
            timeout=timeout,
        )

        if resp.status_code != 200:
            return _fallback(image_bytes)

        ctype = resp.headers.get("Content-Type", "")
        if "image/png" not in ctype and "application/octet-stream" not in ctype:
            return _fallback(image_bytes)

        return AIImageProcessResult(
            bytes_png=resp.content,
            used_step_remove_overlays=(
                resp.headers.get("X-AI-Remove-Overlays", "false").lower() == "true"
            ),
            used_step_background=(
                resp.headers.get("X-AI-Background", "false").lower() == "true"
            ),
            bg_description_en=resp.headers.get("X-AI-BG-Description", ""),
        )

    except Exception:
        return _fallback(image_bytes)


def process_image_with_ai(
    original_bytes: bytes,
    user_prompt: str,
    industry: Optional[str] = None,
) -> bytes:
    """
    Публичный интерфейс для main.py на Сервере 1.
    Возвращает PNG-байты обработанного изображения (или исходник при ошибке).
    """
    result = call_ai_server(
        original_bytes,
        industry=industry,
        manager_prompt=user_prompt,
    )
    return result.bytes_png
