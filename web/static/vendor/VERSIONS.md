# Фронтенд-библиотеки сайта

Скачаны один раз при разработке и хранятся в репозитории (раздел 9.4 ТЗ). CDN, npm и сборщики сайтом не используются.

| Библиотека | Версия | Источник | Лицензия | Файлы |
|---|---|---|---|---|
| highlight.js | 11.10.0 | npm `@highlightjs/cdn-assets` | BSD-3-Clause (`highlight/LICENSE`) | `highlight/highlight.min.js`, `highlight/github.min.css`, `highlight/github-dark.min.css` |
| KaTeX | 0.16.11 | npm `katex` | MIT (`katex/LICENSE`) | `katex/katex.min.js`, `katex/katex.min.css`, `katex/contrib/auto-render.min.js`, `katex/fonts/*.woff2` (только woff2) |
| Pyodide (Python 3.14.2) | 314.0.8 | npm `pyodide`, SHA-512 архива совпал с npm | MPL-2.0, исходный код и лицензия: https://github.com/pyodide/pyodide | `pyodide/pyodide.mjs`, `pyodide/pyodide.asm.mjs`, `pyodide/pyodide.asm.wasm`, `pyodide/python_stdlib.zip`, `pyodide/pyodide-lock.json` (файлы не изменены) |

## Значок Stepik (`web/static/img/`)

- `stepik-favicon.ico` — https://stepik.org/favicon.ico, `stepik-logo.svg` — https://stepik.org/static/frontend/topbar_logo.svg.
- `stepik-icon-light.svg` и `stepik-icon-dark.svg` — знак из `stepik-logo.svg` для светлой и тёмной темы.
- Товарный знак Stepik; используется только в локальном личном сайте для обозначения источника материалов.
