"""Безопасный HTML шагов для сайта: локальные ссылки на медиа и санитизация nh3 (раздел 9.4 ТЗ)."""

import nh3
from bs4 import BeautifulSoup, Tag

from web.archive import CourseArchive, build_media_url, is_linkable_url, is_own_id, resolve_stepik_url

ALLOWED_TAGS = frozenset(
    [
        'a', 'abbr', 'b', 'blockquote', 'br', 'caption', 'code', 'col', 'colgroup', 'dd', 'del', 'details', 'div',
        'dl', 'dt', 'em', 'figcaption', 'figure', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'hr', 'i', 'img', 'ins', 'kbd',
        'li', 'mark', 'ol', 'p', 'pre', 'q', 's', 'samp', 'small', 'span', 'strike', 'strong', 'sub', 'summary',
        'sup', 'table', 'tbody', 'td', 'tfoot', 'th', 'thead', 'tr', 'u', 'ul', 'var',
    ],
)  # fmt: skip
ALLOWED_ATTRIBUTES = {
    '*': {'class', 'title', 'lang', 'dir', 'style'},
    'a': {'href'},
    'img': {'src', 'alt', 'width', 'height'},
    'td': {'colspan', 'rowspan', 'align'},
    'th': {'colspan', 'rowspan', 'align', 'scope'},
    'ol': {'start', 'type'},
}
# Из style остаются только эти свойства: выравнивание и обтекание картинок, как на Stepik
ALLOWED_STYLES = frozenset(['float', 'text-align'])
ALLOWED_URL_SCHEMES = frozenset(['http', 'https', 'mailto', 'data'])
# Содержимое этих тегов удаляется целиком, а не только сам тег
REMOVED_CONTENT_TAGS = frozenset(['script', 'style'])
EMBED_TAGS = ['iframe', 'embed', 'object']
LINK_ATTRIBUTES = (('img', 'src'), ('a', 'href'), ('source', 'src'))
NOTEBOOK_SUFFIX = '.ipynb'
NOTEBOOK_KIND = 'attachment'
PDF_SUFFIX = '.pdf'
SITE_MEDIA_PREFIX = '/media/'


def sanitize_html(html: str) -> str:
    """Очищает HTML по белому списку: без script, on*-атрибутов и javascript: ссылок."""
    return nh3.clean(
        html,
        tags=set(ALLOWED_TAGS),
        clean_content_tags=set(REMOVED_CONTENT_TAGS),
        attributes={tag: set(names) for tag, names in ALLOWED_ATTRIBUTES.items()},
        url_schemes=set(ALLOWED_URL_SCHEMES),
        filter_style_properties=set(ALLOWED_STYLES),
        link_rel='noopener noreferrer',
        strip_comments=True,
    )


def render_step_html(html: str | None, course: CourseArchive) -> str:
    """HTML текста шага: ссылки на загруженные файлы — локальные, встраивания — ссылками, всё санитизировано."""
    if not html:
        return ''
    soup = BeautifulSoup(html, 'html.parser')
    _replace_embeds(soup)
    _rewrite_media_links(soup, course)
    return sanitize_html(str(soup))


def find_notebook_links(html: str | None, course: CourseArchive) -> list[dict[str, str]]:
    """Загруженные .ipynb-вложения, на которые ссылается текст шага: имя, просмотр, скачивание."""
    if not html:
        return []
    notebooks: dict[str, dict[str, str]] = {}
    for node in BeautifulSoup(html, 'html.parser').find_all('a'):
        relative_path = _find_notebook_path(_get_attribute(node, 'href'), course)
        if relative_path is None or relative_path in notebooks:
            continue
        file_name = relative_path.rsplit('/', 1)[-1]
        notebooks[relative_path] = {
            'name': node.get_text(' ', strip=True) or file_name,
            'view_url': f'/course/{course.course_id}/notebook/{relative_path}',
            'download_url': f'/media/{course.course_id}/{relative_path}',
        }
    return list(notebooks.values())


def find_pdf_links(html: str | None, course: CourseArchive) -> list[dict[str, str]]:
    """PDF своего курса, на которые ссылается текст шага: имя и адрес для просмотра на странице."""
    if not html or not is_own_id(course.course_id):
        return []
    # только файлы этого курса: чужие адреса на страницу не встраиваются
    prefix = f'{SITE_MEDIA_PREFIX}{course.course_id}/attachments/'
    names: dict[str, str] = {}
    for node in BeautifulSoup(html, 'html.parser').find_all('a'):
        url = _get_attribute(node, 'href')
        if url.startswith(prefix) and url.lower().endswith(PDF_SUFFIX):
            names.setdefault(url, node.get_text(' ', strip=True) or url.rsplit('/', 1)[-1])
    return [{'name': name, 'url': url} for url, name in names.items()]


def is_notebook_file(course: CourseArchive, relative_path: str) -> bool:
    """True, если файл курса — загруженное вложение .ipynb (по записи манифеста)."""
    record = course.manifest.get('files', {}).get(relative_path) or {}
    is_attachment = record.get('kind') == NOTEBOOK_KIND
    return is_attachment and relative_path.lower().endswith(NOTEBOOK_SUFFIX)


def _replace_embeds(soup: BeautifulSoup) -> None:
    """Заменяет iframe/embed/object ссылками: внешние встраивания сайт не загружает (работа офлайн)."""
    for frame in soup.find_all(EMBED_TAGS):
        source = _get_attribute(frame, 'src') or _get_attribute(frame, 'data')
        paragraph = soup.new_tag('p')
        link = soup.new_tag('a', href=source or '#')
        link.string = f'Внешний материал: {source}' if source else 'Внешний материал'
        paragraph.append(link)
        frame.replace_with(paragraph)


def _rewrite_media_links(soup: BeautifulSoup, course: CourseArchive) -> None:
    """Ссылки на загруженные файлы ведут на /media/...; остальные остаются исходными (абсолютными)."""
    for tag_name, attribute in LINK_ATTRIBUTES:
        for node in soup.find_all(tag_name):
            value = _get_attribute(node, attribute)
            if not value or not is_linkable_url(value):
                continue
            # в своих уроках файлы уже записаны адресами сайта; у Stepik адрес /media/ ведёт на stepik.org
            is_site_media = is_own_id(course.course_id) and value.startswith(SITE_MEDIA_PREFIX)
            if is_site_media:
                continue
            local_url = build_media_url(course, value)
            node[attribute] = local_url or resolve_stepik_url(value)


def _find_notebook_path(href: str, course: CourseArchive) -> str | None:
    """Путь загруженного .ipynb-вложения для ссылки или None."""
    if not href or not is_linkable_url(href):
        return None
    local_url = build_media_url(course, href)
    if local_url is None:
        return None
    relative_path = local_url.removeprefix(f'/media/{course.course_id}/')
    return relative_path if is_notebook_file(course, relative_path) else None


def _get_attribute(node: Tag, name: str) -> str:
    """Значение атрибута тега строкой (BeautifulSoup может вернуть список)."""
    value = node.get(name)
    if isinstance(value, list):
        return ' '.join(value)
    return str(value or '')
