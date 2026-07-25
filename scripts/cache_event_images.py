#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import shutil
import sys
import time
from functools import cache
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urljoin, urlparse, urlunparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

try:
    from generate_archive_index import ArchiveError, load_config
except ModuleNotFoundError:
    from scripts.generate_archive_index import ArchiveError, load_config


USER_AGENT = "YamanashiEventArchiveBot/1.0 (+https://github.com/yuukis/yamanashi-event-archive)"
MAX_HTML_BYTES = 2 * 1024 * 1024
MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_INDEX_BYTES = 10 * 1024 * 1024
OUTPUT_MAX_WIDTH = 640
MANIFEST_VERSION = 2
WEB_ARCHIVE_HOST = "web.archive.org"
WEB_ARCHIVE_TIMEOUT = 60
WEB_ARCHIVE_RETRY_DELAY = 2
FORMAT_EXTENSIONS = {
    "JPEG": ".jpg",
    "PNG": ".png",
    "WEBP": ".webp",
    "GIF": ".gif",
    "AVIF": ".avif",
    "BMP": ".bmp",
    "TIFF": ".tiff",
}


@cache
def processing_fingerprint() -> str:
    hasher = hashlib.sha256()
    repository_root = Path(__file__).parent.parent
    paths = (
        repository_root / "image-processing-version.txt",
        repository_root / "requirements-image.txt",
    )
    for path in paths:
        try:
            hasher.update(path.read_bytes())
        except OSError as exc:
            raise ArchiveError(
                f"could not read image processing dependency {path}: {exc}"
            ) from exc
    return hasher.hexdigest()[:12]


class OgImageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.images: list[str] = []

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        if tag.lower() != "meta":
            return
        values = {key.lower(): value for key, value in attrs if value is not None}
        property_name = (values.get("property") or values.get("name") or "").lower()
        content = values.get("content")
        if property_name in {"og:image", "og:image:url", "og:image:secure_url"} and content:
            self.images.append(content.strip())


def validate_http_url(url: str, label: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ArchiveError(f"{label} must be an absolute HTTP(S) URL: {url}")
    hostname = parsed.hostname
    if hostname is None:
        raise ArchiveError(f"{label} must include a hostname: {url}")
    normalized_hostname = hostname.rstrip(".").lower()
    if normalized_hostname == "localhost" or normalized_hostname.endswith(
        ".localhost"
    ):
        raise ArchiveError(f"{label} must not target localhost: {url}")
    try:
        address = ipaddress.ip_address(normalized_hostname)
    except ValueError:
        address = None
    if address is not None and not address.is_global:
        raise ArchiveError(f"{label} must not target a non-global IP address: {url}")


def encode_http_url(url: str, label: str) -> str:
    validate_http_url(url, label)
    parsed = urlparse(url)
    hostname = parsed.hostname
    assert hostname is not None

    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        try:
            encoded_hostname = hostname.encode("idna").decode("ascii")
        except UnicodeError as exc:
            raise ArchiveError(f"{label} contains an invalid hostname: {url}") from exc
    else:
        encoded_hostname = address.compressed
        if address.version == 6:
            encoded_hostname = f"[{encoded_hostname}]"

    try:
        port = parsed.port
    except ValueError as exc:
        raise ArchiveError(f"{label} contains an invalid port: {url}") from exc

    userinfo = ""
    if parsed.username is not None:
        userinfo = quote(parsed.username, safe="")
        if parsed.password is not None:
            userinfo += ":" + quote(parsed.password, safe="")
        userinfo += "@"

    netloc = userinfo + encoded_hostname
    if port is not None:
        netloc += f":{port}"

    return urlunparse(
        (
            parsed.scheme,
            netloc,
            quote(parsed.path, safe="/%:@!$&'()*+,;=-._~"),
            quote(parsed.params, safe="/%:@!$&'()*+,;=-._~"),
            quote(parsed.query, safe="/?%:@!$&'()*+,;=-._~"),
            quote(parsed.fragment, safe="/?%:@!$&'()*+,;=-._~"),
        )
    )


class SafeRedirectHandler(HTTPRedirectHandler):
    def redirect_request(
        self,
        req: Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> Request | None:
        encoded_url = encode_http_url(newurl, "redirect URL")
        return super().redirect_request(req, fp, code, msg, headers, encoded_url)


def read_limited(response: Any, maximum: int, label: str) -> bytes:
    content_length = response.headers.get("Content-Length")
    if content_length:
        try:
            if int(content_length) > maximum:
                raise ArchiveError(f"{label} exceeds {maximum} bytes")
        except ValueError:
            pass
    data = response.read(maximum + 1)
    if len(data) > maximum:
        raise ArchiveError(f"{label} exceeds {maximum} bytes")
    return data


def is_timeout_error(exc: BaseException) -> bool:
    if isinstance(exc, HTTPError):
        return False
    reason = exc.reason if isinstance(exc, URLError) else exc
    return isinstance(reason, TimeoutError) or "timed out" in str(reason).lower()


def request_bytes(url: str, maximum: int, label: str, timeout: float) -> tuple[bytes, str]:
    encoded_url = encode_http_url(url, label)
    hostname = (urlparse(encoded_url).hostname or "").rstrip(".").lower()
    is_web_archive = hostname == WEB_ARCHIVE_HOST
    request_timeout = max(timeout, WEB_ARCHIVE_TIMEOUT) if is_web_archive else timeout
    request = Request(
        encoded_url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,image/*;q=0.9,*/*;q=0.1",
        },
    )
    attempts = 2 if is_web_archive else 1
    for attempt in range(attempts):
        try:
            opener = build_opener(SafeRedirectHandler())
            with opener.open(request, timeout=request_timeout) as response:
                final_url = response.geturl()
                validate_http_url(final_url, f"redirected {label}")
                return read_limited(response, maximum, label), final_url
        except (TimeoutError, URLError) as exc:
            if attempt + 1 == attempts or not is_timeout_error(exc):
                raise
            print(
                f"warning: {label} timed out; retrying Web Archive request",
                file=sys.stderr,
            )
            time.sleep(WEB_ARCHIVE_RETRY_DELAY)
    raise AssertionError("unreachable")


def find_og_image(html: bytes, page_url: str) -> str:
    parser = OgImageParser()
    parser.feed(html.decode("utf-8", errors="replace"))
    if not parser.images:
        raise ArchiveError("OGP image was not found")
    image_url = urljoin(page_url, parser.images[0])
    validate_http_url(image_url, "OGP image URL")
    return image_url


def render_image(image_bytes: bytes, destination_stem: Path) -> Path:
    try:
        from PIL import Image, ImageOps, UnidentifiedImageError
    except ImportError as exc:
        raise ArchiveError("Pillow is required: python -m pip install Pillow") from exc

    try:
        with Image.open(BytesIO(image_bytes)) as source:
            source_format = (source.format or "").upper()
            extension = FORMAT_EXTENSIONS.get(source_format)
            if extension is None:
                raise ArchiveError(
                    f"unsupported OGP image format: {source_format or 'unknown'}"
                )

            source.seek(0)
            image = ImageOps.exif_transpose(source)
            if image.width > OUTPUT_MAX_WIDTH:
                height = max(1, round(image.height * OUTPUT_MAX_WIDTH / image.width))
                image = image.resize(
                    (OUTPUT_MAX_WIDTH, height), Image.Resampling.LANCZOS
                )

            destination = destination_stem.with_suffix(extension)
            destination.parent.mkdir(parents=True, exist_ok=True)
            if source_format == "JPEG":
                image.convert("RGB").save(
                    destination,
                    source_format,
                    quality=85,
                    optimize=True,
                    progressive=True,
                )
            elif source_format == "WEBP":
                image.save(destination, source_format, quality=85, method=6)
            elif source_format == "AVIF":
                image.save(destination, source_format, quality=85)
            elif source_format in {"PNG", "GIF"}:
                image.save(destination, source_format, optimize=True)
            else:
                image.save(destination, source_format)
            return destination
    except ArchiveError:
        raise
    except (
        OSError,
        ValueError,
        UnidentifiedImageError,
        Image.DecompressionBombError,
    ) as exc:
        raise ArchiveError(f"downloaded OGP image is invalid: {exc}") from exc


def image_stem(uid: str) -> str:
    return hashlib.sha256(uid.encode("utf-8")).hexdigest()[:24]


def legacy_image_stem(event_url: str) -> str:
    return hashlib.sha256(event_url.encode("utf-8")).hexdigest()[:24]


def is_published_image_filename(filename: str) -> bool:
    path = Path(filename)
    stem = path.stem
    stem_parts = stem.split("-")
    stable_stem = (
        len(stem) == 24
        and all(character in "0123456789abcdef" for character in stem)
    )
    legacy_stem = (
        len(stem_parts) == 2
        and len(stem_parts[0]) == 24
        and len(stem_parts[1]) == 12
        and all(
            character in "0123456789abcdef"
            for character in "".join(stem_parts)
        )
    )
    return (
        path.name == filename
        and (stable_stem or legacy_stem)
        and path.suffix.lower() in FORMAT_EXTENSIONS.values()
    )


def fetch_and_render(
    event_url: str, destination_stem: Path, timeout: float
) -> tuple[str, Path]:
    html, final_page_url = request_bytes(
        event_url, MAX_HTML_BYTES, "event page", timeout
    )
    og_image_url = find_og_image(html, final_page_url)
    image_bytes, _ = request_bytes(
        og_image_url, MAX_IMAGE_BYTES, "OGP image", timeout
    )
    destination = render_image(image_bytes, destination_stem)
    return og_image_url, destination


def load_manifest(path: Path) -> dict[str, Any]:
    empty_manifest = {"version": MANIFEST_VERSION, "events": {}}
    if not path.exists():
        return empty_manifest
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(
            f"warning: ignoring unreadable image cache manifest {path}: {exc}",
            file=sys.stderr,
        )
        return empty_manifest
    if (
        not isinstance(manifest, dict)
        or manifest.get("version") != MANIFEST_VERSION
        or not isinstance(manifest.get("events"), dict)
    ):
        print(
            f"warning: ignoring unsupported image cache manifest {path}",
            file=sys.stderr,
        )
        return empty_manifest
    return manifest


def validate_index_events(index: Any, label: str) -> list[dict[str, Any]]:
    if not isinstance(index, dict):
        raise ArchiveError(f"{label} root must be an object")
    events = index.get("events")
    if not isinstance(events, list):
        raise ArchiveError(f"{label}.events must be an array")
    if not all(isinstance(event, dict) for event in events):
        raise ArchiveError(f"{label}.events must contain only objects")
    for position, event in enumerate(events):
        for field in ("uid", "event_url"):
            value = event.get(field)
            if not isinstance(value, str) or not value.strip():
                raise ArchiveError(
                    f"{label}.events[{position}].{field} "
                    "must be a non-empty string"
                )
    return events


def load_deployed_events(pages_base_url: str, timeout: float) -> dict[str, Any]:
    try:
        data, _ = request_bytes(
            f"{pages_base_url}/index.json",
            MAX_INDEX_BYTES,
            "deployed archive index",
            timeout,
        )
        index = json.loads(data)
        events = validate_index_events(index, "deployed archive index")
        return {
            event["uid"]: event
            for event in events
        }
    except (
        ArchiveError,
        HTTPError,
        URLError,
        TimeoutError,
        OSError,
        json.JSONDecodeError,
    ):
        return {}


def deployed_filename(
    event: dict[str, Any],
    uid: str,
    event_url: str,
    pages_base_url: str,
) -> str | None:
    if event.get("event_url") != event_url:
        return None
    image_url = event.get("image_url")
    expected_prefix = f"{pages_base_url}/assets/events/"
    if not isinstance(image_url, str) or not image_url.startswith(expected_prefix):
        return None
    parsed_image_url = urlparse(image_url)
    filename = Path(parsed_image_url.path).name
    if not is_published_image_filename(filename):
        return None
    filename_stem = Path(filename).stem
    if filename_stem == image_stem(uid):
        versions = parse_qs(parsed_image_url.query).get("v", [])
        version_parts = versions[0].split("-") if len(versions) == 1 else []
        if (
            len(version_parts) == 2
            and version_parts[0] == processing_fingerprint()
            and len(version_parts[1]) == 12
            and all(
                character in "0123456789abcdef"
                for character in version_parts[1]
            )
        ):
            return filename
        return None
    legacy_prefix = f"{legacy_image_stem(event_url)}-"
    if filename_stem.startswith(legacy_prefix):
        return filename
    return None


def parse_fetch_uids(raw: str | None) -> set[str] | None:
    if raw is None or not raw.strip():
        return None
    return {
        uid
        for value in raw.replace(",", " ").split()
        if (uid := value.strip())
    }


def fetch_into_cache(
    uid: str,
    event_url: str,
    cache_assets: Path,
    timeout: float,
) -> tuple[str, Path]:
    image_name = image_stem(uid)
    staging_directory = cache_assets / ".staging"
    staging_stem = staging_directory / image_name
    try:
        source_image_url, staged_path = fetch_and_render(
            event_url, staging_stem, timeout
        )
        cached_path = cache_assets / staged_path.name
        cached_path.parent.mkdir(parents=True, exist_ok=True)
        staged_path.replace(cached_path)
        return source_image_url, cached_path
    finally:
        try:
            staged_paths = list(staging_directory.glob(f"{image_name}.*"))
        except OSError as exc:
            print(
                f"warning: could not inspect image staging directory: {exc}",
                file=sys.stderr,
            )
        else:
            for path in staged_paths:
                try:
                    path.unlink()
                except OSError as exc:
                    print(
                        f"warning: could not remove staged image {path}: {exc}",
                        file=sys.stderr,
                    )


def cache_event_images(args: argparse.Namespace) -> dict[str, int]:
    index = json.loads(args.index.read_text(encoding="utf-8"))
    events = validate_index_events(index, "archive index")
    fetch_uids = parse_fetch_uids(getattr(args, "fetch_uids", None))
    if fetch_uids is not None:
        known_uids = {event["uid"] for event in events}
        unknown_uids = sorted(fetch_uids - known_uids)
        if unknown_uids:
            raise ArchiveError(
                "unknown --fetch-uids: " + ", ".join(unknown_uids)
            )
        print(f"Targeted image refetch: {len(fetch_uids)} events")

    config = load_config(args.config)
    pages_base_url = (args.pages_base_url or config.get("pages_url") or "").rstrip("/")
    validate_http_url(pages_base_url, "Pages base URL")

    manifest = load_manifest(args.cache / "manifest.json")
    cached_events = manifest["events"]
    next_events: dict[str, dict[str, str]] = {}
    cache_assets = args.cache / "assets"
    cache_assets.mkdir(parents=True, exist_ok=True)
    output_assets = args.output_assets
    output_assets.mkdir(parents=True, exist_ok=True)

    counts = {
        "cached": 0,
        "restored": 0,
        "fetched": 0,
        "failed": 0,
        "missing": 0,
    }
    deployed_events: dict[str, Any] | None = None

    for event in events:
        uid = event["uid"]
        event_url = str(event["event_url"])
        cached = cached_events.get(uid)
        entry: dict[str, str] | None = None
        entry_origin: str | None = None
        fetched_this_event = False
        filename = cached.get("filename") if isinstance(cached, dict) else None
        cached_path = cache_assets / filename if isinstance(filename, str) else None

        if (
            isinstance(cached, dict)
            and cached.get("event_url") == event_url
            and cached.get("processing_fingerprint") == processing_fingerprint()
            and isinstance(filename, str)
            and Path(filename).stem == image_stem(uid)
            and is_published_image_filename(filename)
            and cached_path is not None
            and cached_path.is_file()
        ):
            entry = cached
            entry_origin = "cached"

        if entry is None:
            if deployed_events is None:
                deployed_events = load_deployed_events(pages_base_url, args.timeout)
            deployed_source_filename = deployed_filename(
                deployed_events.get(uid, {}), uid, event_url, pages_base_url
            )
            try:
                if deployed_source_filename is None:
                    raise ArchiveError("deployed event image was not found")
                deployed_source_path = cache_assets / deployed_source_filename
                if not deployed_source_path.is_file():
                    deployed_url = (
                        f"{pages_base_url}/assets/events/"
                        f"{deployed_source_filename}"
                    )
                    deployed_image, _ = request_bytes(
                        deployed_url,
                        MAX_IMAGE_BYTES,
                        "deployed event image",
                        args.timeout,
                    )
                    deployed_source_path.write_bytes(deployed_image)
                filename = (
                    f"{image_stem(uid)}"
                    f"{Path(deployed_source_filename).suffix.lower()}"
                )
                cached_path = cache_assets / filename
                if cached_path != deployed_source_path:
                    shutil.copy2(deployed_source_path, cached_path)
                entry = {
                    "event_url": event_url,
                    "filename": filename,
                    "processing_fingerprint": processing_fingerprint(),
                }
                entry_origin = "restored"
            except (ArchiveError, HTTPError, URLError, TimeoutError, OSError):
                pass

        if fetch_uids is None:
            should_fetch = entry is None
        else:
            should_fetch = uid in fetch_uids

        if should_fetch:
            try:
                source_image_url, fetched_path = fetch_into_cache(
                    uid,
                    event_url,
                    cache_assets,
                    args.timeout,
                )
                cached_path = fetched_path
                filename = fetched_path.name
                entry = {
                    "event_url": event_url,
                    "filename": filename,
                    "source_image_url": source_image_url,
                    "processing_fingerprint": processing_fingerprint(),
                }
                entry_origin = "fetched"
                fetched_this_event = True
            except (
                ArchiveError,
                HTTPError,
                URLError,
                TimeoutError,
                OSError,
                UnicodeError,
            ) as exc:
                counts["failed"] += 1
                suffix = " (keeping existing image)" if entry is not None else ""
                print(f"warning: {uid}: {exc}{suffix}", file=sys.stderr)

        if entry is None:
            if fetch_uids is not None and not should_fetch:
                counts["missing"] += 1
                print(
                    f"warning: {uid}: no cached or deployed image; "
                    "source fetch skipped because UID was not targeted",
                    file=sys.stderr,
                )
            event["image_url"] = None
            continue

        assert entry_origin is not None
        counts[entry_origin] += 1
        next_events[uid] = entry
        assert isinstance(filename, str)
        assert cached_path is not None
        content_fingerprint = hashlib.sha256(cached_path.read_bytes()).hexdigest()[:12]
        event["image_url"] = (
            f"{pages_base_url}/assets/events/{filename}"
            f"?v={processing_fingerprint()}-{content_fingerprint}"
        )

        if args.delay and fetched_this_event:
            time.sleep(args.delay)

    published_filenames: set[str] = set()
    for path in cache_assets.iterdir():
        if path.is_file() and is_published_image_filename(path.name):
            shutil.copy2(path, output_assets / path.name)
            published_filenames.add(path.name)

    for path in output_assets.iterdir():
        if (
            path.is_file()
            and path.suffix.lower() in FORMAT_EXTENSIONS.values()
            and path.name not in published_filenames
        ):
            path.unlink()

    args.cache.mkdir(parents=True, exist_ok=True)
    (args.cache / "manifest.json").write_text(
        json.dumps(
            {"version": MANIFEST_VERSION, "events": next_events},
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    args.index.write_text(
        json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return counts


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Cache event OGP images and add their GitHub Pages URLs to index.json."
    )
    parser.add_argument("--index", type=Path, default=Path("public/index.json"))
    parser.add_argument("--config", type=Path, default=Path("archive.yaml"))
    parser.add_argument("--cache", type=Path, default=Path(".cache/event-images"))
    parser.add_argument(
        "--output-assets", type=Path, default=Path("public/assets/events")
    )
    parser.add_argument("--pages-base-url")
    parser.add_argument("--timeout", type=float, default=20)
    parser.add_argument("--delay", type=float, default=0)
    parser.add_argument(
        "--fetch-uids",
        help=(
            "Comma-, space-, or newline-separated event UIDs to refetch. "
            "Other events only reuse cached or deployed images."
        ),
    )
    parser.add_argument("--fail-on-error", action="store_true")
    args = parser.parse_args()

    try:
        counts = cache_event_images(args)
    except (
        ArchiveError,
        OSError,
        UnicodeError,
        json.JSONDecodeError,
        KeyError,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(
        "Event images: "
        f"{counts['cached']} cached, {counts['restored']} restored from Pages, "
        f"{counts['fetched']} fetched, "
        f"{counts['failed']} failed, {counts['missing']} missing outside target"
    )
    return 1 if args.fail_on_error and counts["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
