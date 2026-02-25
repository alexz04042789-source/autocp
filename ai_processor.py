# ai_processor.py
"""
Стабильная обработка фото товара:
1) (опционально) Удаление наклеек/бейджей/оверлеев с сохранением исходного объекта (images.edit, без mask, input_fidelity=high)
2) Замена ТОЛЬКО фона по отрасли/промпту менеджера (images.edit + mask из rembg, чтобы объект не менялся)

Главная идея стабильности:
- Не генерируем “фон отдельно” и не делаем коллаж (это даёт галлюцинации).
- Всегда работаем через Image Edit (image-to-image).
- Для замены фона используем mask: редактируется только фон, объект защищён.

Документация:
- Images Edit (Python): https://developers.openai.com/api/reference/python/resources/images/methods/edit/
"""

from __future__ import annotations

import base64
import io
import os
import re
from dataclasses import dataclass
from typing import Optional, Tuple, List

from PIL import Image, ImageOps
from rembg import remove
from openai import OpenAI


# ----------------------------
# Настройки/мэппинг отраслей
# ----------------------------

INDUSTRY_BG = {
    "рыбная фирма": "a clean modern seafood processing facility interior, realistic, no logos, no text",
    "рыбная компания": "a clean modern seafood processing facility interior, realistic, no logos, no text",
    "рыбзавод": "a clean modern seafood processing facility interior, realistic, no logos, no text",
    "датацентр": "a clean modern data center interior with server racks, realistic, no logos, no text",
    "интернет-телеком": "a modern telecom/IT office or network operations center, realistic, no logos, no text",
    "нефть": "an industrial oil facility background, realistic, no logos, no text",
    "нефть и газ": "an industrial oil & gas facility background, realistic, no logos, no text",
    "газ": "an industrial gas facility background, realistic, no logos, no text",
    "энергетика": "a clean power engineering / substation background, realistic, no logos, no text",
    "строительство": "a clean construction site background, realistic, no logos, no text",
    "склад": "a clean modern warehouse background, realistic, no logos, no text",
    "логистика": "a clean modern warehouse background, realistic, no logos, no text",
}

DEFAULT_BG = "a clean neutral studio background, realistic, no logos, no text"


def _norm_text(s: Optional[str]) -> str:
    return (s or "").strip().lower()


def _has_cyrillic(text: str) -> bool:
    return bool(re.search(r"[А-Яа-яЁё]", text or ""))


def _client() -> OpenAI:
    # Берёт OPENAI_API_KEY из окружения
    return OpenAI(api_key=os.getenv("OPENAI_API_KEY"))


# ----------------------------
# Небольшие “стабилизаторы”
# ----------------------------

def _to_png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _load_image_bytes_as_rgba(image_bytes: bytes) -> Image.Image:
    img = Image.open(io.BytesIO(image_bytes))
    return img.convert("RGBA")


def _ensure_reasonable_size_rgba(img: Image.Image, max_side: int = 1536) -> Image.Image:
    w, h = img.size
    m = max(w, h)
    if m <= max_side:
        return img
    scale = max_side / float(m)
    nw, nh = int(w * scale), int(h * scale)
    return img.resize((nw, nh), Image.Resampling.LANCZOS)


def _dhash(img: Image.Image, size: int = 9) -> int:
    """
    Очень простой hash для выбора “наиболее похожего” результата среди n вариантов.
    """
    g = ImageOps.grayscale(img).resize((size, size - 1), Image.Resampling.LANCZOS)
    px = list(g.getdata())
    # сравнение соседей по строкам
    bits = 0
    bitpos = 0
    for y in range(size - 1):
        row = px[y * size:(y + 1) * size]
        for x in range(size - 1):
            bits |= (1 if row[x] > row[x + 1] else 0) << bitpos
            bitpos += 1
    return bits


def _hamming(a: int, b: int) -> int:
    return (a ^ b).bit_count()


# ----------------------------
# Перевод промпта (опционально)
# ----------------------------

def _translate_to_english(client: OpenAI, text: str) -> str:
    """
    Если менеджер пишет “рыбная фирма, цех” — можно перевести в EN для стабильности.
    Если не хочешь перевод — просто верни text.
    """
    if not text or not _has_cyrillic(text):
        return text

    model = os.getenv("OPENAI_TEXT_MODEL", "gpt-4o-mini").strip() or "gpt-4o-mini"
    try:
        resp = client.responses.create(
            model=model,
            input=[
                {"role": "system", "content": "Translate the user text to concise natural English describing a background location. Output only the translation."},
                {"role": "user", "content": text},
            ],
        )
        out = (resp.output_text or "").strip()
        return out or text
    except Exception:
        return text


# ----------------------------
# Промпты для Images Edit
# ----------------------------

def _prompt_remove_overlays() -> str:
    # Слово “watermark” лучше не педалировать. Говорим “overlays/labels/badges”.
    return (
        "Edit the input product photo.\n"
        "Remove ALL stickers, labels, badges, overlays, and any text blocks placed on top of the equipment.\n"
        "Keep the equipment identical to the input: same shape, proportions, colors, and details.\n"
        "Do NOT add any new text or logos. Keep it realistic like a catalog photo.\n"
        "Do NOT change the background in this step.\n"
    )


def _prompt_replace_background(bg_desc_en: str) -> str:
    return (
        "Edit the input product photo.\n"
        "Keep the equipment identical to the input: same shape, proportions, colors, and details.\n"
        f"Replace ONLY the background with: {bg_desc_en}.\n"
        "No text. No logos. Keep it realistic like a professional catalog photo.\n"
    )


def _bg_from_industry(industry: Optional[str], manager_prompt: Optional[str], client: OpenAI) -> str:
    """
    Возвращает EN-описание фона.
    Приоритет:
    1) manager_prompt (если заполнен) -> перевод в EN (если нужно)
    2) industry -> мэппинг
    3) DEFAULT_BG
    """
    mp = (manager_prompt or "").strip()
    if mp:
        mp_en = _translate_to_english(client, mp)
        return mp_en or DEFAULT_BG

    ind = _norm_text(industry)
    if ind in INDUSTRY_BG:
        return INDUSTRY_BG[ind]

    # иногда пишут “Рыбная фирма” с лишними словами — попробуем contains
    for k, v in INDUSTRY_BG.items():
        if k in ind and ind:
            return v

    return DEFAULT_BG


# ----------------------------
# Маска фона через rembg
# ----------------------------

def _make_background_edit_mask_png(input_rgba: Image.Image) -> bytes:
    """
    Маска для images.edit:
    - прозрачные области (alpha=0) = где РЕДАКТИРОВАТЬ
    - непрозрачные (alpha=255) = где НЕ трогать

    Мы делаем маску: объект (генератор) защищаем (alpha=255),
    фон делаем прозрачным (alpha=0) => редактируется только фон.

    Для этого используем rembg: получаем изображение с прозрачным фоном.
    """
    # rembg принимает bytes; даём PNG bytes, чтобы alpha был корректный
    src_bytes = _to_png_bytes(input_rgba)
    cut_bytes = remove(src_bytes)  # PNG with alpha
    cut = Image.open(io.BytesIO(cut_bytes)).convert("RGBA")
    alpha = cut.split()[-1]  # 0 фон, 255 объект

    # Нам нужно: фон=0 (редактировать), объект=255 (защитить)
    # Уже так и есть. Сделаем RGBA маску.
    mask = Image.new("RGBA", cut.size, (0, 0, 0, 0))
    mask.putalpha(alpha)  # alpha: 0 фон, 255 объект
    return _to_png_bytes(mask)


# ----------------------------
# Основной процессор
# ----------------------------

@dataclass
class AIImageProcessResult:
    bytes_png: bytes
    used_step_remove_overlays: bool
    used_step_background: bool
    bg_description_en: str


class AIProcessor:
    """
    Использование:
        p = AIProcessor()
        out = p.process_image(original_bytes, industry=..., manager_prompt=...)
        return out.bytes_png
    """

    def __init__(self):
        self.api_key = os.getenv("OPENAI_API_KEY", "").strip()
        self.enabled = (os.getenv("OPENAI_IMAGE_ENABLED", "1").strip() != "0")

        self.image_model = os.getenv("OPENAI_IMAGE_MODEL", "gpt-image-1.5").strip() or "gpt-image-1.5"
        self.size = os.getenv("OPENAI_IMAGE_SIZE", "1024x1024").strip() or "1024x1024"
        self.quality = os.getenv("OPENAI_IMAGE_QUALITY", "high").strip() or "high"
        self.output_format = "png"  # фиксируем PNG ради предсказуемости
        self.input_fidelity = os.getenv("OPENAI_IMAGE_INPUT_FIDELITY", "high").strip() or "high"

        # Сколько вариантов генерить в каждом шаге (1..10)
        self.n_variants = int(os.getenv("OPENAI_IMAGE_N", "2").strip() or "2")

        # Фаза 1 можно выключить, если будет “не трогать объект вообще”
        self.enable_remove_overlays = (os.getenv("OPENAI_IMAGE_REMOVE_OVERLAYS", "1").strip() != "0")

        self.timeout = int(os.getenv("OPENAI_IMAGE_TIMEOUT", "180").strip() or "180")

        self.client = _client() if (self.api_key and self.enabled) else None

    def _images_edit(self, image_png_bytes: bytes, prompt: str, mask_png_bytes: Optional[bytes] = None, n: int = 1) -> List[bytes]:
        """
        Возвращает список PNG bytes длиной n.
        """
        assert self.client is not None

        kwargs = dict(
            model=self.image_model,
            image=[("input.png", image_png_bytes, "image/png")],
            prompt=prompt,
            size=self.size,
            quality=self.quality,
            output_format=self.output_format,
            n=n,
            input_fidelity=self.input_fidelity,
            timeout=self.timeout,
        )
        if mask_png_bytes is not None:
            kwargs["mask"] = ("mask.png", mask_png_bytes, "image/png")

        resp = self.client.images.edit(**kwargs)  # см. docs
        outs = []
        for item in resp.data:
            b64 = item.b64_json
            outs.append(base64.b64decode(b64))
        return outs

    def _pick_closest(self, original_rgba: Image.Image, candidates_png: List[bytes]) -> bytes:
        """
        Выбираем самый “похожий” на оригинал по dhash.
        Это резко снижает шанс, что модель “перерисует” объект.
        """
        ref_hash = _dhash(original_rgba)

        best = candidates_png[0]
        best_score = 10**9
        for b in candidates_png:
            try:
                img = _load_image_bytes_as_rgba(b)
                score = _hamming(ref_hash, _dhash(img))
                if score < best_score:
                    best_score = score
                    best = b
            except Exception:
                continue
        return best

    def process_image(self, original_bytes: bytes, industry: Optional[str] = None, manager_prompt: Optional[str] = None) -> AIImageProcessResult:
        """
        Возвращает всегда PNG bytes.
        Если API не доступен — вернёт исходник, но нормализованный в PNG.
        """
        # Приводим исходник к RGBA и “разумному” размеру
        original_rgba = _ensure_reasonable_size_rgba(_load_image_bytes_as_rgba(original_bytes), max_side=1536)
        original_png = _to_png_bytes(original_rgba)

        if not self.enabled or not self.api_key or self.client is None:
            return AIImageProcessResult(
                bytes_png=original_png,
                used_step_remove_overlays=False,
                used_step_background=False,
                bg_description_en="",
            )

        # ---- Шаг 0: фон из отрасли/промпта
        bg_desc_en = _bg_from_industry(industry, manager_prompt, self.client)

        # ---- Шаг 1: удалить наклейки/оверлеи (без mask)
        step1_png = original_png
        used_remove = False

        if self.enable_remove_overlays:
            try:
                prompt1 = _prompt_remove_overlays()
                cand1 = self._images_edit(step1_png, prompt1, mask_png_bytes=None, n=max(1, self.n_variants))
                step1_png = self._pick_closest(original_rgba, cand1) if len(cand1) > 1 else cand1[0]
                used_remove = True
            except Exception:
                # фоллбек: просто идём дальше с оригиналом
                step1_png = original_png
                used_remove = False

        # Обновим reference для выбора похожести на следующем шаге:
        step1_rgba = _ensure_reasonable_size_rgba(_load_image_bytes_as_rgba(step1_png), max_side=1536)

        # ---- Шаг 2: заменить ТОЛЬКО фон по маске (объект не трогаем)
        used_bg = False
        try:
            mask_png = _make_background_edit_mask_png(step1_rgba)
            prompt2 = _prompt_replace_background(bg_desc_en)
            cand2 = self._images_edit(_to_png_bytes(step1_rgba), prompt2, mask_png_bytes=mask_png, n=max(1, self.n_variants))
            final_png = self._pick_closest(step1_rgba, cand2) if len(cand2) > 1 else cand2[0]
            used_bg = True
        except Exception:
            final_png = _to_png_bytes(step1_rgba)
            used_bg = False

        # Гарантируем валидный PNG на выходе
        try:
            final_rgba = _load_image_bytes_as_rgba(final_png)
            final_png = _to_png_bytes(final_rgba)
        except Exception:
            final_png = original_png

        return AIImageProcessResult(
            bytes_png=final_png,
            used_step_remove_overlays=used_remove,
            used_step_background=used_bg,
            bg_description_en=bg_desc_en,
        )


# ----------------------------
# Backward-compatible function
# ----------------------------

def process_image_with_ai(original_bytes: bytes, user_prompt: str, industry: Optional[str] = None) -> bytes:
    """
    Совместимость с твоим текущим вызовом.
    user_prompt = поле менеджера (“рыбная фирма…”, “офис телеком…”, и т.д.)
    industry = поле отрасли (опционально)
    """
    p = AIProcessor()
    res = p.process_image(original_bytes, industry=industry, manager_prompt=user_prompt)
    return res.bytes_png
