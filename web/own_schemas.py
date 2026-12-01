"""Pydantic-модели редактора своих курсов (раздел 9.7 ТЗ)."""

from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

from web.schemas import MAX_ANSWER_LENGTH, MAX_TASK_ITEMS, MAX_TEXT_LENGTH, MAX_TITLE_LENGTH

MAX_LESSON_TEXT_LENGTH = 1_000_000
MAX_IMPORT_LENGTH = 10_000_000
MAX_NUMBER = 1e15
MAX_POINTS = 1000
DEFAULT_POINTS = 1
MAX_ATTEMPTS = 1000
SITE_VIDEO_PATTERN = r'^(/media/\d+/videos/[^\s"<>]+)?$'


class TitleIn(BaseModel):
    """Название модуля или урока."""

    title: str = Field(min_length=1, max_length=MAX_TITLE_LENGTH)


class CourseIn(TitleIn):
    """Название и описание своего курса."""

    summary: str = Field(default='', max_length=MAX_TEXT_LENGTH)


class NewStepIn(BaseModel):
    """Тип нового шага."""

    type: Literal['text', 'video', 'choice', 'number', 'string', 'matching', 'sorting', 'code']


class QuizOptionIn(BaseModel):
    """Вариант ответа теста."""

    text: str = Field(min_length=1, max_length=MAX_TEXT_LENGTH)
    is_correct: bool = False


TaskText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_ANSWER_LENGTH)]


class PairIn(BaseModel):
    """Пара задания на сопоставление."""

    first: TaskText
    second: TaskText


class SampleIn(BaseModel):
    """Пример для задания с кодом: ввод и ожидаемый вывод."""

    input: str = Field(default='', max_length=MAX_TEXT_LENGTH)
    output: str = Field(default='', max_length=MAX_TEXT_LENGTH)


class StepDraftIn(BaseModel):
    """Содержимое шага из редактора. max_attempts = 0 — попытки не ограничены."""

    format: Literal['markdown', 'html'] = 'markdown'
    text: str = Field(default='', max_length=MAX_LESSON_TEXT_LENGTH)
    video_url: str = Field(default='', pattern=SITE_VIDEO_PATTERN)
    is_multiple: bool = False
    options: list[QuizOptionIn] = Field(default_factory=list, max_length=MAX_TASK_ITEMS)
    number: float | None = Field(default=None, ge=-MAX_NUMBER, le=MAX_NUMBER)
    tolerance: float = Field(default=0, ge=0, le=MAX_NUMBER)
    answers: list[TaskText] = Field(default_factory=list, max_length=MAX_TASK_ITEMS)
    is_case_sensitive: bool = False
    pairs: list[PairIn] = Field(default_factory=list, max_length=MAX_TASK_ITEMS)
    items: list[TaskText] = Field(default_factory=list, max_length=MAX_TASK_ITEMS)
    points: int = Field(default=DEFAULT_POINTS, ge=0, le=MAX_POINTS)
    max_attempts: int = Field(default=0, ge=0, le=MAX_ATTEMPTS)
    hint: str = Field(default='', max_length=MAX_TEXT_LENGTH)
    explanation: str = Field(default='', max_length=MAX_TEXT_LENGTH)
    samples: list[SampleIn] = Field(default_factory=list, max_length=MAX_TASK_ITEMS)
    code_template: str = Field(default='', max_length=MAX_TEXT_LENGTH)


class MoveIn(BaseModel):
    """Сдвиг на одно место: -1 — выше, 1 — ниже."""

    offset: Literal[-1, 1]


class ImportLessonIn(BaseModel):
    """Готовый урок из файла."""

    file_name: str = Field(min_length=1, max_length=MAX_TITLE_LENGTH)
    text: str = Field(max_length=MAX_IMPORT_LENGTH)


class CopyLessonIn(BaseModel):
    """Урок курса, который нужно скопировать."""

    course_id: int
    lesson_id: int


class SavedOut(BaseModel):
    """Адрес, который нужно открыть после сохранения."""

    url: str


class PreviewOut(BaseModel):
    """Очищенный HTML для предпросмотра."""

    html: str
