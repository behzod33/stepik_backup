"""Pydantic-модели запросов и ответов JSON API сайта (раздел 9.3 ТЗ)."""

from pydantic import BaseModel, Field

MAX_TEXT_LENGTH = 100_000


class PassedIn(BaseModel):
    """Локальная отметка «Пройдено»."""

    passed: bool


class TextIn(BaseModel):
    """Заметка или ответ владельца к шагу."""

    text: str = Field(max_length=MAX_TEXT_LENGTH)


class TextOut(BaseModel):
    """Сохранённая заметка или ответ."""

    step_id: int
    text: str
    updated_at: str | None = None


class VideoPositionIn(BaseModel):
    """Позиция видео в секундах."""

    seconds: float = Field(ge=0)


class VideoPositionOut(BaseModel):
    """Сохранённая позиция видео."""

    step_id: int
    seconds: float


class LastViewedIn(BaseModel):
    """Последний открытый шаг курса."""

    step_id: int


class LastViewedOut(BaseModel):
    """Сохранённый последний шаг курса."""

    course_id: int
    step_id: int


class StepProgressOut(BaseModel):
    """Прохождение шага: локальная отметка, данные Stepik и итог."""

    step_id: int
    passed: bool
    local_passed: bool
    stepik_passed: bool


class CourseProgressOut(BaseModel):
    """Прогресс по шагам курса."""

    course_id: int
    total: int
    passed: int
    percent: int
    steps: list[StepProgressOut]


class CourseSummaryOut(BaseModel):
    """Карточка загруженного курса."""

    course_id: int
    title: str
    url: str
    cover_url: str | None
    lessons: int
    steps: int
    passed: int
    percent: int
    access: str | None
    continue_url: str | None
    has_last_viewed: bool


class StepBriefOut(BaseModel):
    """Шаг в оглавлении урока."""

    step_id: int
    position: int
    type: str
    url: str
    passed: bool


class LessonOut(BaseModel):
    """Урок в оглавлении курса."""

    lesson_id: int
    unit_id: int
    number: int
    title: str
    url: str
    total: int
    passed: int
    steps: list[StepBriefOut]


class SectionOut(BaseModel):
    """Модуль с уроками."""

    section_id: int
    position: int
    title: str
    lessons: list[LessonOut]


class CourseDetailOut(BaseModel):
    """Структура курса из syllabus.json с отметками прохождения."""

    course_id: int
    title: str
    stepik_url: str
    sections: list[SectionOut]


class VideoTrackOut(BaseModel):
    """Субтитры видео (WebVTT для <track>)."""

    language: str
    src: str


class VideoOut(BaseModel):
    """Видео шага."""

    src: str | None
    poster: str | None
    duration: float | None
    tracks: list[VideoTrackOut]


class CodeSampleOut(BaseModel):
    """Пример ввода и вывода задания с кодом."""

    input: str
    output: str


class CodeTemplateOut(BaseModel):
    """Шаблон кода для языка."""

    language: str
    highlight: str
    code: str


class CodeTaskOut(BaseModel):
    """Части задания с кодом: ограничения, примеры, шаблоны."""

    time_limit: float | None
    memory_limit: float | None
    samples: list[CodeSampleOut]
    templates: list[CodeTemplateOut]


class ChoiceOptionOut(BaseModel):
    """Вариант ответа теста; is_chosen — выбран владельцем."""

    html: str
    is_chosen: bool


class ChoiceOut(BaseModel):
    """Варианты ответа теста из сохранённой попытки."""

    is_multiple: bool
    status: str | None
    options: list[ChoiceOptionOut]


class SubmissionOut(BaseModel):
    """Сохранённое решение владельца."""

    time: str
    status: str
    code: str | None
    highlight: str
    reply: str | None


class NotebookLinkOut(BaseModel):
    """Вложение .ipynb шага."""

    name: str
    view_url: str
    download_url: str


class StepOut(BaseModel):
    """Данные шага для отображения (весь HTML санитизирован)."""

    step_id: int
    course_id: int
    lesson_id: int
    position: int
    type: str
    type_label: str
    lesson_title: str
    url: str
    stepik_url: str
    is_available: bool
    unavailable_reason: str | None
    html: str
    video: VideoOut | None
    code: CodeTaskOut | None
    choice: ChoiceOut | None
    submissions: list[SubmissionOut]
    notebooks: list[NotebookLinkOut]
    passed: bool
    local_passed: bool
    stepik_passed: bool
    note: str
    answer: str
    video_position: float
    prev_url: str | None
    next_url: str | None


class SearchHitOut(BaseModel):
    """Результат поиска: фрагмент текста с <mark> вокруг совпадений и ссылка на шаг."""

    course_id: int
    course_title: str
    lesson_id: int
    lesson_title: str
    step_id: int
    position: int
    snippet: str
    url: str


class ToolRunRequest(BaseModel):
    """Запуск команды со страницы «Команды»."""

    command: str
    values: dict[str, str | bool] = Field(default_factory=dict)
