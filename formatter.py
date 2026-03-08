# formatter.py
# -*- coding: utf-8 -*-
"""
Stage 1 formatter: in-memory КП форматирование (без GUI).
Вход: bytes (.docx)
Выход: bytes (.docx)

Логика приближена к kp_formatter_gui_v1_3.py:
- Найти верхнюю таблицу КП (наименование/цена/сумма + строки с цифрой).
- Для каждой товарной строки в колонке "Наименование":
  - извлечь название (первый непустой абзац)
  - извлечь первую картинку (если есть)
  - извлечь характеристики (абзацы после картинки или после названия)
- Очистить ячейку "Наименование" в верхней таблице: оставить только название.
- Ниже таблицы вставить по каждому товару:
  - пустые строки
  - заголовок с названием
  - картинку (если есть)
  - "Технические характеристики"
  - таблицу характеристик (2 колонки)
"""

from __future__ import annotations

import copy
import io
import re
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.table import Table
from docx.text.paragraph import Paragraph

NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}

SECTION_ALIASES = {
    "общие данные": "Общие данные",
    "основные характеристики": "Общие данные",
    "двигатель": "Двигатель",
    "генератор": "Генератор",
    "альтернатор": "Генератор",
    "топливная система": "Топливная система",
    "массо-габаритные характеристики": "Габариты и вес",
    "габариты и вес": "Габариты и вес",
    "производитель": "Производитель",
}


def normalize(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").replace("\xa0", " ")).strip()


def para_has_image(p: Paragraph) -> bool:
    """
    Проверка картинки в абзаце.
    Совместимо с python-docx, где BaseOxmlElement.xpath может не принимать namespaces=.
    """
    try:
        return bool(p._p.xpath(".//w:drawing", namespaces=NS))
    except TypeError:
        return "w:drawing" in p._p.xml
    except Exception:
        try:
            return bool(p._p.xpath(".//*[local-name()='drawing']"))
        except Exception:
            return False


def is_numeric_item_row(row) -> bool:
    first = normalize(row.cells[0].text if len(row.cells) > 0 else "")
    return bool(re.fullmatch(r"\d+", first))


def append_after(anchor_elm, new_elm):
    parent = anchor_elm.getparent()
    idx = parent.index(anchor_elm)
    parent.insert(idx + 1, new_elm)
    return new_elm


def make_para_xml(doc: Document, text: str = "", align=None, bold: bool = False):
    p = doc.add_paragraph("")
    if align is not None:
        p.alignment = align
    if text:
        r = p.add_run(text)
        r.bold = bold
    elm = p._p
    elm.getparent().remove(elm)
    return elm


def make_blank_xml(doc: Document):
    return make_para_xml(doc, "")


def make_table_xml(doc: Document, rows_data: List[Tuple]):
    tbl = doc.add_table(rows=0, cols=2)
    try:
        tbl.style = "Table Grid"
    except Exception:
        pass

    for item in rows_data:
        kind = item[0]
        cells = tbl.add_row().cells

        if kind == "section":
            cells[0].text = item[1]
            merged = cells[0].merge(cells[1])
            p = merged.paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            if p.runs:
                p.runs[0].bold = True
            else:
                p.add_run(item[1]).bold = True

        elif kind == "kv":
            cells[0].text = item[1]
            cells[1].text = item[2]

        else:  # text
            cells[0].text = ""
            cells[1].text = item[1]

    elm = tbl._tbl
    elm.getparent().remove(elm)
    return elm


def detect_main_price_table(doc: Document) -> Table:
    best = None
    for tbl in doc.tables:
        head = " ".join(c.text for r in tbl.rows[:3] for c in r.cells).lower()
        score = 0
        if "наименование" in head:
            score += 3
        if "цена" in head:
            score += 2
        if "сумма" in head:
            score += 1
        if "кол-во" in head or "кол во" in head:
            score += 1
        score += min(sum(1 for r in tbl.rows if is_numeric_item_row(r)), 5)
        if best is None or score > best[0]:
            best = (score, tbl)

    if not best or best[0] < 5:
        raise RuntimeError("Не найдена верхняя таблица КП (Наименование/Цена/Сумма).")
    return best[1]


@dataclass
class ProductItem:
    row_idx: int
    name: str
    image_para: Optional[Paragraph]
    chars_text: str
    warnings: List[str] = field(default_factory=list)


def extract_products(main_tbl: Table) -> List[ProductItem]:
    out: List[ProductItem] = []

    for i, row in enumerate(main_tbl.rows):
        if not is_numeric_item_row(row):
            continue
        if len(row.cells) < 2:
            continue

        cell = row.cells[1]
        paras = cell.paragraphs
        if not paras:
            continue

        name = None
        for p in paras:
            t = normalize(p.text)
            if t:
                name = t
                break
        if not name:
            name = f"Товар {len(out) + 1}"

        image_para = None
        for p in paras:
            if para_has_image(p):
                image_para = p
                break

        parts = []
        after = image_para is None
        for p in paras:
            if p is image_para:
                after = True
                continue
            if not after:
                continue
            t = p.text or ""
            if normalize(t) and normalize(t) != normalize(name):
                parts.append(t)

        item = ProductItem(i, name, image_para, "\n".join(parts).strip())

        if image_para is None:
            item.warnings.append(f"Товар {len(out) + 1}: не найдено изображение в ячейке наименования.")
        if not normalize(item.chars_text):
            item.warnings.append(f"Товар {len(out) + 1}: не найдены характеристики в ячейке наименования.")

        out.append(item)

    if not out:
        raise RuntimeError("Не найдены строки товаров в верхней таблице.")
    return out


def cleanup_main_table(main_tbl: Table, products: List[ProductItem]) -> None:
    by = {p.row_idx: p for p in products}
    for i, row in enumerate(main_tbl.rows):
        p = by.get(i)
        if not p:
            continue
        cell = row.cells[1]
        paras = cell.paragraphs
        if not paras:
            cell.text = p.name
            continue
        paras[0].text = p.name
        for extra in list(paras[1:]):
            extra._element.getparent().remove(extra._element)


def split_lines(text: str) -> List[str]:
    txt = (text or "").replace("\r", "")
    lines = []
    for raw in txt.split("\n"):
        s = raw.strip()
        if not s:
            continue
        if s.count("•") > 1:
            for c in [x.strip() for x in s.split("•") if x.strip()]:
                lines.append("• " + c)
        else:
            lines.append(s)
    return lines


def canonical_section(line: str) -> Optional[str]:
    s = normalize(line).strip("•").strip().lower().rstrip(":")
    return SECTION_ALIASES.get(s)


def fix_glue(s: str) -> str:
    s = s.replace("Исполнениев ", "Исполнение: в ")
    s = s.replace("Тип запускаавтоматический", "Тип запуска: автоматический")
    s = s.replace("Тип запускаэлектростарт", "Тип запуска: электростарт")
    return s


def explode_line(line: str) -> List[str]:
    s = fix_glue(normalize(line).lstrip("•").strip())
    if s.count(":") >= 2 and "Исполнение" in s and "Тип запуска" in s:
        m = re.match(r"^(Тип запуска):\s*(.+?)\s*:\s*(Исполнение):\s*(.+)$", s)
        if m:
            return [
                f"{m.group(1)}: {m.group(2)}",
                f"{m.group(3)}: {m.group(4)}",
            ]
    return [s]


def parse_kv(line: str) -> Tuple[Optional[str], str]:
    s = fix_glue(normalize(line).lstrip("•").strip())
    glue_labels = [
        "Тип запуска",
        "Исполнение",
        "Мощность",
        "Напряжение",
        "Расход топлива",
        "Объем бака",
        "Объём бака",
        "Модель",
        "Номинальный ток",
    ]

    for lbl in glue_labels:
        if s.startswith(lbl) and ":" not in s:
            tail = s[len(lbl):].strip()
            if tail:
                return lbl, tail

    if ":" in s:
        k, v = s.split(":", 1)
        k = normalize(k)
        v = normalize(v)
        if k and v:
            return k, v

    for sep in [" — ", " – ", " - "]:
        if sep in s:
            k, v = s.split(sep, 1)
            k = normalize(k)
            v = normalize(v)
            if k and v:
                return k, v

    return None, s


def build_rows(chars_text: str) -> List[Tuple]:
    rows = []
    for raw in split_lines(chars_text):
        sec = canonical_section(raw)
        if sec:
            rows.append(("section", sec))
            continue

        for part in explode_line(raw):
            if not part:
                continue
            k, v = parse_kv(part)
            if k is None:
                rows.append(("text", v))
            else:
                rows.append(("kv", k, v))

    if rows and not any(r[0] == "section" for r in rows):
        rows = [("section", "Общие данные")] + rows

    compact = []
    for r in rows:
        if compact and r[0] == compact[-1][0] == "section" and r[1] == compact[-1][1]:
            continue
        compact.append(r)

    return compact


def process_kp_logic(input_bytes: bytes) -> bytes:
    """
    In-memory: bytes(docx) -> bytes(docx)
    """
    src = io.BytesIO(input_bytes)
    doc = Document(src)

    main_tbl = detect_main_price_table(doc)
    products = extract_products(main_tbl)
    cleanup_main_table(main_tbl, products)

    anchor = main_tbl._tbl

    for p in products:
        anchor = append_after(anchor, make_blank_xml(doc))
        anchor = append_after(anchor, make_blank_xml(doc))
        anchor = append_after(anchor, make_para_xml(doc, p.name, WD_ALIGN_PARAGRAPH.CENTER, True))

        if p.image_para is not None:
            img_xml = copy.deepcopy(p.image_para._p)
            try:
                Paragraph(img_xml, doc).alignment = WD_ALIGN_PARAGRAPH.CENTER
            except Exception:
                pass
            anchor = append_after(anchor, img_xml)
            anchor = append_after(anchor, make_blank_xml(doc))

        anchor = append_after(anchor, make_para_xml(doc, "Технические характеристики"))

        rows_data = build_rows(p.chars_text)
        if rows_data:
            anchor = append_after(anchor, make_table_xml(doc, rows_data))
        else:
            p.warnings.append("Не удалось распарсить характеристики.")
            anchor = append_after(anchor, make_blank_xml(doc))

    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()