"""Опции загрузки, заданные в CLI (раздел 13.2 ТЗ)."""

from dataclasses import dataclass
from typing import Any


@dataclass
class BackupOptions:
    """Опции команд backup, backup-all и sync."""

    format: str = 'both'
    is_forced: bool = False
    retry_unavailable: bool = False
    media: bool = True
    video: bool = True
    video_only: bool = False
    video_quality: str = '720'
    submissions: bool = False

    @property
    def wants_images(self) -> bool:
        """Загружать изображения и вложения."""
        return self.media and not self.video_only

    @property
    def wants_video(self) -> bool:
        """Загружать видео, превью и субтитры."""
        return self.media and (self.video or self.video_only)

    @property
    def wants_markdown(self) -> bool:
        """Создавать Markdown и README курса."""
        return self.format in ('markdown', 'both')

    @property
    def manifest_options(self) -> dict[str, Any]:
        """Опции, которые хранятся в манифесте и сравниваются при пропуске курса (раздел 10.7)."""
        return {
            'video_quality': self.video_quality,
            'media': self.media,
            'video': self.wants_video,
            'video_only': self.video_only,
            'submissions': self.submissions,
            'format': self.format,
        }
