"""
Алгоритмы для модуля «Замер».

Базовые правила (Excel-лист «рекомендации»):
  - Рек. дверь  = (проём.h - 70, проём.w - 100)
  - Рек. проём  = (двери.h + 70, двери.w + 100)

Зависимость от типа двери:
  - Межкомнатная / входная — базовые правила выше.
  - Двустворчатая — по высоте те же +70, по ширине сумма ширин двух полотен + 100.
    Ширина полотен хранится строкой-суммой («800 + 800»), а рек. проём считается
    от суммы.
  - Сдвижная / Другое — авторасчёта нет: СМ заполняет рекомендации вручную,
    и они не обязательны.

Текстовые рекомендации по проёму выводятся, когда фактическое отклонение
выходит за пороги:
  - высота: 60 мм или 80 мм
  - ширина: 90 мм или 110 мм
(то есть допускается отклонение фактического проёма от рекомендуемого до 10 мм)
"""
import re
from typing import Optional, Tuple, List, Dict, Any


# Типы дверей, для которых рекомендации не считаются автоматически
NO_AUTO_RECOMMENDATION_TYPES = {'sliding', 'opening_frame', 'entrance_slopes', 'pocket', 'partition', 'entrance_overlay', 'other'}
# Тип двери с двумя полотнами: ширина задаётся суммой
DOUBLE_DOOR_TYPE = 'double'


# --- Ширина двустворчатой двери («800 + 800») ---

def parse_door_width_parts(text) -> List[int]:
    """
    Разбирает ширину двустворчатой двери из строки-суммы: '800 + 800' → [800, 800].
    Принимает любые разделители («800+800», «800 / 800», «800, 800»).
    """
    if text is None:
        return []
    return [int(n) for n in re.findall(r'\d+', str(text)) if int(n) > 0]


def sum_door_width_parts(text) -> Optional[int]:
    """Суммарная ширина полотен из строки-суммы: '800 + 800' → 1600."""
    parts = parse_door_width_parts(text)
    return sum(parts) if parts else None


def format_door_width_parts(parts: List[int]) -> str:
    """Собирает строку-сумму из ширин полотен: [800, 800] → '800 + 800'."""
    return ' + '.join(str(p) for p in parts if p)


def split_double_door_width(total: Optional[int]) -> str:
    """
    Делит суммарную ширину на два полотна: 1600 → '800 + 800'.
    Нечётный остаток отдаём первому полотну (1601 → '801 + 800').
    """
    if not total or total <= 0:
        return ''
    half = total // 2
    return format_door_width_parts([total - half, half])


# --- Базовые расчёты ---

def calculate_door_recommendation(
    opening_h: Optional[int],
    opening_w: Optional[int],
    door_type: str = '',
) -> Tuple[Optional[int], Optional[int]]:
    """
    Рекомендуемый размер двери по фактическому проёму.
    Дверь = проём - 70 (высота) / -100 (ширина).
    Для сдвижной и «другое» авторасчёта нет — СМ заполняет вручную.
    Для двустворчатой ширина — суммарная (делится на полотна отдельно).
    """
    if (door_type or '') in NO_AUTO_RECOMMENDATION_TYPES:
        return None, None
    rec_h = max(0, opening_h - 70) if opening_h else None
    rec_w = max(0, opening_w - 100) if opening_w else None
    return rec_h, rec_w


def calculate_opening_recommendation(
    door_h: Optional[int],
    door_w: Optional[int],
    door_type: str = '',
) -> Tuple[Optional[int], Optional[int]]:
    """
    Рекомендуемый размер проёма под существующую дверь.
    Проём = дверь + 70 (высота) / +100 (ширина).
    Для двустворчатой door_w — сумма ширин полотен, правило то же (+100).
    Для сдвижной и «другое» авторасчёта нет.
    """
    if (door_type or '') in NO_AUTO_RECOMMENDATION_TYPES:
        return None, None
    rec_h = (door_h + 70) if door_h else None
    rec_w = (door_w + 100) if door_w else None
    return rec_h, rec_w


# --- Текстовые рекомендации (Лист 7 ТЗ) ---

# Допуск фактического проёма от рекомендуемого, мм (и по высоте, и по ширине)
OPENING_TOLERANCE_MM = 10
# Текст, когда СМ не снял фактические размеры, но указал рекомендуемый проём
BRING_TO_RECOMMENDED_TEXT = 'Привести размеры проёма к рекомендованным'
REWORK_TEXT = 'Доработать проём до рекомендуемого размера'


def opening_rework_text(
    actual_h: Optional[int],
    actual_w: Optional[int],
    rec_opening_h: Optional[int],
    rec_opening_w: Optional[int],
) -> str:
    """
    Текст для столбца «Доработать размеры проёмов» в бланке замера.
      - фактических размеров нет, но рекомендуемый проём задан →
        «Привести размеры проёма к рекомендованным» (СМ снял только рекомендации);
      - факт отличается от рекомендуемого больше чем на 10 мм → «Доработать проём…»;
      - иначе пусто.
    """
    has_actual = bool(actual_h or actual_w)
    has_rec = bool(rec_opening_h or rec_opening_w)
    if not has_rec:
        return ''
    if not has_actual:
        return BRING_TO_RECOMMENDED_TEXT
    off_by_height = bool(
        rec_opening_h and actual_h and abs(rec_opening_h - actual_h) > OPENING_TOLERANCE_MM
    )
    off_by_width = bool(
        rec_opening_w and actual_w and abs(rec_opening_w - actual_w) > OPENING_TOLERANCE_MM
    )
    return REWORK_TEXT if (off_by_height or off_by_width) else ''


def build_recommendation_text(
    opening_h: Optional[int],
    opening_w: Optional[int],
    door_h: Optional[int],
    door_w: Optional[int],
    door_type: str = '',
    rec_opening_h: Optional[int] = None,
    rec_opening_w: Optional[int] = None,
) -> str:
    """
    Строит рекомендации для проёма в кратком виде:
    «Увеличить проём по высоте до 2570, уменьшить проём по ширине до 900».
    Пороги (допуск ±10 мм от рекомендуемого проёма):
        - высота: проём не превышает дверь на 60 мм → увеличить
        - высота: проём превышает дверь на 80 мм → уменьшить
        - ширина: проём не превышает дверь на 90 мм → увеличить
        - ширина: проём превышает дверь на 110 мм → уменьшить
    """
    parts: List[str] = []

    # СМ не снял фактические размеры проёма, но указал рекомендуемый — тогда
    # вместо расчётных рекомендаций выводим общее указание. Проверяем ДО отсечки
    # по типу двери: у сдвижной и «другое» это основной сценарий.
    if opening_h is None and opening_w is None:
        return BRING_TO_RECOMMENDED_TEXT if (rec_opening_h or rec_opening_w) else ''

    # Сдвижная / «другое»: рекомендации задаёт СМ вручную, авто-текст не строим
    if (door_type or '') in NO_AUTO_RECOMMENDATION_TYPES:
        return ''

    if opening_h is not None and door_h is not None:
        delta_h = opening_h - door_h
        if delta_h < 60:
            parts.append(f'увеличить проём по высоте до {door_h + 70}')
        elif delta_h > 80:
            parts.append(f'уменьшить проём по высоте до {door_h + 70}')

    if opening_w is not None and door_w is not None:
        delta_w = opening_w - door_w
        if delta_w < 90:
            parts.append(f'увеличить проём по ширине до {door_w + 100}')
        elif delta_w > 110:
            parts.append(f'уменьшить проём по ширине до {door_w + 100}')

    if not parts:
        return ''
    text = ', '.join(parts)
    return text[0].upper() + text[1:]


# --- Валидации ---

def validate_lift_required(openings: List[Dict[str, Any]]) -> bool:
    """
    Если хотя бы один проём имеет высоту > 2300 — поле «лифт» обязательно.
    Возвращает True, если требуется указание лифта.
    """
    for op in openings:
        h = op.get('actual_height') or op.get('recommended_door_height')
        if h and int(h) > 2300:
            return True
    return False


INVERSO_TYPES = {'B_INVERSO', 'D_INVERSO', 'B_D_INVERSO'}


def validate_inverso_warning(opening_type: str) -> bool:
    """Для Inverso открываний — флаг для красного предупреждения."""
    return (opening_type or '').upper() in INVERSO_TYPES


def inverso_warning_text() -> str:
    """Текст предупреждения для Inverso."""
    return 'Inverso: увеличьте высоту полотна на 1 см.'


def lift_impossible_warning(lift_available, stairs_available) -> Optional[str]:
    """Если ни лифт, ни лестница не подходят — невозможен подъём."""
    if lift_available is False and stairs_available is False:
        return 'При данных размерах подъём невозможен.'
    return None
