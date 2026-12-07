"""Command-line interface for nb-dl."""

from __future__ import annotations

import argparse
import http.client
import json
import math
import os
import sys
import urllib.error
import warnings
from dataclasses import replace
from getpass import GetPassWarning, getpass
from importlib.metadata import PackageNotFoundError, version as distribution_version
from pathlib import Path

from .core import (
    DEFAULT_DPI,
    DEFAULT_OCR_LANG,
    DEFAULT_RETRIES,
    DEFAULT_TIMEOUT,
    build_download_plan,
    describe_selected_pages,
    download_from_plan,
    resolve_item,
    source_url_for_plan,
    DownloadPlan,
    DownloadRequest,
    DownloadResult,
    ImageAccessError,
    OutputExists,
    ProgressCallback,
)


def parse_args(*, version: str | None = None) -> argparse.Namespace:
    state_dir = Path.home() / ("Library/Logs" if sys.platform == "darwin" else ".local/state")
    log_file = state_dir / "nb-dl" / "nb-dl.jsonl"
    parser = argparse.ArgumentParser(
        prog="nb-dl",
        description="Download scanned pages from nb.no. The default output is PDF in the current directory.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Quote URLs that contain ? or &. With no explicit page selection, searchText\n"
            "selects NB OCR matches. Otherwise ?page=N selects one page. A plain item\n"
            "link selects all available pages. Ctrl-C cancels the download.\n\n"
            "Examples\n"
            "  nb-dl 'https://www.nb.no/items/ITEM_ID' 5-7\n"
            "  nb-dl 'https://www.nb.no/items/ITEM_ID?searchText=Fauske' --dry-run\n"
            "  nb-dl 'https://www.nb.no/items/ITEM_ID' --list-pages"
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {version or '(source checkout)'}")
    parser.add_argument(
        "item",
        nargs="?",
        help="nb.no reader URL, NB API URL, URN, or 32-character item ID.",
    )
    parser.add_argument(
        "reader_pages",
        metavar="PAGES",
        nargs="?",
        help="Zero-based reader page, range, or list, such as 0,5-7.",
    )
    parser.add_argument(
        "--batch-file",
        type=Path,
        metavar="FILE",
        help="Process one NB link, URN, or item ID per line. Blank lines and comments are ignored.",
    )
    page_selection = parser.add_argument_group("Page selection")
    page_selection.add_argument(
        "--pages",
        help=(
            "Specific nb.no reader pages to include, using zero-based page numbers "
            "and ranges such as 5-7 or 0,5,7-9. Overrides the page or search in the link."
        ),
    )
    page_selection.add_argument("--start-page", type=int, help="1-based start page")
    page_selection.add_argument("--end-page", type=int, help="1-based end page")
    page_selection.add_argument(
        "--max-pages",
        type=int,
        help="Limit the number of pages selected by the default range or OCR search.",
    )
    page_selection.add_argument(
        "--list-pages",
        action="store_true",
        help="List available zero-based nb.no reader pages and manifest labels, then exit.",
    )
    page_selection.add_argument(
        "--dry-run",
        action="store_true",
        help="Resolve item metadata and selected pages, report what would be downloaded, then exit.",
    )

    output = parser.add_argument_group("Output and quality")
    output.add_argument(
        "-o",
        "--output",
        type=Path,
        help="Output path. Defaults to the current working directory, with the filename/extension determined by --output-format.",
    )
    output.add_argument("--no-overwrites", action="store_true", help="Skip an existing output instead of replacing it.")
    output.add_argument(
        "--output-format",
        choices=("pdf", "images", "cbz", "markdown", "nb-ocr"),
        default="pdf",
        help="Output format. nb-ocr exports NB's own page text as UTF-8. Default: pdf.",
    )
    output.add_argument(
        "--with-ocr",
        action="store_true",
        help="Also save available NB OCR as a text file alongside the PDF.",
    )
    output.add_argument(
        "--quality",
        choices=("highest", "balanced", "fast"),
        default="highest",
        help=(
            "Image candidate preference. 'highest' tries the largest accessible IIIF "
            "images first, 'balanced' avoids the heaviest probes while keeping good "
            "quality, and 'fast' prefers quicker lower-cost derivatives. Default: highest"
        ),
    )
    output.add_argument(
        "--pdf-dpi",
        type=float,
        default=DEFAULT_DPI,
        help=(
            "Fallback DPI for PDF page sizing when physical scale is unavailable. "
            f"Default: {DEFAULT_DPI}"
        ),
    )
    output.add_argument(
        "--ocr-lang",
        default=DEFAULT_OCR_LANG,
        help=(
            "Tesseract OCR language(s) used for markdown export. "
            f"Default: {DEFAULT_OCR_LANG}"
        ),
    )

    storage = parser.add_argument_group("Storage and logs")
    storage.add_argument(
        "--image-dir",
        type=Path,
        help="Optional directory for downloaded JPEG pages.",
    )
    storage.add_argument(
        "--keep-images",
        action="store_true",
        help="Keep downloaded page images when a temporary image directory is used.",
    )
    storage.add_argument(
        "--resume",
        action="store_true",
        help="Reuse already-downloaded JPEG pages in --image-dir when they look valid.",
    )
    storage.add_argument(
        "--cache-dir",
        type=Path,
        help="Persistent cache root for page images and IIIF tiles. Default: disabled.",
    )
    storage.add_argument(
        "--no-cache",
        action="store_true",
        help="Disable the persistent cache and use a temporary image directory unless --image-dir is set.",
    )
    storage.add_argument(
        "--log-file",
        type=Path,
        default=log_file,
        help=f"JSONL log path. Default: {log_file}",
    )
    storage.add_argument(
        "--downloads-dir",
        type=Path,
        help="Directory that receives a copy of generated outputs. Default: disabled.",
    )
    storage.add_argument(
        "--no-downloads-copy",
        action="store_true",
        help="Do not copy generated output into --downloads-dir.",
    )

    network = parser.add_argument_group("Network and access")
    network.add_argument(
        "--timeout",
        type=int,
        default=DEFAULT_TIMEOUT,
        help=f"HTTP timeout in seconds. Default: {DEFAULT_TIMEOUT}",
    )
    network.add_argument(
        "--retries",
        type=int,
        default=DEFAULT_RETRIES,
        help=f"Retries per request for transient failures. Backoff respects Retry-After. Default: {DEFAULT_RETRIES}",
    )
    network.add_argument(
        "--nb-cookie",
        default=os.environ.get("NB_COOKIE"),
        help=(
            "Optional NB session Cookie header for authenticated image/tile requests. "
            "Defaults to NB_COOKIE. Use only for the current run; do not store it in repo files."
        ),
    )

    progress = parser.add_argument_group("Progress")
    progress.add_argument(
        "--progress",
        choices=("auto", "plain", "json", "none"),
        default="auto",
        help="Progress on stderr as plain text (auto or plain), JSON lines (json), or none.",
    )
    progress.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Suppress progress output; final summary and errors are still printed.",
    )

    args = parser.parse_intermixed_args()
    if args.with_ocr and args.output_format != "pdf":
        parser.error("--with-ocr requires PDF output")
    if args.batch_file is not None:
        if args.item is not None:
            parser.error("--batch-file cannot be combined with a positional item or page selection")
        if args.output is not None or args.image_dir is not None:
            parser.error("--batch-file cannot be combined with --output or --image-dir")
    elif args.item is None:
        parser.error("specify an item or --batch-file FILE")
    if args.reader_pages is not None:
        if args.pages is not None:
            parser.error("give reader pages as a positional argument or with --pages")
        args.pages = args.reader_pages
    for option in ("timeout", "start_page", "end_page", "max_pages", "pdf_dpi"):
        value = getattr(args, option)
        if value is not None and (value <= 0 or (option == "pdf_dpi" and not math.isfinite(value))):
            parser.error(f"--{option.replace('_', '-')} must be greater than zero")
    if args.end_page is not None and args.end_page < (args.start_page or 1):
        parser.error("--end-page must be at least --start-page")
    if args.retries < 0:
        parser.error("--retries must be zero or greater")
    return args


def build_progress_callback(args: argparse.Namespace):
    if args.quiet or args.progress == "none":
        return None

    mode = "plain" if args.progress == "auto" else args.progress

    def callback(event: str, payload: dict[str, object]) -> None:
        if mode == "json":
            print(json.dumps({"event": event, **payload}, ensure_ascii=False, sort_keys=True), file=sys.stderr)
            return
        message = format_progress_event(event, payload)
        if message:
            print(message, file=sys.stderr)

    return callback


def format_progress_event(event: str, payload: dict[str, object]) -> str | None:
    if event == "batch_item_start":
        return f"Batch item {payload.get('current')}/{payload.get('total')} (line {payload.get('line')})"
    if event == "ocr_page_start":
        return f"[{payload.get('current')}/{payload.get('total')}] Fetching NB OCR for reader page {payload.get('reader_page')}"
    if event == "download_start":
        return f"Starting download: {payload.get('title')} ({payload.get('total_pages')} page(s))"
    if event == "page_start":
        return f"[{payload.get('current')}/{payload.get('total')}] Page {payload.get('reader_page')} ({payload.get('label')}): fetching image"
    if event == "page_reused":
        return f"[{payload.get('current')}/{payload.get('total')}] Page {payload.get('reader_page')} ({payload.get('label')}): reused cached image"
    if event == "page_downloaded":
        return f"[{payload.get('current')}/{payload.get('total')}] Page {payload.get('reader_page')} ({payload.get('label')}): downloaded image"
    if event == "tiles_start":
        return f"[{payload.get('current')}/{payload.get('total')}] Page {payload.get('reader_page')}: checking high-resolution tiles"
    if event in {"tile_reused", "tile_downloaded"}:
        current_tile = int(payload.get("current_tile") or 0)
        total_tiles = int(payload.get("total_tiles") or 0)
        if not should_print_tile_progress(current_tile, total_tiles):
            return None
        action = "reused" if event == "tile_reused" else "downloaded"
        return f"  tiles {current_tile}/{total_tiles}: {action}"
    if event == "tiles_ready":
        return (
            f"[{payload.get('current')}/{payload.get('total')}] Page {payload.get('reader_page')}: "
            f"tiles ready, reused {payload.get('reused_tiles')}, downloaded {payload.get('downloaded_tiles')}"
        )
    if event == "tile_fallback_failed":
        return f"[{payload.get('current')}/{payload.get('total')}] Page {payload.get('reader_page')}: high-resolution tiles unavailable"
    if event == "output_start":
        return f"Writing {payload.get('output_format')}: {payload.get('output_target')}"
    if event == "output_written":
        return f"Output written: {payload.get('output_target')}"
    if event == "output_mirrored":
        return f"Copied output to Downloads: {payload.get('downloads_target')}"
    if event == "download_complete":
        return (
            "Complete: "
            f"downloaded pages={payload.get('downloaded_pages')}, reused pages={payload.get('reused_pages')}, "
            f"downloaded tiles={payload.get('downloaded_tiles')}, reused tiles={payload.get('reused_tiles')}"
        )
    if event == "download_error":
        return f"Download failed: {payload.get('error')}"
    return None


def should_print_tile_progress(current_tile: int, total_tiles: int) -> bool:
    if current_tile <= 0 or total_tiles <= 0:
        return False
    if current_tile == 1 or current_tile == total_tiles:
        return True
    step = max(1, total_tiles // 10)
    return current_tile % step == 0


def build_request(args: argparse.Namespace) -> DownloadRequest:
    return DownloadRequest(
        item=args.item,
        output=args.output,
        no_overwrites=args.no_overwrites,
        output_format=args.output_format,
        image_dir=args.image_dir,
        start_page=args.start_page or 1,
        end_page=args.end_page,
        max_pages=args.max_pages,
        pages_spec=args.pages,
        quality=args.quality,
        timeout=args.timeout,
        pdf_dpi=args.pdf_dpi,
        keep_images=args.keep_images,
        resume=args.resume,
        retries=args.retries,
        ocr_lang=args.ocr_lang,
        nb_cookie=normalize_cookie(args.nb_cookie),
        working_directory=Path.cwd(),
        cache_dir=None if args.no_cache else args.cache_dir,
        use_cache=not args.no_cache and args.cache_dir is not None,
        log_file=args.log_file,
        downloads_dir=None if args.no_downloads_copy else args.downloads_dir,
    )


def normalize_cookie(cookie: str | None) -> str | None:
    if cookie is None:
        return None
    value = cookie.strip(" \t")
    if value.lower().startswith("cookie:"):
        value = value[len("cookie:"):].strip(" \t")
    if value and (not value.isascii() or not value.isprintable() or "=" not in value):
        raise ValueError("Invalid cookie. Paste only the single-line Cookie request header from the browser.")
    return value or None


def download_with_cookie_prompt(plan: DownloadPlan, progress: ProgressCallback | None) -> DownloadResult:
    interactive = sys.stdin.isatty() and sys.stderr.isatty()
    try:
        return download_from_plan(plan, progress=progress, raise_on_tile_access_error=interactive)
    except ImageAccessError:
        if not interactive:
            raise
        print(
            "nb.no denied access. If the page opens while signed in, copy the Cookie "
            "request header value from a successful nb.no image or tile request.",
            file=sys.stderr,
        )
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", GetPassWarning)
                cookie = normalize_cookie(getpass("Paste NB Cookie (hidden, Enter to cancel): "))
        except (EOFError, GetPassWarning):
            cookie = ""
        if not cookie:
            raise
        retry_plan = replace(plan, request=replace(plan.request, nb_cookie=cookie))
        return download_from_plan(retry_plan, progress=progress)


def ocr_sidecar_plan(plan: DownloadPlan) -> DownloadPlan:
    target = plan.output_target
    return replace(
        plan,
        request=replace(plan.request, output_format="nb-ocr"),
        output_target=target.with_name(f"{target.stem}-ocr.txt"),
    )


def report_ocr_result(result: DownloadResult) -> None:
    print(f"Wrote NB OCR text: {result.output_target}")
    for page, reason in result.unavailable_ocr_pages.items():
        print(f"Skipped NB OCR for reader page {page}: {reason}.", file=sys.stderr)


def write_ocr_sidecar(plan: DownloadPlan, progress: ProgressCallback | None) -> None:
    try:
        result = download_from_plan(ocr_sidecar_plan(plan), progress=progress)
    except OutputExists as error:
        print(f"Skipped existing output: {error}")
        return
    except (OSError, RuntimeError, ValueError, http.client.HTTPException) as error:
        print(f"PDF is available. Could not write the NB OCR sidecar: {error}", file=sys.stderr)
        return
    report_ocr_result(result)


def main(*, version: str | None = None) -> int:
    if version is None:
        try:
            version = distribution_version("nb-dl")
        except PackageNotFoundError:
            pass
    try:
        args = parse_args(version=version)
        if args.batch_file is not None:
            return run_batch(args)
        return run_item(args)
    except KeyboardInterrupt:
        print("\nDownload cancelled.", file=sys.stderr)
        return 130


def run_batch(args: argparse.Namespace) -> int:
    try:
        lines = args.batch_file.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError) as error:
        print(f"Could not read batch file: {error}", file=sys.stderr)
        return 6

    entries = [(number, value) for number, line in enumerate(lines, 1)
               if (value := line.strip()) and not value.startswith("#")]
    if not entries:
        print("No items found in the batch file.", file=sys.stderr)
        return 6

    progress = build_progress_callback(args)
    succeeded: list[str] = []
    failed: list[str] = []
    for index, (number, item) in enumerate(entries, 1):
        if progress:
            progress("batch_item_start", {"current": index, "total": len(entries), "line": number})
        item_args = argparse.Namespace(**vars(args))
        item_args.item = item
        status = run_item(item_args)
        if status == 0:
            succeeded.append(str(number))
        else:
            failed.append(str(number))

    print(f"Batch complete: {len(succeeded)} succeeded, {len(failed)} failed.")
    for label, numbers in (("Succeeded", succeeded), ("Failed", failed)):
        if numbers:
            lines_label = "line" if len(numbers) == 1 else "lines"
            print(f"{label} on {lines_label} {', '.join(numbers)}.")
    return 6 if failed else 0


def run_item(args: argparse.Namespace) -> int:
    access: dict[str, object] = {}
    try:
        request = build_request(args)
        nb_ocr = request.output_format == "nb-ocr"
        if args.list_pages:
            item = resolve_item(
                request.item, timeout=request.timeout, quality=request.quality, include_text_only=nb_ocr,
                retries=request.retries,
            )
            print(f"Item: {item.title}")
            print(f"ID: {item.item_id}")
            print(f"Downloadable pages: {len(item.pages)}")
            print("reader_page\tmanifest_page\tlabel")
            for page in describe_selected_pages(item.pages):
                print(f"{page['reader_page']}\t{page['manifest_page']}\t{page['label']}")
            return 0

        plan = build_download_plan(request, match_search_text=args.start_page is None)
        access = plan.resolved.access
        for note in plan.search_notes:
            print(note, file=sys.stderr)

        if args.dry_run:
            print(f"Item: {plan.resolved.title}")
            print(f"ID: {plan.resolved.item_id}")
            print(f"Source: {source_url_for_plan(plan)}")
            print(f"Viewability: {plan.resolved.viewability}")
            if plan.resolved.access_allowed_from:
                print(f"Access allowed from: {plan.resolved.access_allowed_from}")
            print(f"Selected manifest pages: {len(plan.selected_pages)}")
            print(f"Output format: {plan.request.output_format}")
            print(f"Output target: {plan.output_target}")
            if args.with_ocr:
                print(f"NB OCR sidecar: {ocr_sidecar_plan(plan).output_target}")
            if nb_ocr or args.with_ocr:
                advertised_pages = sum(page.alto_url is not None for page in plan.selected_pages)
                print(f"Pages with an NB OCR link: {advertised_pages}")
            if not nb_ocr and plan.request.use_cache and plan.request.cache_dir:
                print(f"Cache root: {plan.request.cache_dir / plan.resolved.item_id}")
            if plan.request.downloads_dir:
                print(f"Downloads copy: {plan.request.downloads_dir / plan.output_target.name}")
            print("reader_page\tmanifest_page\tlabel")
            for page in describe_selected_pages(plan.selected_pages):
                print(f"{page['reader_page']}\t{page['manifest_page']}\t{page['label']}")
            return 0

        print(f"Item: {plan.resolved.title}")
        print(f"ID: {plan.resolved.item_id}")
        print(f"Viewability: {plan.resolved.viewability}")
        if plan.resolved.access_allowed_from:
            print(f"Access allowed from: {plan.resolved.access_allowed_from}")
        print(f"Manifest pages selected: {len(plan.selected_pages)}")
        if not nb_ocr:
            print(
                "Downloading images to: "
                f"{plan.request.image_dir or (plan.output_target if plan.request.output_format == 'images' else (plan.request.cache_dir / plan.resolved.item_id / 'pages' if plan.request.use_cache and plan.request.cache_dir else '[temporary directory]'))}"
            )

        progress = build_progress_callback(args)
        try:
            result = download_with_cookie_prompt(plan, progress=progress)
        except OutputExists as error:
            print(f"Skipped existing output: {error}")
            if args.with_ocr:
                write_ocr_sidecar(plan, progress)
            return 0
        if not nb_ocr:
            for page in describe_selected_pages(plan.selected_pages):
                print(f"Processed page {page['manifest_page']}: {page['label']}")

        if nb_ocr:
            report_ocr_result(result)
        elif result.plan.request.output_format == "pdf":
            print(f"Wrote PDF: {result.output_target}")
        elif result.plan.request.output_format == "cbz":
            print(f"Wrote CBZ: {result.output_target}")
        elif result.plan.request.output_format == "markdown":
            print(f"Wrote Markdown: {result.output_target}")
        else:
            print(f"Wrote images: {result.image_dir or result.output_target}")
        if result.reused_pages:
            print(f"Reused cached pages: {result.reused_pages}")
        if result.downloaded_pages:
            print(f"Downloaded pages: {result.downloaded_pages}")
        if result.reused_tiles:
            print(f"Reused cached tiles: {result.reused_tiles}")
        if result.downloaded_tiles:
            print(f"Downloaded tiles: {result.downloaded_tiles}")
        if result.cache_dir:
            print(f"Cache directory: {result.cache_dir}")
        if args.keep_images and result.image_dir and result.plan.request.output_format != "images":
            print(f"Kept images in: {result.image_dir}")
        if result.log_file:
            print(f"Log file: {result.log_file}")
        if result.downloads_target and result.downloads_target != result.output_target:
            print(f"Copied output to: {result.downloads_target}")
        if result.tile_fallback_failed_pages:
            pages = ", ".join(str(page) for page in result.tile_fallback_failed_pages)
            print(
                f"High-resolution tiles were unavailable for reader pages {pages}. "
                "The PDF uses the available full-page images for those pages.",
                file=sys.stderr,
            )
        if args.with_ocr:
            write_ocr_sidecar(result.plan, progress)
        return 0
    except urllib.error.HTTPError as error:
        error.close()
        if error.code == 404:
            print("NB returned HTTP 404. Check that the item link opens in your browser.", file=sys.stderr)
        elif error.code in {401, 403}:
            print(f"NB denied the item or manifest request (HTTP {error.code}). Check access in your browser.", file=sys.stderr)
        else:
            print(f"NB returned HTTP {error.code} while looking up the item or its pages.", file=sys.stderr)
        return 6
    except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException) as error:
        reason = error.reason if isinstance(error, urllib.error.URLError) else error
        print(f"Could not reach NB: {reason}. Check your connection and try again.", file=sys.stderr)
        return 6
    except OutputExists as error:
        print(f"Skipped existing output: {error}")
        return 0
    except OSError as error:
        print(f"Local file error: {error}. Check the output and log paths.", file=sys.stderr)
        return 6
    except (RuntimeError, ValueError) as error:
        print(str(error), file=sys.stderr)
        if "HTTP 403" in str(error):
            allowed_from = access.get("accessAllowedFrom")
            if allowed_from:
                print(
                    f"nb.no is blocking image delivery from this environment. "
                    f"Access allowed from: {allowed_from}.",
                    file=sys.stderr,
                )
        if isinstance(error, ImageAccessError):
            print("If the page opens while signed in, retry with a fresh NB_COOKIE or use an interactive terminal.", file=sys.stderr)
        return 6


if __name__ == "__main__":
    raise SystemExit(main())
