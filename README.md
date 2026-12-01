# Stepik Backup Manager

## 1. Назначение и возможности

Резервная копия всех доступных вам курсов Stepik через официальный REST API (тексты, задания, изображения, вложения, видео,
субтитры), каталог курсов (`COURSES.md`, `COURSES.html`, `catalog.json`) и локальный учебный сайт на FastAPI, работающий без
интернета. Решения не отправляются, попытки не создаются, DRM и платные ограничения не обходятся. Единственная отправка на
Stepik — отметки просмотра теории командой `push-progress`.
ТЗ — `docs/TASK_stepik_backup.md`, решения и расхождения с API — `docs/DECISIONS.md`.

## 2. Требования

Python 3.11+, Git.

## 3. Установка

```bash
python -m venv .venv
# Windows (PowerShell): .venv\Scripts\Activate.ps1    Linux/macOS: source .venv/bin/activate
pip install -r requirements-dev.txt     # или requirements.txt без инструментов разработки
python tools/install_hooks.py           # pre-commit hook: секреты, ruff, ruff format, mypy
```

## 4. Настройка OAuth2

Приложение на https://stepik.org/oauth2/applications/ (confidential, redirect `http://127.0.0.1:8765/callback`), Client ID и
Secret — в `.env`. `python main.py auth` определяет grant сам: пробный запрос с неверным кодом → `invalid_grant` — вход через
браузер (Authorization Code), `unauthorized_client` — Client Credentials без браузера (так зарегистрировано приложение этого
аккаунта). Явно: `--grant authorization-code|client-credentials`. Токен — `data/token.json` (права 600 на POSIX), обновляется
автоматически.

## 5. Переменные `.env`

Все переменные с комментариями и значениями по умолчанию — в `.env.example` (раздел 2.2 ТЗ):
`STEPIK_CLIENT_ID`, `STEPIK_CLIENT_SECRET`, `STEPIK_REDIRECT_URI` (или `STEPIK_REDIRECT_URIS`), `STEPIK_API_BASE`, `COURSES_DIR`,
`DATA_DIR`, `LOGS_DIR`, `BACKUPS_DIR`, `TOKEN_FILE`, `VIDEO_QUALITY`, `MAX_MEDIA_MB`, `MAX_VIDEO_MB`, `DOWNLOAD_WORKERS`, `API_RPS`,
`HTTP_CONNECT_TIMEOUT`, `HTTP_READ_TIMEOUT`, `HTTP_MAX_RETRIES`, `CONFIRM_DOWNLOAD_GB`, `DISK_RESERVE_GB`, `DOWNLOAD_EXTENSIONS`,
`WEB_HOST`, `WEB_PORT`, `PYODIDE_ENABLED`, `DB_BACKUPS_KEEP`, `LOG_LEVEL`. Неверное значение — сообщение и код выхода 2.

## 6. Команды CLI

```bash
python main.py auth [--grant authorization-code|client-credentials]
python main.py courses [--scope enrolled|teaching|all]
python main.py catalog [--scope ...] [--sort group|id|title|category|progress|access|size|last_sync] [--desc]   # синоним: check
python main.py info --course-id ID
python main.py backup --course-id ID [--course-id ID ...] [опции]
python main.py backup-all [--scope ...] [опции]
python main.py sync [--course-id ID ...] [--show-output] [опции]
python main.py status [--course-id ID ...]
python main.py verify [--course-id ID ...] [--fix] [--rebuild-manifest]
python main.py serve [--host 127.0.0.1] [--port 8000] [--dev]
python main.py export-progress [--out файл]
python main.py import-progress файл
python main.py push-progress [--course-id ID ...] [--dry-run]

python stepik_explorer.py                                   # меню
python stepik_explorer.py my [--scope enrolled|teaching|all]
python stepik_explorer.py search "запрос" [--limit 20]
python stepik_explorer.py info --course-id ID
python stepik_explorer.py plan --course-id ID [--with-lessons [--yes]]
```

`courses`, `my` и каталог делят курсы на группы: «Архив», «Пройдены», «Не начаты», «Прохожу». В плане открытые уроки отмечены
«+». `plan --with-lessons` показывает оценку, а с `--yes` загружает открытые уроки (для курса с полным доступом — весь курс).

Опции загрузки: `--format json|markdown|both`, `--force`, `--retry-unavailable`, `--no-media`, `--no-video`, `--video-only`,
`--video-quality <N>[p]|best|worst`, `--submissions`, `--dry-run`, `--yes`.

Коды выхода: `0` успех; `1` часть объектов с ошибками (см. отчёт `logs/report_*.json`); `2` аргументы или конфигурация;
`3` авторизация; `4` недостаточно места; `5` объём больше `CONFIRM_DOWNLOAD_GB` — нужен `--yes`; `130` прервано.

## 7. Структура архива

```
courses/<course_id>_<slug>/
├── course.json  syllabus.json  README.md  manifest.json
├── lessons/<NNN>_<lesson_id>_<slug>/{lesson.json, lesson.md, steps/step_<NN>_<step_id>.{json,md,progress.json}}
├── history/<step_id>/<update_date>.json      # прежние версии изменённых шагов
├── images/<hash12>_<имя>.<ext>   attachments/<hash12>_<имя>.<ext>
└── videos/<step_id>_<quality>p.mp4, <step_id>_thumb.<ext>, <step_id>_<lang>.<srt|vtt>
```

## 8. Видео

Качество — ближайшее не выше заданного (если все выше — наименьшее), `best`/`worst`; по умолчанию `best`.
Одно видео — один файл: прежнее качество удаляется только после полной загрузки нового. Если Stepik сам убрал высокое качество, лучший файл остаётся. Потоки HLS/DASH не загружаются
(`protected_stream`). Перед загрузкой оценивается объём: размер с сервера (CDN Stepik не поддерживает HEAD — используется GET на
1 байт), иначе оценка по битрейту. Не хватает места с учётом `DISK_RESERVE_GB` — код 4; объём больше `CONFIRM_DOWNLOAD_GB` —
код 5 без `--yes`. Оценка без загрузки: `python main.py backup-all --dry-run`. Лимиты: `MAX_MEDIA_MB`, `MAX_VIDEO_MB`.

## 9. Синхронизация и защита от повторной загрузки

Все шаги курса запрашиваются батчами по 100 и сравниваются по `update_date`; изменённый шаг переписывается (старая версия — в
`history/`), его медиа проверяются по размеру/ETag. Неизменённый курс — ни одного запроса к медиафайлам. Загрузка идёт в `*.part`
с докачкой через `Range`, манифест пишется после каждого файла. Удаляется только заменённое видео
(раздел 8); исчезнувшее из API — `removed_upstream`.
Статусы файлов: `downloaded`, `partial`, `outdated`, `missing`, `corrupted`, `unavailable` (с причиной), `removed_upstream`.
Повреждённый манифест восстанавливается по файлам (`verify --rebuild-manifest` или автоматически). `backup-all` пропускает
полностью актуальные курсы.

## 10. Локальный сайт

`python main.py serve` → http://127.0.0.1:8000. Курсы, оглавление, «Продолжить», шаги с ← →, видео с перемоткой, скоростью и
субтитрами, KaTeX, highlight.js, ноутбуки `.ipynb` (без выполнения кода), «Пройдено», заметки и ответы, поиск, тёмная тема.
С телефона: `python main.py serve --host 0.0.0.0` и `http://<IP-компьютера>:8000`. **Авторизации на сайте нет** — открывайте
доступ только в доверенной сети. Swagger — только с `--dev`.

**Каталог** (`/catalog`): карточки или список, поиск по названию, автору и ID, фильтры и сортировка. Можно выбрать несколько
курсов и перейти к форме скачивания: загрузка начнётся только после запуска команды.

**Команды** (`/tools`): команды по группам с описаниями, выбор курсов по названию, история и последние отчёты. Вывод можно
скопировать или сохранить, текущую команду — остановить. Одновременно выполняется одна команда. Страница открывается только на том же компьютере, по адресу `127.0.0.1` или `localhost`. Остановленная
загрузка продолжится при следующем запуске той же команды.

### Обучение

- **Курсы:** вкладки «Прохожу», «Пройдено», «Избранное», «Хочу пройти» и «Архив», сортировка, оценка, отзыв и срок. Это личные
  отметки: на Stepik они не отправляются.
- **Активность** (`/activity`): календарь, серия дней, цель на день и прогноз окончания курса. Учитываются только шаги, отмеченные
  пройденными на этом сайте.
- **Python в браузере:** в заданиях с шаблоном Python можно запустить код и проверить его на примерах, без интернета. Есть только
  стандартная библиотека, без numpy и pandas. Код изолирован от API сайта, файлов компьютера и интернета. Примеры — не все тесты
  Stepik, поэтому шаг не отмечается сам. Выключить: `PYODIDE_ENABLED=false` в `.env`.
- **Личный сертификат** появляется, когда пройдены все шаги и в курсе нет уроков без шагов. Это не сертификат Stepik.

### Свои курсы и уроки

Курсы, которые вы преподаёте на Stepik, тоже есть в «Преподавании» и отмечены на сайте. Изменить их здесь нельзя, но скачанные
уроки можно скопировать в свой курс. Если курса нет, обновите каталог с категорией «все».

В разделе «Преподавание» (`/teach`) можно создавать курсы, модули и уроки с теорией, видео и заданиями: тест, число, строка,
сопоставление, сортировка, код на Python. Ответы, кроме кода, проверяет сайт. Для них можно задать баллы, число попыток,
подсказку и пояснение. Код проверяется на примерах в браузере. Текст шага можно посмотреть до сохранения. Раздел открывается только на том же компьютере, как и «Команды», а проходить уроки можно и с телефона. Готовый урок можно:

- **загрузить из файла** `.md`, `.txt`, `.html` или `.ipynb`: заголовок `#` станет названием урока, каждый `##` — новым шагом
  (файл `.html` — один шаг). Код не выполняется; картинки добавьте потом в редакторе шага;
- **скопировать из другого курса**. Картинки и видео останутся в исходном курсе, поэтому не удаляйте его папку.

Свои курсы хранятся в `data/my_courses/`, не попадают в Git и не отправляются на Stepik. `export-progress` сохраняет
прогресс и заметки, но не сами уроки. Кнопка ✕ убирает элемент из курса, его
файлы остаются на диске.

**Копии своих уроков** создаются сами: при запуске сайта и после правок, но не чаще раза в 30 минут. Тексты и задания — в
`backups/my_courses_<дата и время>.zip` (хранятся `DB_BACKUPS_KEEP` последних), картинки и видео — в `backups/my_courses_media/`.
Как восстановить:

1. Остановите сайт. Если папка `data/my_courses` есть, переименуйте её, чтобы ничего не потерять.
2. Скопируйте `backups/my_courses_media` как `data/my_courses`. Если этой папки нет, создайте пустую `data/my_courses`.
3. Распакуйте нужный архив в `data/my_courses` и запустите сайт.

Если диск сломается, пропадут и уроки, и копии, поэтому иногда копируйте папку `backups/` на другой диск. У скопированного урока
картинки и видео остаются в исходном курсе, в эту копию они не входят.

## 11. Резервная копия прогресса и заметок

`serve` при запуске копирует `data/learning.db` в `backups/` (хранятся `DB_BACKUPS_KEEP`). `export-progress` / `import-progress` —
JSON с объединением записей по `updated_at`.

`push-progress` отправляет на Stepik отметки просмотра (`POST /api/views`) для теории и видео с отметкой «Пройдено» на сайте.
Сначала проверьте список: `python main.py push-progress --dry-run`. Отменить отправку нельзя. Задания не отправляются: команда
выводит ссылки на них.

## 12. Синхронизация по расписанию

Без терминала `sync` пишет результат только в лог и отчёт (с `--show-output` — ещё и в stdout). Linux/macOS (`crontab -e`):
`30 3 * * * cd <папка проекта> && .venv/bin/python main.py sync`.
Windows: Планировщик задач → «Создать простую задачу» → ежедневно → программа `.venv\Scripts\python.exe`, аргументы
`main.py sync`, рабочая папка — папка проекта.

## 13. Git

В репозитории только код, тесты (синтетические фикстуры), статика и документация. Курсы, каталог, `data/`, `logs/`, `backups/`,
`.env` и токен — в `.gitignore`: это авторский контент, гигабайты видео и секреты. Pre-commit hook отклоняет коммит с ними.
Перед записью программа проверяет, что папки архива игнорируются (`git check-ignore`). Если файл курса попал в индекс:
`git rm -r --cached <путь>` (с диска не удаляется); `python main.py status` подскажет.

## 14. Зависимости

`requests` — HTTP; `python-dotenv` — `.env`; `fastapi`, `uvicorn`, `jinja2` — сайт; `nh3` — санитизация HTML; `markdownify` —
HTML → Markdown; `markdown-it-py` — Markdown-ячейки ноутбуков; `tqdm` — прогресс-бар; `beautifulsoup4` — разбор ссылок в HTML
(ставится вместе с markdownify, см. DECISIONS). Разработка: `pytest`, `httpx`, `ruff`, `mypy`, `types-requests`.

## 15. Ограничения API

Варианты ответов тестов есть только в ваших существующих попытках (новые не создаются); эталонные ответы видны только автору;
закрытые шаги (`block: null`) сохраняются с пометкой «недоступно»; потоковое видео не загружается; `/api/attachments` на
проверенных курсах пуст — файлы берутся из ссылок в шагах; YouTube и веб-страницы остаются ссылками.

## 16. Типичные ошибки

| Ошибка | Что делать |
|---|---|
| `401` / «Выполните python main.py auth» | `python main.py auth` |
| `unauthorized_client` | запустить `auth` без `--grant` |
| `403` у курса или файла | нет доступа (платный/закрытый контент); остальное сохраняется |
| код 4 «Недостаточно места» | освободить место, понизить `--video-quality`, `--no-video` |
| прерванная загрузка | запустить ту же команду снова — `.part` докачается |
| повреждённый манифест | `python main.py verify --rebuild-manifest` |
| порт занят | `python main.py serve --port 8001` |
