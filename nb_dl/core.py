"""Page selection and export for nb-dl."""

from __future__ import annotations

import html
import http.client
import json
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable, TypeVar


ITEM_API_TEMPLATE = "https://api.nb.no/catalog/v1/items/{item_id}"
DEFAULT_TIMEOUT = 60
DEFAULT_DPI = 300.0
DEFAULT_RETRIES = 3
DEFAULT_OCR_LANG = "nor"
USER_AGENT = "nb-dl (+https://github.com/mrkolby/homebrew-nb-dl)"
RETRYABLE_STATUS_CODES = {408, 429, 500, 502, 503, 504}
MAX_RETRY_DELAY = 60
NETWORK_ERRORS = (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException)
T = TypeVar("T")
TEXT_FRAGMENT_LIMIT = 1000

ITEM_ID_RE = re.compile(r"[0-9a-f]{32}", re.IGNORECASE)
URN_RE = re.compile(r"URN:NBN:no-[a-z0-9._:-]+", re.IGNORECASE)
SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
JPEG_SOF_MARKERS = {
    0xC0,
    0xC1,
    0xC2,
    0xC3,
    0xC5,
    0xC6,
    0xC7,
    0xC9,
    0xCA,
    0xCB,
    0xCD,
    0xCE,
    0xCF,
}
JPEG_RESTART_MARKERS = set(range(0xD0, 0xD8))
ProgressCallback = Callable[[str, dict[str, Any]], None]


class ImageAccessError(RuntimeError):
    """An nb.no image or tile request returned HTTP 401 or 403."""


class OutputExists(FileExistsError):
    """The requested output was skipped because it already exists."""


class ImageCandidateError(RuntimeError):
    """An image candidate is missing or does not contain a complete JPEG."""


@dataclass(frozen=True)
class TileInfo:
    service_id: str
    width: int
    height: int
    tile_width: int
    tile_height: int


@dataclass(frozen=True)
class TileImage:
    x: int
    y: int
    width: int
    height: int
    path: Path


@dataclass(frozen=True)
class TileDownloadResult:
    tiles: list[TileImage]
    reused_tiles: int
    downloaded_tiles: int


@dataclass(frozen=True)
class PageImage:
    index: int
    label: str
    image_urls: list[str]
    width: int | None
    height: int | None
    physical_scale_inches: float | None
    tile_info: TileInfo | None = None
    page_id: str | None = None
    alto_url: str | None = None

    @property
    def reader_page(self) -> int:
        return self.index - 1


@dataclass(frozen=True)
class ResolvedItem:
    item_id: str
    title: str
    manifest_url: str
    access: dict[str, Any]
    pages: list[PageImage]

    @property
    def viewability(self) -> str:
        value = self.access.get("viewability")
        return str(value) if value else "unknown"

    @property
    def access_allowed_from(self) -> str | None:
        value = self.access.get("accessAllowedFrom")
        return str(value) if value else None


@dataclass(frozen=True)
class DownloadRequest:
    item: str
    output: Path | None = None
    output_format: str = "pdf"
    image_dir: Path | None = None
    start_page: int = 1
    end_page: int | None = None
    max_pages: int | None = None
    pages_spec: str | None = None
    quality: str = "highest"
    timeout: int = DEFAULT_TIMEOUT
    pdf_dpi: float = DEFAULT_DPI
    keep_images: bool = False
    resume: bool = False
    retries: int = DEFAULT_RETRIES
    ocr_lang: str = DEFAULT_OCR_LANG
    nb_cookie: str | None = None
    working_directory: Path | None = None
    cache_dir: Path | None = None
    use_cache: bool = False
    log_file: Path | None = None
    downloads_dir: Path | None = None
    no_overwrites: bool = False


@dataclass(frozen=True)
class DownloadPlan:
    request: DownloadRequest
    resolved: ResolvedItem
    selected_pages: list[PageImage]
    output_target: Path
    search_notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class DownloadResult:
    plan: DownloadPlan
    output_target: Path
    image_dir: Path | None
    cache_dir: Path | None
    log_file: Path | None
    downloads_target: Path | None
    reused_pages: int
    downloaded_pages: int
    reused_tiles: int
    downloaded_tiles: int
    tile_fallback_failed_pages: list[int]
    unavailable_ocr_pages: dict[int, str] = field(default_factory=dict)


def resolve_item(
    raw_item: str, timeout: int, quality: str, *, include_text_only: bool = False, retries: int = DEFAULT_RETRIES,
) -> ResolvedItem:
    item_id = extract_item_id(raw_item)
    if not item_id:
        raise ValueError("Open an item on nb.no and copy its reader URL, or supply its URN or 32-character item ID.")

    item = fetch_json(
        ITEM_API_TEMPLATE.format(item_id=urllib.parse.quote(item_id, safe=":")), timeout=timeout, retries=retries,
    )
    manifest_url = item.get("_links", {}).get("presentation", {}).get("href")
    if not manifest_url:
        raise RuntimeError("Item metadata does not expose a presentation manifest.")

    manifest = fetch_json(manifest_url, timeout=timeout, retries=retries)
    pages = extract_pages(manifest, quality=quality, include_text_only=include_text_only)
    if not pages:
        if include_text_only:
            raise RuntimeError("The manifest lists no pages with an image or NB OCR.")
        raise RuntimeError("Manifest does not expose any page images.")

    metadata = item.get("metadata", {})
    canonical_id = (metadata.get("identifiers") or {}).get("sesamId")
    if isinstance(canonical_id, str) and ITEM_ID_RE.fullmatch(canonical_id):
        item_id = canonical_id.lower()
    return ResolvedItem(
        item_id=item_id,
        title=str(metadata.get("title") or item_id),
        manifest_url=str(manifest_url),
        access=item.get("accessInfo", {}) or {},
        pages=pages,
    )


def build_download_plan(request: DownloadRequest, *, match_search_text: bool = False) -> DownloadPlan:
    resolved = resolve_item(
        request.item, timeout=request.timeout, quality=request.quality,
        include_text_only=request.output_format == "nb-ocr", retries=request.retries,
    )
    search_text = None
    search_notes: tuple[str, ...] = ()
    if match_search_text and request.pages_spec is None and request.start_page == 1 and request.end_page is None:
        search_text = extract_search_text(request.item)
    if search_text is not None:
        matches, search_notes = search_reader_pages(
            resolved, search_text, timeout=request.timeout, retries=request.retries,
        )
        selected_pages = matches[:request.max_pages]
    else:
        selected_pages = select_pages_for_request(
            resolved.pages,
            raw_item=request.item,
            pages_spec=request.pages_spec,
            start_page=request.start_page,
            end_page=request.end_page,
            max_pages=request.max_pages,
        )
    if not selected_pages:
        raise ValueError("No downloadable pages match the selection. Use --list-pages to see available pages.")

    output_target = default_output_path(
        title=resolved.title,
        item_id=resolved.item_id,
        output_format=request.output_format,
        requested=request.output,
        working_directory=request.working_directory,
        selected_pages=selected_pages,
    )
    return DownloadPlan(
        request=request,
        resolved=resolved,
        selected_pages=selected_pages,
        output_target=output_target,
        search_notes=search_notes,
    )


def extract_search_text(raw_value: str) -> str | None:
    query = parse_item_reference(raw_value).query
    values = {value.strip() for value in urllib.parse.parse_qs(query).get("searchText", []) if value.strip()}
    if len(values) > 1:
        raise ValueError("The link contains different searchText values. Keep one search term or specify reader pages.")
    return next(iter(values), None)


def search_reader_pages(
    item: ResolvedItem, search_text: str, timeout: int, *, retries: int = DEFAULT_RETRIES,
) -> tuple[list[PageImage], tuple[str, ...]]:
    identifier = urllib.parse.quote(item.item_id, safe=":")
    query = urllib.parse.urlencode({"q": search_text, "fragments": TEXT_FRAGMENT_LIMIT, "fragSize": 20})
    url = ITEM_API_TEMPLATE.format(item_id=identifier) + f"/contentfragments?{query}"
    try:
        fragments = fetch_json(url, timeout=timeout, retries=retries).get("contentFragments", [])
    except urllib.error.HTTPError as error:
        error.close()
        raise RuntimeError(f"NB text search returned HTTP {error.code}. No pages were downloaded.") from error
    if not isinstance(fragments, list):
        raise RuntimeError("NB returned an unexpected text search response. No pages were downloaded.")
    if not fragments:
        raise ValueError("NB returned no OCR matches. Check the search in the NB reader or specify reader pages.")

    page_ids = {
        urllib.parse.unquote(hit["pageid"])
        for hit in fragments
        if isinstance(hit, dict) and isinstance(hit.get("pageid"), str) and hit["pageid"]
    }
    matches = [page for page in item.pages if page.page_id in page_ids]
    if not matches:
        raise ValueError("NB returned OCR matches, but none could be mapped to downloadable reader pages.")

    notes = [f"NB text search matched {len(matches)} downloadable reader page(s)."]
    unavailable = page_ids.difference(page.page_id for page in matches)
    if unavailable:
        notes.append(f"NB reported {len(unavailable)} matching page(s) without a downloadable image in the manifest.")
    if len(fragments) >= TEXT_FRAGMENT_LIMIT:
        notes.append(f"NB reached the {TEXT_FRAGMENT_LIMIT}-fragment query limit. Additional matching pages may exist.")
    return matches, tuple(notes)


def download_from_plan(
    plan: DownloadPlan,
    progress: ProgressCallback | None = None,
    *,
    raise_on_tile_access_error: bool = False,
) -> DownloadResult:
    request = plan.request
    final_path = request.image_dir if request.output_format == "images" and request.image_dir else plan.output_target
    if request.no_overwrites and (final_path.exists() or final_path.is_symlink()):
        raise OutputExists(final_path)
    if request.output_format == "nb-ocr":
        return download_nb_ocr(plan, progress)
    referer = source_url_for_plan(plan)
    temp_dir: tempfile.TemporaryDirectory[str] | None = None
    image_dir = request.image_dir
    cache_dir = cache_dir_for_plan(plan) if request.use_cache else None
    log_file = log_file_for_plan(plan)
    if image_dir is None:
        if request.output_format == "images":
            image_dir = plan.output_target
        elif cache_dir is not None:
            image_dir = cache_dir / "pages"
        elif request.keep_images:
            image_dir = Path(tempfile.mkdtemp(prefix=f"nb-dl-{plan.resolved.item_id}-"))
        else:
            temp_dir = tempfile.TemporaryDirectory(prefix=f"nb-dl-{plan.resolved.item_id}-")
            image_dir = Path(temp_dir.name)
    claim_image_dir = request.no_overwrites and request.output_format == "images"
    if not claim_image_dir:
        image_dir.mkdir(parents=True, exist_ok=True)

    reused_pages = 0
    downloaded_pages = 0
    reused_tiles = 0
    downloaded_tiles = 0
    image_paths: list[Path] = []
    tiled_pages: dict[int, list[TileImage]] = {}
    tile_fallback_failed_pages: list[int] = []
    append_json_log(
        log_file,
        "download_start",
        {
            "item_id": plan.resolved.item_id,
            "source_url": source_url_for_plan(plan),
            "output_format": request.output_format,
            "quality": request.quality,
            "selected_reader_pages": [page.reader_page for page in plan.selected_pages],
            "output_target": str(plan.output_target),
            "image_dir": str(image_dir),
            "cache_dir": str(cache_dir) if cache_dir else None,
        },
    )
    emit_progress(
        progress,
        "download_start",
        {
            "item_id": plan.resolved.item_id,
            "title": plan.resolved.title,
            "total_pages": len(plan.selected_pages),
            "output_format": request.output_format,
            "output_target": str(plan.output_target),
        },
    )
    created_image_dir = False
    image_download_complete = False
    try:
        if claim_image_dir:
            try:
                image_dir.mkdir(parents=True)
            except FileExistsError as error:
                raise OutputExists(image_dir) from error
            created_image_dir = True
        for ordinal, page in enumerate(plan.selected_pages, start=1):
            filename = f"{page.index:04d}-{slugify(page.label) or 'page'}.jpg"
            target = image_dir / filename
            emit_progress(
                progress,
                "page_start",
                {
                    "current": ordinal,
                    "total": len(plan.selected_pages),
                    **page_log_payload(page, target),
                },
            )
            reused = download_page_image(
                page,
                target,
                timeout=request.timeout,
                retries=max(0, request.retries),
                resume=request.resume or request.use_cache,
                nb_cookie=request.nb_cookie,
                referer=referer,
            )
            if reused:
                reused_pages += 1
                append_json_log(
                    log_file,
                    "page_reused",
                    page_log_payload(page, target),
                )
                emit_progress(
                    progress,
                    "page_reused",
                    {
                        "current": ordinal,
                        "total": len(plan.selected_pages),
                        **page_log_payload(page, target),
                    },
                )
            else:
                downloaded_pages += 1
                append_json_log(
                    log_file,
                    "page_downloaded",
                    page_log_payload(page, target),
                )
                emit_progress(
                    progress,
                    "page_downloaded",
                    {
                        "current": ordinal,
                        "total": len(plan.selected_pages),
                        **page_log_payload(page, target),
                    },
                )
            image_paths.append(target)

        if request.output_format == "pdf":
            if request.quality == "highest":
                for ordinal, (image_path, page) in enumerate(zip(image_paths, plan.selected_pages), start=1):
                    if should_try_tiled_pdf(page, image_path):
                        tile_basename = f"{page.index:04d}-{slugify(page.label) or 'page'}-tiles"
                        tile_dir = (
                            cache_dir / "tiles" / tile_basename
                            if cache_dir is not None
                            else image_dir / tile_basename
                        )
                        emit_progress(
                            progress,
                            "tiles_start",
                            {
                                "current": ordinal,
                                "total": len(plan.selected_pages),
                                **page_log_payload(page, tile_dir),
                            },
                        )
                        try:
                            tile_result = download_page_tiles(
                                page,
                                tile_dir,
                                timeout=request.timeout,
                                retries=max(0, request.retries),
                                resume=request.resume or request.use_cache,
                                nb_cookie=request.nb_cookie,
                                referer=referer,
                                progress=progress,
                            )
                            tiled_pages[page.index] = tile_result.tiles
                            reused_tiles += tile_result.reused_tiles
                            downloaded_tiles += tile_result.downloaded_tiles
                            append_json_log(
                                log_file,
                                "tiles_ready",
                                {
                                    **page_log_payload(page, tile_dir),
                                    "reused_tiles": tile_result.reused_tiles,
                                    "downloaded_tiles": tile_result.downloaded_tiles,
                                    "total_tiles": len(tile_result.tiles),
                                },
                            )
                            emit_progress(
                                progress,
                                "tiles_ready",
                                {
                                    "current": ordinal,
                                    "total": len(plan.selected_pages),
                                    "reused_tiles": tile_result.reused_tiles,
                                    "downloaded_tiles": tile_result.downloaded_tiles,
                                    "total_tiles": len(tile_result.tiles),
                                    **page_log_payload(page, tile_dir),
                                },
                            )
                        except RuntimeError as error:
                            if raise_on_tile_access_error and isinstance(error, ImageAccessError):
                                raise
                            tiled_pages.pop(page.index, None)
                            tile_fallback_failed_pages.append(page.reader_page)
                            append_json_log(
                                log_file,
                                "tile_fallback_failed",
                                page_log_payload(page, tile_dir),
                            )
                            emit_progress(
                                progress,
                                "tile_fallback_failed",
                                {
                                    "current": ordinal,
                                    "total": len(plan.selected_pages),
                                    **page_log_payload(page, tile_dir),
                                },
                            )
            emit_progress(
                progress,
                "output_start",
                {"output_format": request.output_format, "output_target": str(plan.output_target)},
            )
            with output_file_path(plan.output_target, no_overwrites=request.no_overwrites) as output_path:
                write_pdf(
                    image_paths,
                    plan.selected_pages,
                    output_path,
                    fallback_dpi=request.pdf_dpi,
                    tiled_pages=tiled_pages,
                    metadata=pdf_metadata_for_plan(plan),
                )
        elif request.output_format == "cbz":
            emit_progress(
                progress,
                "output_start",
                {"output_format": request.output_format, "output_target": str(plan.output_target)},
            )
            with output_file_path(plan.output_target, no_overwrites=request.no_overwrites) as output_path:
                write_cbz(image_paths, output_path)
        elif request.output_format == "markdown":
            emit_progress(
                progress,
                "output_start",
                {"output_format": request.output_format, "output_target": str(plan.output_target)},
            )
            with output_file_path(plan.output_target, no_overwrites=request.no_overwrites) as output_path:
                write_markdown(
                    image_paths,
                    plan.selected_pages,
                    output_path,
                    title=plan.resolved.title,
                    item_id=plan.resolved.item_id,
                    source_item=source_url_for_plan(plan),
                    manifest_url=plan.resolved.manifest_url,
                    viewability=plan.resolved.viewability,
                    access_allowed_from=plan.resolved.access_allowed_from,
                    ocr_lang=plan.request.ocr_lang,
                )

        image_download_complete = True
        append_json_log(
            log_file,
            "output_written",
            {
                "output_target": str(plan.output_target),
                "output_format": request.output_format,
            },
        )
        emit_progress(
            progress,
            "output_written",
            {"output_format": request.output_format, "output_target": str(plan.output_target)},
        )
        downloads_target = mirror_output_to_downloads(final_path, request.downloads_dir, no_overwrites=request.no_overwrites)
        if downloads_target is not None:
            append_json_log(
                log_file,
                "output_mirrored",
                {
                    "output_target": str(plan.output_target),
                    "downloads_target": str(downloads_target),
                },
            )
            emit_progress(
                progress,
                "output_mirrored",
                {
                    "output_target": str(plan.output_target),
                    "downloads_target": str(downloads_target),
                },
            )

        kept_image_dir = image_dir if (
            request.output_format == "images"
            or request.keep_images
            or request.image_dir is not None
            or cache_dir is not None
        ) else None
        result = DownloadResult(
            plan=plan,
            output_target=plan.output_target,
            image_dir=kept_image_dir,
            cache_dir=cache_dir,
            log_file=log_file,
            downloads_target=downloads_target,
            reused_pages=reused_pages,
            downloaded_pages=downloaded_pages,
            reused_tiles=reused_tiles,
            downloaded_tiles=downloaded_tiles,
            tile_fallback_failed_pages=tile_fallback_failed_pages,
        )
        append_json_log(
            log_file,
            "download_complete",
            {
                "reused_pages": reused_pages,
                "downloaded_pages": downloaded_pages,
                "reused_tiles": reused_tiles,
                "downloaded_tiles": downloaded_tiles,
                "tile_fallback_failed_pages": tile_fallback_failed_pages,
            },
        )
        emit_progress(
            progress,
            "download_complete",
            {
                "reused_pages": reused_pages,
                "downloaded_pages": downloaded_pages,
                "reused_tiles": reused_tiles,
                "downloaded_tiles": downloaded_tiles,
                "tile_fallback_failed_pages": tile_fallback_failed_pages,
            },
        )
        return result
    except Exception as error:
        append_json_log(
            log_file,
            "download_error",
            {
                "error": str(error),
                "error_type": type(error).__name__,
            },
        )
        emit_progress(
            progress,
            "download_error",
            {"error": str(error), "error_type": type(error).__name__},
        )
        raise
    finally:
        if created_image_dir and not image_download_complete:
            shutil.rmtree(image_dir)
        if temp_dir:
            temp_dir.cleanup()


def cache_dir_for_plan(plan: DownloadPlan) -> Path | None:
    if plan.request.cache_dir is None:
        return None
    return plan.request.cache_dir / plan.resolved.item_id


@contextmanager
def output_file_path(target: Path, *, no_overwrites: bool):
    if not no_overwrites:
        yield target
        return

    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".nb-dl-", dir=target.parent) as directory:
        staged = Path(directory) / target.name
        yield staged
        publish_output_file(staged, target, no_overwrites=True)


def publish_output_file(staged: Path, target: Path, *, no_overwrites: bool) -> None:
    if not no_overwrites:
        staged.replace(target)
        return
    try:
        target.hardlink_to(staged)
    except FileExistsError as error:
        raise OutputExists(target) from error


def download_nb_ocr(plan: DownloadPlan, progress: ProgressCallback | None) -> DownloadResult:
    target = plan.output_target
    log_file = log_file_for_plan(plan)
    unavailable: dict[int, str] = {}
    downloaded = 0
    source = source_url_for_plan(plan)
    append_json_log(log_file, "ocr_start", {
        "source_url": source,
        "selected_reader_pages": [page.reader_page for page in plan.selected_pages],
        "output_target": str(target),
    })
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".nb-ocr-", dir=target.parent) as staging_dir:
        staged = Path(staging_dir) / target.name
        with staged.open("w", encoding="utf-8") as output:
            output.write(f"{plan.resolved.title}\nSource: {source}\n")
            for current, page in enumerate(plan.selected_pages, 1):
                page_info = {"current": current, "total": len(plan.selected_pages), "reader_page": page.reader_page}
                emit_progress(progress, "ocr_page_start", page_info)
                text, reason = fetch_page_ocr(
                    page.alto_url, timeout=plan.request.timeout, retries=plan.request.retries,
                )
                if reason is not None:
                    unavailable[page.reader_page] = reason
                    append_json_log(log_file, "ocr_page_unavailable", {**page_info, "reason": reason})
                    continue
                output.write(f"\n--- Reader page {page.reader_page} (label {page.label}) ---\n\n{text}\n")
                downloaded += 1
        if not downloaded:
            reasons = "; ".join(dict.fromkeys(unavailable.values()))
            message = f"NB OCR is unavailable for the selected pages ({reasons})."
            append_json_log(log_file, "download_error", {"error": message})
            raise RuntimeError(message)
        publish_output_file(staged, target, no_overwrites=plan.request.no_overwrites)
    downloads_target = mirror_output_to_downloads(target, plan.request.downloads_dir, no_overwrites=plan.request.no_overwrites)
    append_json_log(log_file, "ocr_complete", {
        "output_target": str(target),
        "downloaded_pages": downloaded,
        "unavailable_reader_pages": unavailable,
    })
    return DownloadResult(
        plan=plan, output_target=target, image_dir=None, cache_dir=None, log_file=log_file,
        downloads_target=downloads_target, reused_pages=0, downloaded_pages=downloaded,
        reused_tiles=0, downloaded_tiles=0, tile_fallback_failed_pages=[], unavailable_ocr_pages=unavailable,
    )


def fetch_page_ocr(url: str | None, timeout: int, *, retries: int = DEFAULT_RETRIES) -> tuple[str, str | None]:
    if url is None:
        return "", "no ALTO link in the manifest"
    request = urllib.request.Request(url, headers=request_headers(accept="application/alto+xml, application/xml"))

    def read_alto() -> ET.Element:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return ET.parse(response).getroot()

    try:
        root = request_with_retries(read_alto, retries)
    except urllib.error.HTTPError as error:
        error.close()
        if error.code in {401, 403, 404, 410}:
            return "", f"NB returned HTTP {error.code}"
        raise RuntimeError(f"NB OCR request failed (HTTP {error.code}). Try again later.") from error
    except ET.ParseError:
        return "", "NB did not return valid ALTO XML"
    if root.tag.rsplit("}", 1)[-1] != "alto":
        return "", "NB did not return an ALTO document"

    blocks: list[str] = []
    for block in root.iterfind(".//{*}TextBlock"):
        lines: list[str] = []
        for line in block.iterfind("{*}TextLine"):
            words = [word.get("CONTENT", "") for word in line.iterfind("{*}String")]
            text = " ".join(word for word in words if word)
            hyphen = line.find("{*}HYP")
            if text:
                lines.append(text + (hyphen.get("CONTENT", "") if hyphen is not None else ""))
        if lines:
            blocks.append("\n".join(lines))
    if not blocks:
        return "", "ALTO page contains no recognized text"
    return "\n\n".join(blocks), None


def log_file_for_plan(plan: DownloadPlan) -> Path | None:
    if plan.request.log_file is not None:
        return plan.request.log_file
    if plan.request.downloads_dir is None:
        return None
    return plan.request.downloads_dir / "logs" / f"{plan.resolved.item_id}.jsonl"


def page_log_payload(page: PageImage, path: Path) -> dict[str, Any]:
    return {
        "reader_page": page.reader_page,
        "manifest_page": page.index,
        "label": page.label,
        "path": str(path),
    }


def emit_progress(progress: ProgressCallback | None, event: str, payload: dict[str, Any]) -> None:
    if progress is None:
        return
    progress(event, payload)


def append_json_log(log_file: Path | None, event: str, payload: dict[str, Any]) -> None:
    if log_file is None:
        return
    log_file.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "event": event,
        **payload,
    }
    with log_file.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")


def mirror_output_to_downloads(
    output_target: Path, downloads_dir: Path | None, *, no_overwrites: bool = False
) -> Path | None:
    if downloads_dir is None:
        return None
    downloads_dir.mkdir(parents=True, exist_ok=True)
    target = downloads_dir / output_target.name
    try:
        if output_target.resolve() == target.resolve():
            return target
    except OSError:
        pass
    if no_overwrites:
        try:
            if output_target.is_dir():
                shutil.copytree(output_target, target)
            else:
                with output_file_path(target, no_overwrites=True) as staged:
                    shutil.copy2(output_target, staged)
        except FileExistsError:
            return None
        return target
    if output_target.is_dir():
        if target.exists() and not target.is_dir():
            target.unlink()
        shutil.copytree(output_target, target, dirs_exist_ok=True)
    else:
        shutil.copy2(output_target, target)
    return target


def describe_selected_pages(selected_pages: list[PageImage]) -> list[dict[str, Any]]:
    return [
        {
            "reader_page": page.reader_page,
            "manifest_page": page.index,
            "label": page.label,
        }
        for page in selected_pages
    ]


def select_pages_for_request(
    pages: list[PageImage],
    raw_item: str,
    pages_spec: str | None,
    start_page: int,
    end_page: int | None,
    max_pages: int | None,
) -> list[PageImage]:
    if pages_spec is not None:
        if start_page != 1 or end_page is not None or max_pages is not None:
            raise ValueError("--pages cannot be combined with --start-page, --end-page, or --max-pages.")
        max_page = pages[-1].reader_page if pages else -1
        requested_reader_pages = parse_reader_page_spec(pages_spec, max_page=max_page)
        return select_reader_pages(pages, requested_reader_pages)
    if start_page != 1 or end_page is not None:
        return slice_pages(pages, start_page=start_page, end_page=end_page, max_pages=max_pages)
    query_page = extract_query_page(raw_item)
    if query_page is not None:
        return select_reader_pages(pages, [query_page])
    return slice_pages(pages, start_page=start_page, end_page=end_page, max_pages=max_pages)


def parse_item_reference(raw_value: str) -> urllib.parse.SplitResult:
    value = html.unescape(raw_value.strip())
    markdown = re.fullmatch(r"\[[^\n]*?\]\(([^\n]+)\)", value)
    if markdown:
        value = markdown.group(1).strip()
    if (value[:1], value[-1:]) in {("<", ">"), ('"', '"'), ("'", "'")}:
        value = value[1:-1].strip()
    if re.match(r"https?%3a", value, re.IGNORECASE):
        value = urllib.parse.unquote(value)
    if value.startswith("//"):
        value = "https:" + value
    elif re.match(r"(?:www\.|api\.|urn\.)?nb\.no(?:[/?#:]|$)", value, re.IGNORECASE):
        value = "https://" + value
    elif value.lower().startswith("urn:nbn:"):
        value = "/" + value
    return urllib.parse.urlsplit(value)


def extract_item_id(raw_value: str) -> str | None:
    try:
        reference = parse_item_reference(raw_value)
        path = urllib.parse.unquote(reference.path).rstrip("/")
        hostname = reference.hostname
        if reference.username is not None or reference.port not in {None, 80, 443}:
            return None
    except ValueError:
        return None

    if not reference.scheme and not reference.netloc:
        identifier = path.removeprefix("/items/").removeprefix("/")
    elif reference.scheme not in {"http", "https"}:
        return None
    elif hostname in {"www.nb.no", "nb.no"} and path.startswith("/items/"):
        identifier = path.removeprefix("/items/")
    elif hostname == "api.nb.no":
        match = re.fullmatch(r"/catalog/v1/(?:items/([^/]+)|iiif/([^/]+)/manifest)", path)
        identifier = (match.group(1) or match.group(2)) if match else ""
    elif hostname == "urn.nb.no":
        identifier = path.removeprefix("/")
        if not URN_RE.fullmatch(identifier):
            return None
    else:
        return None

    if ITEM_ID_RE.fullmatch(identifier):
        return identifier.lower()
    if URN_RE.fullmatch(identifier):
        return "URN:NBN:" + identifier[len("URN:NBN:"):]
    return None


def extract_query_page(raw_value: str) -> int | None:
    reference = parse_item_reference(raw_value)
    values = urllib.parse.parse_qs(reference.query, keep_blank_values=True).get("page", [])
    if not values:
        return None
    if len(set(values)) == 1 and re.fullmatch(r"[0-9]{1,12}", values[0]):
        return int(values[0])
    raise ValueError("Invalid page parameter in the link. Use ?page=0 or specify reader pages with --pages.")


def default_output_path(
    title: str,
    item_id: str,
    output_format: str,
    requested: Path | None,
    working_directory: Path | None,
    selected_pages: list[PageImage],
) -> Path:
    if requested is not None:
        return requested
    safe_name = slugify(title) or item_id
    page_suffix = reader_page_suffix(selected_pages)
    output_name = f"{safe_name}-{slugify(item_id)}"
    if page_suffix:
        output_name = f"{output_name}-{page_suffix}"
    base_dir = working_directory or Path.cwd()
    if output_format == "pdf":
        return base_dir / f"{output_name}.pdf"
    if output_format == "cbz":
        return base_dir / f"{output_name}.cbz"
    if output_format == "markdown":
        return base_dir / f"{output_name}.md"
    if output_format == "nb-ocr":
        return base_dir / f"{output_name}-ocr.txt"
    return base_dir / f"{output_name}-images"


def reader_page_suffix(selected_pages: list[PageImage]) -> str:
    reader_pages = [page.reader_page for page in selected_pages]
    if not reader_pages:
        return ""

    ranges: list[str] = []
    start = previous = reader_pages[0]
    for page in reader_pages[1:]:
        if page == previous + 1:
            previous = page
            continue
        ranges.append(format_page_range(start, previous))
        start = previous = page
    ranges.append(format_page_range(start, previous))
    return "p" + "_".join(ranges)


def format_page_range(start: int, end: int) -> str:
    if start == end:
        return str(start)
    return f"{start}-{end}"


def source_url_for_plan(plan: DownloadPlan) -> str:
    identifier = urllib.parse.quote(plan.resolved.item_id, safe=":")
    url = f"https://www.nb.no/items/{identifier}"
    if len(plan.selected_pages) == 1:
        url += f"?page={plan.selected_pages[0].reader_page}"
    return url


def pdf_metadata_for_plan(plan: DownloadPlan) -> dict[str, str]:
    reader_pages = ",".join(str(page.reader_page) for page in plan.selected_pages)
    manifest_pages = ",".join(str(page.index) for page in plan.selected_pages)
    keywords = [
        "nb.no",
        f"item_id={plan.resolved.item_id}",
        f"reader_pages={reader_pages}",
        f"manifest_pages={manifest_pages}",
    ]
    metadata = {
        "Title": plan.resolved.title,
        "Subject": f"Source: {source_url_for_plan(plan)}",
        "Creator": "nb-dl",
        "Producer": "nb-dl",
        "Keywords": "; ".join(keywords),
        "SourceURL": source_url_for_plan(plan),
        "ItemID": plan.resolved.item_id,
        "ManifestURL": plan.resolved.manifest_url,
        "Viewability": plan.resolved.viewability,
        "ReaderPages": reader_pages,
        "ManifestPages": manifest_pages,
    }
    if plan.resolved.access_allowed_from:
        metadata["AccessAllowedFrom"] = plan.resolved.access_allowed_from
    return metadata


def retry_after_delay(value: str | None) -> float | None:
    if not value:
        return None
    value = value.strip()
    if value.isascii() and value.isdecimal():
        return float(value)
    try:
        instant = parsedate_to_datetime(value)
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=timezone.utc)
        return max(0.0, (instant - datetime.now(timezone.utc)).total_seconds())
    except (ValueError, OverflowError):
        return None


def request_with_retries(operation: Callable[[], T], retries: int) -> T:
    delay = 1
    for _ in range(retries):
        try:
            return operation()
        except urllib.error.HTTPError as error:
            if error.code not in RETRYABLE_STATUS_CODES:
                raise
            retry_after = retry_after_delay(error.headers.get("Retry-After") if error.headers else None)
            if retry_after is not None and retry_after > MAX_RETRY_DELAY:
                # Fail instead of sending another request before the server's requested time.
                raise
            error.close()
        except NETWORK_ERRORS:
            retry_after = None
        time.sleep(max(delay, retry_after or 0))
        delay = min(MAX_RETRY_DELAY, delay * 2)
    return operation()


def fetch_json(url: str, timeout: int, *, retries: int = DEFAULT_RETRIES) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        headers=request_headers(accept="application/json, application/ld+json;q=0.9, */*;q=0.8"),
    )

    def read_json() -> dict[str, Any]:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            try:
                body = json.load(response)
            except (UnicodeError, json.JSONDecodeError) as error:
                raise RuntimeError("NB returned an unreadable response for item metadata or the page manifest.") from error
            if not isinstance(body, dict):
                raise RuntimeError("NB returned unexpected item metadata or page manifest data.")
            return body

    return request_with_retries(read_json, retries)


def request_headers(
    *,
    accept: str | None = None,
    referer: str | None = None,
) -> dict[str, str]:
    headers = {"User-Agent": USER_AGENT}
    if accept:
        headers["Accept"] = accept
    if referer:
        headers["Referer"] = referer
    return headers


def is_nb_https_url(url: str) -> bool:
    parsed = urllib.parse.urlsplit(url)
    hostname = parsed.hostname or ""
    return parsed.scheme == "https" and (hostname == "nb.no" or hostname.endswith(".nb.no"))


class ImageCookieRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is None:
            return None
        source = urllib.parse.urlsplit(req.full_url)
        destination = urllib.parse.urlsplit(redirected.full_url)
        cookie = req.get_header("Cookie")
        if (
            cookie
            and destination.scheme == source.scheme
            and destination.hostname == source.hostname
            and (destination.port or 443) == (source.port or 443)
        ):
            redirected.add_unredirected_header("Cookie", cookie)
        return redirected


def download_binary(
    url: str,
    target: Path,
    timeout: int,
    retries: int,
    *,
    nb_cookie: str | None = None,
    referer: str | None = None,
) -> None:
    request = urllib.request.Request(
        url,
        headers=request_headers(
            accept="image/jpeg",
            referer=referer,
        ),
    )
    open_url = urllib.request.urlopen
    if nb_cookie and is_nb_https_url(url):
        request.add_unredirected_header("Cookie", nb_cookie)
        open_url = urllib.request.build_opener(ImageCookieRedirectHandler()).open

    def download_image() -> None:
        with tempfile.TemporaryDirectory(prefix=".nb-page-", dir=target.parent) as staging_dir:
            staged = Path(staging_dir) / target.name
            with open_url(request, timeout=timeout) as response, staged.open("wb") as fh:
                shutil.copyfileobj(response, fh)
            if not is_valid_jpeg(staged):
                raise ImageCandidateError("The image server did not return a complete JPEG.")
            staged.replace(target)

    try:
        request_with_retries(download_image, retries)
    except urllib.error.HTTPError as error:
        error.close()
        message = f"Image server returned HTTP {error.code}."
        if error.code in {401, 403} and is_nb_https_url(error.url):
            raise ImageAccessError(message) from error
        if error.code in {403, 404, 410}:
            raise ImageCandidateError(message) from error
        raise RuntimeError(message) from error
    except NETWORK_ERRORS as error:
        reason = error.reason if isinstance(error, urllib.error.URLError) else error
        raise RuntimeError(f"Image download failed: {reason}. Check your connection and try again.") from error


def download_page_image(
    page: PageImage,
    target: Path,
    timeout: int,
    retries: int,
    resume: bool,
    nb_cookie: str | None,
    referer: str | None,
) -> bool:
    if resume and target.exists() and is_valid_jpeg(target):
        return True

    last_error: RuntimeError | None = None
    access_error: ImageAccessError | None = None
    for url in page.image_urls:
        try:
            download_binary(
                url,
                target,
                timeout=timeout,
                retries=retries,
                nb_cookie=nb_cookie,
                referer=referer,
            )
            return False
        except RuntimeError as error:
            last_error = error
            if isinstance(error, ImageAccessError):
                access_error = error
            elif not isinstance(error, ImageCandidateError):
                break
    if access_error is not None:
        raise ImageAccessError(f"NB denied access to reader page {page.reader_page}. {access_error}") from access_error
    raise RuntimeError(f"Could not download reader page {page.reader_page}. {last_error or 'No image URL available.'}") from last_error


def should_try_tiled_pdf(page: PageImage, image_path: Path) -> bool:
    if not page.tile_info or not page.width or not page.height:
        return False
    try:
        width_px, height_px, _color_space = jpeg_info(image_path.read_bytes())
    except (OSError, ValueError):
        return False
    return width_px < page.width * 0.5 or height_px < page.height * 0.5


def download_page_tiles(
    page: PageImage,
    tile_dir: Path,
    timeout: int,
    retries: int,
    resume: bool,
    nb_cookie: str | None,
    referer: str | None,
    progress: ProgressCallback | None = None,
) -> TileDownloadResult:
    tile_info = page.tile_info
    if tile_info is None:
        raise RuntimeError(f"Page {page.index} does not expose IIIF tile metadata.")

    tile_dir.mkdir(parents=True, exist_ok=True)
    tiles: list[TileImage] = []
    reused_tiles = 0
    downloaded_tiles = 0
    total_tiles = (
        ((tile_info.width + tile_info.tile_width - 1) // tile_info.tile_width)
        * ((tile_info.height + tile_info.tile_height - 1) // tile_info.tile_height)
    )
    tile_number = 0
    for y in range(0, tile_info.height, tile_info.tile_height):
        for x in range(0, tile_info.width, tile_info.tile_width):
            tile_number += 1
            width = min(tile_info.tile_width, tile_info.width - x)
            height = min(tile_info.tile_height, tile_info.height - y)
            target = tile_dir / f"tile-{y:05d}-{x:05d}.jpg"
            url = (
                f"{tile_info.service_id}/"
                f"{x},{y},{width},{height}/"
                f"{width},/0/default.jpg"
            )
            if resume and target.exists() and is_valid_jpeg(target):
                reused_tiles += 1
                emit_progress(
                    progress,
                    "tile_reused",
                    {
                        "current_tile": tile_number,
                        "total_tiles": total_tiles,
                        **page_log_payload(page, target),
                    },
                )
            else:
                download_binary(
                    url,
                    target,
                    timeout=timeout,
                    retries=retries,
                    nb_cookie=nb_cookie,
                    referer=referer,
                )
                downloaded_tiles += 1
                emit_progress(
                    progress,
                    "tile_downloaded",
                    {
                        "current_tile": tile_number,
                        "total_tiles": total_tiles,
                        **page_log_payload(page, target),
                    },
                )
            tiles.append(TileImage(x=x, y=y, width=width, height=height, path=target))
    return TileDownloadResult(
        tiles=tiles,
        reused_tiles=reused_tiles,
        downloaded_tiles=downloaded_tiles,
    )


def extract_pages(manifest: dict[str, Any], quality: str, *, include_text_only: bool = False) -> list[PageImage]:
    sequences = manifest.get("sequences") or []
    if not sequences:
        return []

    canvases = sequences[0].get("canvases") or []
    pages: list[PageImage] = []
    for index, canvas in enumerate(canvases, start=1):
        images = canvas.get("images") or []
        resource = (images[0].get("resource") or {}) if images else {}
        service = resource.get("service") or {}
        nested_service = service.get("service") or {}

        alto_url = canvas_alto_url(canvas)
        image_urls = build_candidate_urls(resource, service, quality=quality)
        if not image_urls and not (include_text_only and alto_url):
            continue

        label = str(canvas.get("label") or index)
        physical_scale = None
        if nested_service.get("physicalUnits") == "in":
            value = nested_service.get("physicalScale")
            if isinstance(value, (int, float)):
                physical_scale = float(value)

        width = as_int(resource.get("width")) or as_int(canvas.get("width"))
        height = as_int(resource.get("height")) or as_int(canvas.get("height"))
        tile_info = build_tile_info(service, width=width, height=height)
        canvas_id = canvas.get("@id") or canvas.get("id")
        page_id = None
        if isinstance(canvas_id, str):
            path = canvas_id.split("#", 1)[0].split("?", 1)[0].rstrip("/")
            page_id = urllib.parse.unquote(path.rsplit("/", 1)[-1]) or None

        pages.append(
            PageImage(
                index=index,
                label=label,
                image_urls=image_urls,
                width=width,
                height=height,
                physical_scale_inches=physical_scale,
                tile_info=tile_info,
                page_id=page_id,
                alto_url=alto_url,
            )
        )

    return pages


def canvas_alto_url(canvas: dict[str, Any]) -> str | None:
    links = canvas.get("@seeAlso") or canvas.get("seeAlso")
    for link in links if isinstance(links, list) else [links]:
        if not isinstance(link, dict) or link.get("format") != "application/alto+xml":
            continue
        url = link.get("@id") or link.get("id")
        if not isinstance(url, str):
            continue
        try:
            parsed = urllib.parse.urlsplit(url)
            if (
                parsed.scheme == "https" and parsed.hostname == "api.nb.no"
                and parsed.port in {None, 443} and parsed.username is None
                and re.fullmatch(r"/catalog/v1/metadata/[^/]+/altos/[^/]+", parsed.path)
            ):
                return url
        except ValueError:
            continue
    return None


def build_tile_info(service: dict[str, Any], width: int | None, height: int | None) -> TileInfo | None:
    service_id = service.get("@id") or service.get("id")
    if not service_id or not width or not height:
        return None
    tiles = service.get("tiles") or []
    tile_entries = [tile for tile in tiles if isinstance(tile, dict)]
    if not tile_entries:
        return None
    scale_one_tiles = [
        tile for tile in tile_entries
        if 1 in (tile.get("scaleFactors") or [])
    ]
    tile = (scale_one_tiles or tile_entries)[0]
    tile_width = as_int(tile.get("width"))
    if not tile_width:
        return None
    tile_height = as_int(tile.get("height")) or tile_width
    return TileInfo(
        service_id=str(service_id).rstrip("/"),
        width=width,
        height=height,
        tile_width=tile_width,
        tile_height=tile_height,
    )


def build_candidate_urls(resource: dict[str, Any], service: dict[str, Any], quality: str) -> list[str]:
    urls: list[str] = []
    seen: set[str] = set()

    def add(url: str | None) -> None:
        if url and url not in seen:
            seen.add(url)
            urls.append(url)

    resource_url = resource.get("@id") or resource.get("id")
    service_id = service.get("@id") or service.get("id")
    if service_id:
        base = service_id.rstrip("/")
        sizes = service.get("sizes") or []
        size_entries = [size for size in sizes if isinstance(size, dict)]
        sorted_sizes = sorted(
            size_entries,
            key=lambda item: (as_int(item.get("width")) or 0) * (as_int(item.get("height")) or 0),
            reverse=True,
        )

        def add_sorted_sizes(entries: list[dict[str, Any]]) -> None:
            for size in entries:
                width = as_int(size.get("width"))
                height = as_int(size.get("height"))
                if width:
                    add(f"{base}/full/{width},/0/native.jpg")
                elif height:
                    add(f"{base}/full/0,{height}/0/native.jpg")

        if quality == "highest":
            add(base + "/full/full/0/native.jpg")
            add_sorted_sizes(sorted_sizes)
            for preview_height in (1200, 800, 400, 200):
                add(f"{base}/full/0,{preview_height}/0/native.jpg")
            add(resource_url)
        elif quality == "balanced":
            add_sorted_sizes(sorted_sizes[:3])
            add(f"{base}/full/0,1200/0/native.jpg")
            add(f"{base}/full/0,800/0/native.jpg")
            add(resource_url)
            add(base + "/full/full/0/native.jpg")
            add_sorted_sizes(sorted_sizes[3:])
            for preview_height in (400, 200):
                add(f"{base}/full/0,{preview_height}/0/native.jpg")
        else:
            add(resource_url)
            for preview_height in (1200, 800, 400, 200):
                add(f"{base}/full/0,{preview_height}/0/native.jpg")
            add_sorted_sizes(sorted_sizes)
            add(base + "/full/full/0/native.jpg")
    else:
        add(resource_url)

    return urls


def is_valid_jpeg(path: Path) -> bool:
    try:
        data = path.read_bytes()
        jpeg_info(data)
        return data.endswith(b"\xff\xd9")
    except (OSError, ValueError):
        return False


def slice_pages(
    pages: list[PageImage],
    start_page: int,
    end_page: int | None,
    max_pages: int | None,
) -> list[PageImage]:
    selected = [page for page in pages if page.index >= start_page and (end_page is None or page.index <= end_page)]
    return selected[:max_pages]


def parse_reader_page_spec(spec: str, *, max_page: int) -> list[int]:
    pages: list[int] = []
    seen: set[int] = set()
    for raw_part in spec.split(","):
        part = raw_part.strip()
        match = re.fullmatch(r"([0-9]{1,12})(?:\s*-\s*([0-9]{1,12}))?", part)
        if not match:
            raise ValueError("Use zero-based reader pages such as 0, 5-7, or 0,5,7-9.")
        start = int(match.group(1))
        end = int(match.group(2) or start)
        if end < start:
            raise ValueError(f"Reader page range {part} is reversed. Put the lower number first.")
        if end > max_page:
            raise ValueError(f"Reader page {end} is out of range. Use --list-pages to see available pages.")
        for number in range(start, end + 1):
            if number not in seen:
                seen.add(number)
                pages.append(number)
    if not pages:
        raise ValueError("No valid reader pages were provided.")
    return pages


def select_reader_pages(pages: list[PageImage], reader_pages: list[int]) -> list[PageImage]:
    selected: list[PageImage] = []
    by_reader_page = {page.reader_page: page for page in pages}
    last_page = max(by_reader_page, default=-1)
    for reader_page in reader_pages:
        if not 0 <= reader_page <= last_page:
            raise ValueError(f"Reader page {reader_page} is out of range. Use --list-pages to see available pages.")
        if reader_page not in by_reader_page:
            raise ValueError(f"Reader page {reader_page} has no downloadable image. Use --list-pages to see available pages.")
        selected.append(by_reader_page[reader_page])
    return selected


def write_pdf(
    image_paths: list[Path],
    page_infos: list[PageImage],
    output_pdf: Path,
    fallback_dpi: float,
    tiled_pages: dict[int, list[TileImage]] | None = None,
    metadata: dict[str, str] | None = None,
) -> None:
    if len(image_paths) != len(page_infos):
        raise ValueError("Image path count does not match page metadata count.")

    objects: list[bytes] = [b"", b""]
    page_refs: list[int] = []
    tiled_pages = tiled_pages or {}

    for image_path, page_info in zip(image_paths, page_infos):
        tile_images = tiled_pages.get(page_info.index)
        if tile_images:
            page_refs.append(
                append_tiled_pdf_page(
                    objects,
                    page_info,
                    tile_images,
                    fallback_dpi=fallback_dpi,
                )
            )
            continue

        image_bytes = image_path.read_bytes()
        width_px, height_px, color_space = jpeg_info(image_bytes)
        width_pt, height_pt = pdf_dimensions(
            width_px,
            height_px,
            page_info.physical_scale_inches,
            fallback_dpi,
        )

        image_obj_num = len(objects) + 1
        objects.append(
            pdf_stream_object(
                "\n".join(
                    [
                        "<<",
                        "/Type /XObject",
                        "/Subtype /Image",
                        f"/Width {width_px}",
                        f"/Height {height_px}",
                        f"/ColorSpace /{color_space}",
                        "/BitsPerComponent 8",
                        "/Filter /DCTDecode",
                        f"/Length {len(image_bytes)}",
                        ">>",
                    ]
                ).encode("ascii"),
                image_bytes,
            )
        )

        content_bytes = (
            f"q\n{width_pt:.4f} 0 0 {height_pt:.4f} 0 0 cm\n/Im1 Do\nQ\n".encode("ascii")
        )
        content_obj_num = len(objects) + 1
        objects.append(
            pdf_stream_object(
                f"<< /Length {len(content_bytes)} >>".encode("ascii"),
                content_bytes,
            )
        )

        page_obj_num = len(objects) + 1
        objects.append(
            "\n".join(
                [
                    "<<",
                    "/Type /Page",
                    "/Parent 2 0 R",
                    f"/MediaBox [0 0 {width_pt:.4f} {height_pt:.4f}]",
                    f"/Resources << /XObject << /Im1 {image_obj_num} 0 R >> >>",
                    f"/Contents {content_obj_num} 0 R",
                    ">>",
                ]
            ).encode("ascii")
        )
        page_refs.append(page_obj_num)

    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    kids = " ".join(f"{num} 0 R" for num in page_refs)
    objects[1] = f"<< /Type /Pages /Count {len(page_refs)} /Kids [{kids}] >>".encode("ascii")
    info_obj_num: int | None = None
    if metadata:
        info_obj_num = len(objects) + 1
        objects.append(pdf_info_object(metadata))

    output_pdf.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".nb-dl-", dir=output_pdf.parent) as staging_dir:
        staged_pdf = Path(staging_dir) / output_pdf.name
        with staged_pdf.open("wb") as fh:
            fh.write(b"%PDF-1.4\n%\xff\xff\xff\xff\n")
            offsets = [0]
            for number, body in enumerate(objects, start=1):
                offsets.append(fh.tell())
                fh.write(f"{number} 0 obj\n".encode("ascii"))
                fh.write(body)
                fh.write(b"\nendobj\n")

            xref_offset = fh.tell()
            fh.write(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
            fh.write(b"0000000000 65535 f \n")
            for offset in offsets[1:]:
                fh.write(f"{offset:010d} 00000 n \n".encode("ascii"))
            info_ref = f" /Info {info_obj_num} 0 R" if info_obj_num else ""
            fh.write(
                (
                    "trailer\n"
                    f"<< /Size {len(objects) + 1} /Root 1 0 R{info_ref} >>\n"
                    f"startxref\n{xref_offset}\n%%EOF\n"
                ).encode("ascii")
            )
        staged_pdf.replace(output_pdf)


def pdf_info_object(metadata: dict[str, str]) -> bytes:
    lines = ["<<"]
    for raw_key, raw_value in metadata.items():
        if raw_value is None:
            continue
        key = re.sub(r"[^A-Za-z0-9]", "", raw_key)
        value = str(raw_value).strip()
        if not key or not value:
            continue
        lines.append(f"/{key} {pdf_text_string(value)}")
    lines.append(">>")
    return "\n".join(lines).encode("ascii")


def pdf_text_string(value: str) -> str:
    encoded = b"\xfe\xff" + value.encode("utf-16-be")
    return f"<{encoded.hex().upper()}>"


def append_tiled_pdf_page(
    objects: list[bytes],
    page_info: PageImage,
    tile_images: list[TileImage],
    fallback_dpi: float,
) -> int:
    if not page_info.width or not page_info.height:
        raise ValueError("Tiled PDF pages require manifest page dimensions.")

    page_width_pt, page_height_pt = pdf_dimensions(
        page_info.width,
        page_info.height,
        page_info.physical_scale_inches,
        fallback_dpi,
    )
    scale_x = page_width_pt / page_info.width
    scale_y = page_height_pt / page_info.height
    xobjects: list[tuple[str, int]] = []
    content_parts: list[str] = []

    for number, tile in enumerate(tile_images, start=1):
        image_bytes = tile.path.read_bytes()
        width_px, height_px, color_space = jpeg_info(image_bytes)
        image_obj_num = len(objects) + 1
        objects.append(
            pdf_stream_object(
                "\n".join(
                    [
                        "<<",
                        "/Type /XObject",
                        "/Subtype /Image",
                        f"/Width {width_px}",
                        f"/Height {height_px}",
                        f"/ColorSpace /{color_space}",
                        "/BitsPerComponent 8",
                        "/Filter /DCTDecode",
                        f"/Length {len(image_bytes)}",
                        ">>",
                    ]
                ).encode("ascii"),
                image_bytes,
            )
        )

        name = f"Im{number}"
        xobjects.append((name, image_obj_num))
        x_pt = tile.x * scale_x
        y_pt = page_height_pt - (tile.y + tile.height) * scale_y
        width_pt = tile.width * scale_x
        height_pt = tile.height * scale_y
        content_parts.append(
            f"q\n{width_pt:.4f} 0 0 {height_pt:.4f} {x_pt:.4f} {y_pt:.4f} cm\n/{name} Do\nQ"
        )

    content_bytes = ("\n".join(content_parts) + "\n").encode("ascii")
    content_obj_num = len(objects) + 1
    objects.append(
        pdf_stream_object(
            f"<< /Length {len(content_bytes)} >>".encode("ascii"),
            content_bytes,
        )
    )

    xobject_refs = " ".join(f"/{name} {obj_num} 0 R" for name, obj_num in xobjects)
    page_obj_num = len(objects) + 1
    objects.append(
        "\n".join(
            [
                "<<",
                "/Type /Page",
                "/Parent 2 0 R",
                f"/MediaBox [0 0 {page_width_pt:.4f} {page_height_pt:.4f}]",
                f"/Resources << /XObject << {xobject_refs} >> >>",
                f"/Contents {content_obj_num} 0 R",
                ">>",
            ]
        ).encode("ascii")
    )
    return page_obj_num


def write_cbz(image_paths: list[Path], output_cbz: Path) -> None:
    output_cbz.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output_cbz, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for image_path in image_paths:
            archive.write(image_path, arcname=image_path.name)


def write_markdown(
    image_paths: list[Path],
    page_infos: list[PageImage],
    output_markdown: Path,
    *,
    title: str,
    item_id: str,
    source_item: str,
    manifest_url: str,
    viewability: str,
    access_allowed_from: str | None,
    ocr_lang: str,
) -> None:
    ensure_tesseract_available()
    output_markdown.parent.mkdir(parents=True, exist_ok=True)

    reader_pages = [page.reader_page for page in page_infos]
    manifest_pages = [page.index for page in page_infos]
    lines = [
        "---",
        f'title: "{escape_yaml(title)}"',
        'source_type: "nb.no_item"',
        'format: "ocr_markdown"',
        f'item_id: "{item_id}"',
        f'source_url: "{escape_yaml(source_item)}"',
        f'manifest_url: "{escape_yaml(manifest_url)}"',
        f'language: "{escape_yaml(infer_markdown_language(ocr_lang))}"',
        f'viewability: "{escape_yaml(viewability)}"',
        f'ocr_lang: "{escape_yaml(ocr_lang)}"',
        f"reader_pages: [{', '.join(str(page) for page in reader_pages)}]",
        f"manifest_pages: [{', '.join(str(page) for page in manifest_pages)}]",
    ]
    if access_allowed_from:
        lines.append(f'access_allowed_from: "{escape_yaml(access_allowed_from)}"')
    lines.extend(
        [
            f"page_count: {len(page_infos)}",
            "---",
            "",
            f"# {title}",
            "",
            f"- Item ID: `{item_id}`",
            f"- Source: {source_item}",
            f"- Manifest: {manifest_url}",
            f"- Language: `{infer_markdown_language(ocr_lang)}`",
            f"- Viewability: `{viewability}`",
        ]
    )
    if access_allowed_from:
        lines.append(f"- Access allowed from: `{access_allowed_from}`")
    lines.extend(["", "## Pages", ""])

    for image_path, page_info in zip(image_paths, page_infos):
        text = ocr_image_to_text(image_path, lang=ocr_lang)
        cleaned = clean_ocr_text(text)
        lines.extend(
            [
                f"## Page {page_info.index}",
                "",
                f"- Reader page: `{page_info.reader_page}`",
                f"- Manifest page: `{page_info.index}`",
                f"- Label: `{page_info.label}`",
                "",
                "### Extracted Text",
                "",
            ]
        )
        if cleaned:
            lines.append(cleaned)
        else:
            lines.append("_No OCR text extracted._")
        lines.append("")

    output_markdown.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def pdf_stream_object(header: bytes, payload: bytes) -> bytes:
    return header + b"\nstream\n" + payload + b"\nendstream"


def ensure_tesseract_available() -> None:
    if shutil.which("tesseract") is None:
        raise RuntimeError("Markdown export requires the 'tesseract' command, but it is not installed.")


def ocr_image_to_text(image_path: Path, *, lang: str) -> str:
    try:
        result = subprocess.run(
            [
                "tesseract",
                str(image_path),
                "stdout",
                "-l",
                lang,
                "--psm",
                "3",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError as error:
        raise RuntimeError("Markdown export requires the 'tesseract' command, but it is not installed.") from error
    except subprocess.CalledProcessError as error:
        stderr = error.stderr.strip()
        if stderr:
            raise RuntimeError(f"Tesseract OCR failed for {image_path.name}: {stderr}") from error
        raise RuntimeError(f"Tesseract OCR failed for {image_path.name}.") from error
    return result.stdout


def clean_ocr_text(text: str) -> str:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x0c", "\n")
    raw_lines = [line.strip() for line in normalized.split("\n")]
    lines = [line for line in raw_lines if line and not is_ocr_noise_line(line)]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    if not lines:
        return ""

    blocks = split_ocr_blocks(lines)
    paragraphs = [merge_ocr_block(block) for block in blocks if block]
    return "\n\n".join(paragraph for paragraph in paragraphs if paragraph)


def split_ocr_blocks(lines: list[str]) -> list[list[str]]:
    blocks: list[list[str]] = []
    current: list[str] = []
    for line in lines:
        if looks_like_heading(line):
            if current:
                blocks.append(current)
                current = []
            blocks.append([line])
            continue
        current.append(line)
    if current:
        blocks.append(current)
    return blocks


def merge_ocr_block(lines: list[str]) -> str:
    if len(lines) == 1:
        return lines[0]

    merged = lines[0]
    for next_line in lines[1:]:
        if merged.endswith("-") and next_line and next_line[0].islower():
            merged = merged[:-1] + next_line
            continue
        if should_break_before(next_line):
            merged += "\n" + next_line
            continue
        merged += " " + next_line
    return merged


def is_ocr_noise_line(line: str) -> bool:
    compact = re.sub(r"\s+", "", line)
    if not compact:
        return True
    if not any(character.isalnum() for character in compact):
        return True
    alpha_count = sum(character.isalpha() for character in compact)
    if alpha_count <= 2 and len(compact) <= 4:
        return True
    return False


def looks_like_heading(line: str) -> bool:
    letters = [character for character in line if character.isalpha()]
    if len(letters) < 6 or len(line) > 80:
        return False
    uppercase_letters = [character for character in letters if character.isupper()]
    return len(uppercase_letters) / len(letters) >= 0.75


def should_break_before(line: str) -> bool:
    return looks_like_heading(line) or line.startswith(("- ", "* "))


def infer_markdown_language(ocr_lang: str) -> str:
    primary = ocr_lang.split("+", 1)[0].strip().lower()
    if primary in {"nor", "nob", "nno"}:
        return "no"
    if primary == "eng":
        return "en"
    return primary or "und"


def escape_yaml(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def pdf_dimensions(
    width_px: int,
    height_px: int,
    physical_scale_inches: float | None,
    fallback_dpi: float,
) -> tuple[float, float]:
    if physical_scale_inches:
        return width_px * physical_scale_inches * 72.0, height_px * physical_scale_inches * 72.0
    return width_px * 72.0 / fallback_dpi, height_px * 72.0 / fallback_dpi


def jpeg_info(data: bytes) -> tuple[int, int, str]:
    if len(data) < 4 or data[0:2] != b"\xff\xd8":
        raise ValueError("Expected a JPEG file.")

    offset = 2
    while offset < len(data):
        while offset < len(data) and data[offset] == 0xFF:
            offset += 1
        if offset >= len(data):
            break

        marker = data[offset]
        offset += 1
        if marker == 0xD9 or marker == 0xDA:
            break
        if marker in JPEG_RESTART_MARKERS:
            continue
        if offset + 2 > len(data):
            break

        segment_length = int.from_bytes(data[offset : offset + 2], "big")
        segment_start = offset + 2
        segment_end = offset + segment_length
        if marker in JPEG_SOF_MARKERS:
            if segment_end > len(data):
                break
            height = int.from_bytes(data[segment_start + 1 : segment_start + 3], "big")
            width = int.from_bytes(data[segment_start + 3 : segment_start + 5], "big")
            components = data[segment_start + 5]
            color_space = {1: "DeviceGray", 3: "DeviceRGB", 4: "DeviceCMYK"}.get(components)
            if not color_space:
                raise ValueError(f"Unsupported JPEG component count: {components}")
            return width, height, color_space
        offset = segment_end

    raise ValueError("Could not locate JPEG dimensions.")


def as_int(value: Any) -> int | None:
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    return None


def slugify(value: str) -> str:
    compact = SAFE_FILENAME_RE.sub("-", value.strip())
    compact = compact.strip(".-")
    return compact.lower()
