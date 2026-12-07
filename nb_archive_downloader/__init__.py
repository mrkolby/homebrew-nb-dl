"""Shared core, CLI, and MCP helpers for the nb archive downloader plugin."""

from .core import (
    DEFAULT_DPI,
    DEFAULT_OCR_LANG,
    DEFAULT_RETRIES,
    DEFAULT_TIMEOUT,
    DownloadPlan,
    DownloadRequest,
    DownloadResult,
    PageImage,
    ResolvedItem,
    build_download_plan,
    describe_selected_pages,
    download_from_plan,
    resolve_item,
)

__all__ = [
    "DEFAULT_DPI",
    "DEFAULT_OCR_LANG",
    "DEFAULT_RETRIES",
    "DEFAULT_TIMEOUT",
    "DownloadPlan",
    "DownloadRequest",
    "DownloadResult",
    "PageImage",
    "ResolvedItem",
    "build_download_plan",
    "describe_selected_pages",
    "download_from_plan",
    "resolve_item",
]
