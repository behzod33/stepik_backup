"""Задания своих уроков: проверка настроек, показ без правильных ответов и проверка ответа (раздел 9.7 ТЗ)."""

import random
from decimal import Decimal, InvalidOperation
from typing import Any

from web.archive import CourseArchive
from web.notebook import render_markdown
from web.own_schemas import StepDraftIn
from web.render import render_step_html
from web.schemas import TaskAnswerIn, TaskOut

# Тип задания → поле source, в котором хранится правильный ответ
ANSWER_FIELDS = {
    'choice': 'options',
    'number': 'number',
    'string': 'answers',
    'matching': 'pairs',
    'sorting': 'items',
}
MIN_ITEMS = 2
# Больше цифр перед запятой в ответе не бывает; огромная степень переполнила бы вычисления
MAX_NUMBER_DIGITS = 30
OUTDATED_TASK = 'Задание изменилось: обновите страницу и ответьте ещё раз'

DEFAULT_TASKS: dict[str, dict[str, Any]] = {
    'choice': {'options': [{'text': 'Правильный ответ', 'is_correct': True}, {'text': 'Неправильный ответ'}]},
    'number': {'number': 0},
    'string': {'answers': ['ответ']},
    'matching': {'pairs': [{'first': 'Первое', 'second': 'Один'}, {'first': 'Второе', 'second': 'Два'}]},
    'sorting': {'items': ['Первое', 'Второе']},
}


def has_task(step_type: str, source: dict[str, Any]) -> bool:
    """True, если у шага заполнен правильный ответ; у скопированных заданий Stepik его нет."""
    field = ANSWER_FIELDS.get(step_type)
    return field is not None and source.get(field) not in (None, [])


def check_task_draft(step_type: str, draft: StepDraftIn) -> None:
    """Проверяет настройки задания. ValueError — с понятным объяснением, что исправить."""
    if not has_task(step_type, draft.model_dump()):
        raise ValueError('Заполните правильный ответ')
    if step_type == 'choice':
        _check_choice_draft(draft)
    elif step_type == 'matching':
        _check_items([pair.second for pair in draft.pairs], 'пар')
    elif step_type == 'sorting':
        _check_items(draft.items, 'элементов')


def build_task(step_type: str, step_json: dict[str, Any], course: CourseArchive) -> TaskOut | None:
    """Задание для страницы урока без правильных ответов; None — если проверять нечего."""
    source = step_json.get('source') or {}
    if not has_task(step_type, source):
        return None
    prompts: list[str] = []
    if step_type == 'choice':
        options = [option['text'] for option in source['options']]
    elif step_type in ('matching', 'sorting'):
        items = _list_ordered_items(step_type, source)
        options = [items[index] for index in _shuffle_indexes(int(step_json['id']), len(items))]
        prompts = [pair['first'] for pair in source['pairs']] if step_type == 'matching' else []
    else:
        options = []
    return TaskOut(
        kind=step_type,
        is_multiple=bool(source.get('is_multiple')),
        options=[_render_text(text, course) for text in options],
        prompts=[_render_text(text, course) for text in prompts],
    )


def is_answer_correct(step_type: str, step_json: dict[str, Any], answer: TaskAnswerIn) -> bool:
    """Проверяет ответ. ValueError — если задание изменилось или ответ введён неверно."""
    source = step_json['source']
    if step_type == 'choice':
        if len(answer.choices) != len(source['options']):
            raise ValueError(OUTDATED_TASK)
        return [bool(option['is_correct']) for option in source['options']] == answer.choices
    if step_type == 'number':
        difference = abs(_parse_number(answer.text) - Decimal(str(source['number'])))
        return difference <= Decimal(str(source['tolerance']))
    if step_type == 'string':
        is_case_sensitive = bool(source['is_case_sensitive'])
        given = _normalize_text(answer.text, is_case_sensitive)
        return given in [_normalize_text(text, is_case_sensitive) for text in source['answers']]
    return _is_order_correct(_list_ordered_items(step_type, source), int(step_json['id']), answer.order)


def describe_answer(step_type: str, step_json: dict[str, Any], answer: TaskAnswerIn) -> str:
    """Ответ понятным текстом для истории попыток: она не изменится, даже если задание потом исправят."""
    source = step_json['source']
    if step_type == 'choice':
        chosen = zip(source['options'], answer.choices, strict=True)
        return '; '.join(option['text'] for option, is_chosen in chosen if is_chosen)
    if step_type in ('number', 'string'):
        return answer.text.strip()
    items = _list_ordered_items(step_type, source)
    indexes = _shuffle_indexes(int(step_json['id']), len(items))
    ordered = [items[indexes[position]] for position in answer.order]
    if step_type == 'sorting':
        return ' → '.join(ordered)
    pairs = zip(source['pairs'], ordered, strict=True)
    return '; '.join(f'{pair["first"]} — {second}' for pair, second in pairs)


def _check_choice_draft(draft: StepDraftIn) -> None:
    correct_count = sum(1 for option in draft.options if option.is_correct)
    if len(draft.options) < MIN_ITEMS:
        raise ValueError('В тесте должно быть не меньше двух вариантов ответа')
    if correct_count == 0:
        raise ValueError('Отметьте хотя бы один правильный вариант')
    if correct_count > 1 and not draft.is_multiple:
        raise ValueError('Правильных вариантов несколько: включите «Несколько правильных ответов»')


def _check_items(items: list[str], title: str) -> None:
    if len(items) < MIN_ITEMS:
        raise ValueError(f'Нужно не меньше двух {title}')
    if len(set(items)) == 1:
        raise ValueError('Все элементы одинаковые: задание нельзя решить неправильно')


def _list_ordered_items(step_type: str, source: dict[str, Any]) -> list[str]:
    """Элементы в правильном порядке: правые части пар или строки сортировки."""
    if step_type == 'matching':
        return [pair['second'] for pair in source['pairs']]
    return list(source['items'])


def _shuffle_indexes(step_id: int, count: int) -> list[int]:
    """Постоянный для шага случайный порядок: его можно повторить при проверке, не передавая ответ в браузер."""
    indexes = list(range(count))
    random.Random(step_id).shuffle(indexes)
    if indexes == sorted(indexes):
        # исходный порядок — это готовый ответ, поэтому он сдвигается
        indexes = [*indexes[1:], indexes[0]]
    return indexes


def _is_order_correct(items: list[str], step_id: int, order: list[int]) -> bool:
    """Сравнивает тексты, а не номера: одинаковые элементы можно менять местами."""
    if sorted(order) != list(range(len(items))):
        raise ValueError(OUTDATED_TASK)
    shown_items = [items[index] for index in _shuffle_indexes(step_id, len(items))]
    return [shown_items[position] for position in order] == items


def _parse_number(text: str) -> Decimal:
    """Число из ответа; дробную часть можно отделить точкой или запятой."""
    try:
        number = Decimal(text.strip().replace(',', '.'))
    except InvalidOperation as error:
        raise ValueError('Введите число, например 3,14') from error
    if not number.is_finite() or number.adjusted() > MAX_NUMBER_DIGITS:
        raise ValueError('Введите обычное число, например 3,14')
    return number


def _normalize_text(text: str, is_case_sensitive: bool) -> str:
    """Убирает лишние пробелы и, если нужно, разницу между большими и маленькими буквами."""
    cleaned = ' '.join(text.split())
    return cleaned if is_case_sensitive else cleaned.casefold()


def _render_text(text: str, course: CourseArchive) -> str:
    return render_step_html(render_markdown(text), course)
