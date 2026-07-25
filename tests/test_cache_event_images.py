import json
import tempfile
import unittest
from argparse import Namespace
from io import StringIO
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.error import URLError
from urllib.request import Request

from scripts.cache_event_images import (
    cache_event_images,
    deployed_filename,
    encode_http_url,
    fetch_into_cache,
    find_og_image,
    image_stem,
    legacy_image_stem,
    load_deployed_events,
    load_manifest,
    parse_fetch_uids,
    processing_fingerprint,
    request_bytes,
    render_image,
    SafeRedirectHandler,
    validate_http_url,
    validate_index_events,
)
from scripts.generate_archive_index import ArchiveError

try:
    from PIL import Image

    PILLOW_AVAILABLE = True
except ImportError:
    PILLOW_AVAILABLE = False


class CacheEventImagesTest(unittest.TestCase):
    def test_finds_relative_og_image(self):
        html = b"""
        <html><head>
        <meta property="og:image" content="../images/event.png">
        </head></html>
        """

        self.assertEqual(
            find_og_image(html, "https://example.com/events/1/"),
            "https://example.com/events/images/event.png",
        )

    def test_reuses_cached_image_without_fetching(self):
        root = Path(tempfile.mkdtemp())
        cache = root / "cache"
        cache_assets = cache / "assets"
        cache_assets.mkdir(parents=True)
        output_assets = root / "public/assets/events"
        index_path = root / "public/index.json"
        index_path.parent.mkdir(parents=True, exist_ok=True)
        config_path = root / "archive.yaml"

        uid = "example-2026-01-01-001@example"
        event_url = "https://example.com/events/1"
        filename = image_stem(uid) + ".png"
        (cache_assets / filename).write_bytes(b"cached-jpeg")
        (cache / "manifest.json").write_text(
            json.dumps(
                {
                    "version": 2,
                    "events": {
                        uid: {
                            "event_url": event_url,
                            "filename": filename,
                            "source_image_url": "https://example.com/ogp.jpg",
                            "processing_fingerprint": processing_fingerprint(),
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        index_path.write_text(
            json.dumps({"events": [{"uid": uid, "event_url": event_url}]}),
            encoding="utf-8",
        )
        config_path.write_text(
            "pages_url: https://owner.github.io/archive\n", encoding="utf-8"
        )

        counts = cache_event_images(
            Namespace(
                index=index_path,
                config=config_path,
                cache=cache,
                output_assets=output_assets,
                pages_base_url=None,
                timeout=1,
                delay=0,
            )
        )

        index = json.loads(index_path.read_text(encoding="utf-8"))
        self.assertEqual(
            counts,
            {
                "cached": 1,
                "restored": 0,
                "fetched": 0,
                "failed": 0,
                "missing": 0,
            },
        )
        self.assertEqual(
            index["events"][0]["image_url"].split("?")[0],
            f"https://owner.github.io/archive/assets/events/{filename}",
        )
        self.assertIn(f"?v={processing_fingerprint()}-", index["events"][0]["image_url"])
        self.assertEqual((output_assets / filename).read_bytes(), b"cached-jpeg")

    def test_image_filename_is_stable_for_uid(self):
        uid = "example-2026-01-01-001@example"

        self.assertEqual(
            image_stem(uid),
            "218111c8d882882e194249ee",
        )

    def test_accepts_deployed_image_for_current_processing_version(self):
        uid = "example-2026-01-01-001@example"
        event_url = "https://example.com/events/1"
        filename = image_stem(uid) + ".png"
        pages_base_url = "https://owner.github.io/archive"
        event = {
            "uid": uid,
            "event_url": event_url,
            "image_url": (
                f"{pages_base_url}/assets/events/{filename}"
                f"?v={processing_fingerprint()}-0123456789ab"
            ),
        }

        self.assertEqual(
            deployed_filename(event, uid, event_url, pages_base_url),
            filename,
        )
        event["image_url"] = (
            f"{pages_base_url}/assets/events/{filename}"
            "?v=old-processing-0123456789ab"
        )
        self.assertIsNone(
            deployed_filename(event, uid, event_url, pages_base_url)
        )
        legacy_filename = (
            f"{legacy_image_stem(event_url)}-0123456789ab.png"
        )
        event["image_url"] = (
            f"{pages_base_url}/assets/events/{legacy_filename}"
        )
        self.assertEqual(
            deployed_filename(event, uid, event_url, pages_base_url),
            legacy_filename,
        )

    def test_restores_stable_image_from_pages_when_cache_is_empty(self):
        root = Path(tempfile.mkdtemp())
        index_path = root / "public/index.json"
        index_path.parent.mkdir(parents=True)
        config_path = root / "archive.yaml"
        config_path.write_text(
            "pages_url: https://owner.github.io/archive\n", encoding="utf-8"
        )
        uid = "example-2026-01-01-001@example"
        event_url = "https://example.com/events/1"
        filename = image_stem(uid) + ".png"
        pages_base_url = "https://owner.github.io/archive"
        deployed_event = {
            "uid": uid,
            "event_url": event_url,
            "image_url": (
                f"{pages_base_url}/assets/events/{filename}"
                f"?v={processing_fingerprint()}-0123456789ab"
            ),
        }
        index_path.write_text(
            json.dumps({"events": [{"uid": uid, "event_url": event_url}]}),
            encoding="utf-8",
        )

        with (
            patch(
                "scripts.cache_event_images.load_deployed_events",
                return_value={uid: deployed_event},
            ),
            patch(
                "scripts.cache_event_images.request_bytes",
                return_value=(b"deployed-image", deployed_event["image_url"]),
            ) as request,
            patch("scripts.cache_event_images.fetch_and_render") as fetch,
        ):
            counts = cache_event_images(
                Namespace(
                    index=index_path,
                    config=config_path,
                    cache=root / "cache",
                    output_assets=root / "public/assets/events",
                    pages_base_url=None,
                    timeout=1,
                    delay=0,
                )
            )

        index = json.loads(index_path.read_text(encoding="utf-8"))
        self.assertEqual(
            counts,
            {
                "cached": 0,
                "restored": 1,
                "fetched": 0,
                "failed": 0,
                "missing": 0,
            },
        )
        request.assert_called_once()
        fetch.assert_not_called()
        self.assertEqual(
            (root / "public/assets/events" / filename).read_bytes(),
            b"deployed-image",
        )
        self.assertEqual(
            index["events"][0]["image_url"].split("?")[0],
            f"{pages_base_url}/assets/events/{filename}",
        )

    def test_migrates_deployed_legacy_image_without_source_refetch(self):
        root = Path(tempfile.mkdtemp())
        index_path = root / "public/index.json"
        index_path.parent.mkdir(parents=True)
        config_path = root / "archive.yaml"
        config_path.write_text(
            "pages_url: https://owner.github.io/archive\n", encoding="utf-8"
        )
        uid = "example-2026-01-01-001@example"
        event_url = "https://example.com/events/1"
        stable_filename = image_stem(uid) + ".png"
        legacy_filename = (
            f"{legacy_image_stem(event_url)}-0123456789ab.png"
        )
        pages_base_url = "https://owner.github.io/archive"
        deployed_event = {
            "uid": uid,
            "event_url": event_url,
            "image_url": (
                f"{pages_base_url}/assets/events/{legacy_filename}"
            ),
        }
        index_path.write_text(
            json.dumps({"events": [{"uid": uid, "event_url": event_url}]}),
            encoding="utf-8",
        )

        with (
            patch(
                "scripts.cache_event_images.load_deployed_events",
                return_value={uid: deployed_event},
            ),
            patch(
                "scripts.cache_event_images.request_bytes",
                return_value=(b"legacy-image", deployed_event["image_url"]),
            ),
            patch("scripts.cache_event_images.fetch_and_render") as fetch,
        ):
            counts = cache_event_images(
                Namespace(
                    index=index_path,
                    config=config_path,
                    cache=root / "cache",
                    output_assets=root / "public/assets/events",
                    pages_base_url=None,
                    timeout=1,
                    delay=0,
                )
            )

        output_assets = root / "public/assets/events"
        index = json.loads(index_path.read_text(encoding="utf-8"))
        self.assertEqual(counts["restored"], 1)
        self.assertEqual(counts["fetched"], 0)
        fetch.assert_not_called()
        self.assertEqual(
            (output_assets / stable_filename).read_bytes(),
            b"legacy-image",
        )
        self.assertEqual(
            (output_assets / legacy_filename).read_bytes(),
            b"legacy-image",
        )
        self.assertEqual(
            index["events"][0]["image_url"].split("?")[0],
            f"{pages_base_url}/assets/events/{stable_filename}",
        )

    def test_parses_fetch_uids(self):
        self.assertIsNone(parse_fetch_uids(None))
        self.assertIsNone(parse_fetch_uids("  \n"))
        self.assertEqual(
            parse_fetch_uids("event-1, event-2\nevent-1"),
            {"event-1", "event-2"},
        )

    def test_rejects_unknown_fetch_uid(self):
        root = Path(tempfile.mkdtemp())
        index_path = root / "index.json"
        index_path.write_text(
            json.dumps(
                {
                    "events": [
                        {
                            "uid": "known-2026-01-01-001@example",
                            "event_url": "https://example.com/events/known",
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )

        with self.assertRaisesRegex(
            ArchiveError, r"unknown --fetch-uids: missing@example"
        ):
            cache_event_images(
                Namespace(
                    index=index_path,
                    config=root / "missing-config.yaml",
                    cache=root / "cache",
                    output_assets=root / "output",
                    pages_base_url=None,
                    timeout=1,
                    delay=0,
                    fetch_uids="missing@example",
                )
            )

    def test_staging_cleanup_failure_does_not_fail_fetch(self):
        root = Path(tempfile.mkdtemp())
        cache_assets = root / "cache/assets"
        event_url = "https://example.com/events/target"

        def fake_fetch(
            requested_url: str, destination_stem: Path, timeout: float
        ) -> tuple[str, Path]:
            self.assertEqual(requested_url, event_url)
            destination_stem.parent.mkdir(parents=True)
            staged_path = destination_stem.with_suffix(".webp")
            staged_path.write_bytes(b"new-image")
            destination_stem.with_suffix(".png").write_bytes(b"stale-image")
            return "https://example.com/target.webp", staged_path

        original_unlink = Path.unlink

        def fail_staging_cleanup(path: Path, *args, **kwargs):
            if path.parent.name == ".staging":
                raise OSError("read-only staging directory")
            return original_unlink(path, *args, **kwargs)

        with (
            patch(
                "scripts.cache_event_images.fetch_and_render",
                side_effect=fake_fetch,
            ),
            patch.object(Path, "unlink", new=fail_staging_cleanup),
            patch("sys.stderr", new_callable=StringIO) as stderr,
        ):
            source_url, cached_path = fetch_into_cache(
                "target-2026-01-01-001@example",
                event_url,
                cache_assets,
                timeout=1,
            )

        self.assertEqual(source_url, "https://example.com/target.webp")
        self.assertEqual(cached_path.read_bytes(), b"new-image")
        self.assertIn("could not remove staged image", stderr.getvalue())

    def test_refetches_only_targeted_uid_and_reuses_other_cache(self):
        root = Path(tempfile.mkdtemp())
        cache = root / "cache"
        cache_assets = cache / "assets"
        cache_assets.mkdir(parents=True)
        output_assets = root / "public/assets/events"
        index_path = root / "public/index.json"
        index_path.parent.mkdir(parents=True)
        config_path = root / "archive.yaml"
        config_path.write_text(
            "pages_url: https://owner.github.io/archive\n", encoding="utf-8"
        )

        target_uid = "target-2026-01-01-001@example"
        other_uid = "other-2026-01-01-001@example"
        target_url = "https://example.com/events/target"
        other_url = "https://example.com/events/other"
        target_filename = image_stem(target_uid) + ".png"
        other_filename = image_stem(other_uid) + ".png"
        (cache_assets / target_filename).write_bytes(b"old-target")
        (cache_assets / other_filename).write_bytes(b"old-other")
        (cache / "manifest.json").write_text(
            json.dumps(
                {
                    "version": 2,
                    "events": {
                        target_uid: {
                            "event_url": target_url,
                            "filename": target_filename,
                            "processing_fingerprint": processing_fingerprint(),
                        },
                        other_uid: {
                            "event_url": other_url,
                            "filename": other_filename,
                            "processing_fingerprint": processing_fingerprint(),
                        },
                    },
                }
            ),
            encoding="utf-8",
        )
        index_path.write_text(
            json.dumps(
                {
                    "events": [
                        {"uid": target_uid, "event_url": target_url},
                        {"uid": other_uid, "event_url": other_url},
                    ]
                }
            ),
            encoding="utf-8",
        )

        def fake_fetch(
            event_url: str, destination_stem: Path, timeout: float
        ) -> tuple[str, Path]:
            self.assertEqual(event_url, target_url)
            destination = destination_stem.with_suffix(".webp")
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(b"new-target")
            return "https://example.com/target.webp", destination

        with patch(
            "scripts.cache_event_images.fetch_and_render",
            side_effect=fake_fetch,
        ) as fetch:
            counts = cache_event_images(
                Namespace(
                    index=index_path,
                    config=config_path,
                    cache=cache,
                    output_assets=output_assets,
                    pages_base_url=None,
                    timeout=1,
                    delay=0,
                    fetch_uids=target_uid,
                )
            )

        index = json.loads(index_path.read_text(encoding="utf-8"))
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(
            counts,
            {
                "cached": 1,
                "restored": 0,
                "fetched": 1,
                "failed": 0,
                "missing": 0,
            },
        )
        self.assertTrue(index["events"][0]["image_url"].split("?")[0].endswith(".webp"))
        self.assertTrue(index["events"][1]["image_url"].split("?")[0].endswith(".png"))
        self.assertEqual(
            (output_assets / (image_stem(target_uid) + ".webp")).read_bytes(),
            b"new-target",
        )
        self.assertEqual(
            (output_assets / target_filename).read_bytes(),
            b"old-target",
        )
        self.assertEqual(
            (output_assets / other_filename).read_bytes(),
            b"old-other",
        )

    def test_targeted_refetch_failure_keeps_existing_image(self):
        root = Path(tempfile.mkdtemp())
        cache = root / "cache"
        cache_assets = cache / "assets"
        cache_assets.mkdir(parents=True)
        output_assets = root / "public/assets/events"
        index_path = root / "public/index.json"
        index_path.parent.mkdir(parents=True)
        config_path = root / "archive.yaml"
        config_path.write_text(
            "pages_url: https://owner.github.io/archive\n", encoding="utf-8"
        )
        uid = "target-2026-01-01-001@example"
        event_url = "https://example.com/events/target"
        filename = image_stem(uid) + ".png"
        (cache_assets / filename).write_bytes(b"existing")
        (cache / "manifest.json").write_text(
            json.dumps(
                {
                    "version": 2,
                    "events": {
                        uid: {
                            "event_url": event_url,
                            "filename": filename,
                            "processing_fingerprint": processing_fingerprint(),
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        index_path.write_text(
            json.dumps({"events": [{"uid": uid, "event_url": event_url}]}),
            encoding="utf-8",
        )

        with (
            patch(
                "scripts.cache_event_images.fetch_and_render",
                side_effect=TimeoutError("timed out"),
            ),
            patch("sys.stderr"),
        ):
            counts = cache_event_images(
                Namespace(
                    index=index_path,
                    config=config_path,
                    cache=cache,
                    output_assets=output_assets,
                    pages_base_url=None,
                    timeout=1,
                    delay=0,
                    fetch_uids=uid,
                )
            )

        index = json.loads(index_path.read_text(encoding="utf-8"))
        self.assertEqual(
            counts,
            {
                "cached": 1,
                "restored": 0,
                "fetched": 0,
                "failed": 1,
                "missing": 0,
            },
        )
        self.assertTrue(index["events"][0]["image_url"].split("?")[0].endswith(filename))
        self.assertEqual((output_assets / filename).read_bytes(), b"existing")

    def test_reports_non_targeted_event_without_reusable_image_as_missing(self):
        root = Path(tempfile.mkdtemp())
        index_path = root / "public/index.json"
        index_path.parent.mkdir(parents=True)
        config_path = root / "archive.yaml"
        config_path.write_text(
            "pages_url: https://owner.github.io/archive\n", encoding="utf-8"
        )
        target_uid = "target-2026-01-01-001@example"
        other_uid = "other-2026-01-01-001@example"
        target_url = "https://example.com/events/target"
        index_path.write_text(
            json.dumps(
                {
                    "events": [
                        {"uid": target_uid, "event_url": target_url},
                        {
                            "uid": other_uid,
                            "event_url": "https://example.com/events/other",
                        },
                    ]
                }
            ),
            encoding="utf-8",
        )

        def fake_fetch(
            requested_url: str, destination_stem: Path, timeout: float
        ) -> tuple[str, Path]:
            self.assertEqual(requested_url, target_url)
            destination_stem.parent.mkdir(parents=True)
            destination = destination_stem.with_suffix(".png")
            destination.write_bytes(b"target-image")
            return "https://example.com/target.png", destination

        with (
            patch(
                "scripts.cache_event_images.load_deployed_events",
                return_value={},
            ),
            patch(
                "scripts.cache_event_images.fetch_and_render",
                side_effect=fake_fetch,
            ) as fetch,
            patch("sys.stderr", new_callable=StringIO) as stderr,
        ):
            counts = cache_event_images(
                Namespace(
                    index=index_path,
                    config=config_path,
                    cache=root / "cache",
                    output_assets=root / "public/assets/events",
                    pages_base_url=None,
                    timeout=1,
                    delay=0,
                    fetch_uids=target_uid,
                )
            )

        index = json.loads(index_path.read_text(encoding="utf-8"))
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(
            counts,
            {
                "cached": 0,
                "restored": 0,
                "fetched": 1,
                "failed": 0,
                "missing": 1,
            },
        )
        self.assertIsNotNone(index["events"][0]["image_url"])
        self.assertIsNone(index["events"][1]["image_url"])
        self.assertIn(other_uid, stderr.getvalue())
        self.assertIn("source fetch skipped", stderr.getvalue())

    def test_invalid_deployed_index_falls_back_to_empty_events(self):
        with patch(
            "scripts.cache_event_images.request_bytes",
            return_value=(b"[]", "https://owner.github.io/archive/index.json"),
        ):
            self.assertEqual(
                load_deployed_events("https://owner.github.io/archive", timeout=1),
                {},
            )

    def test_rejects_invalid_local_index_shape(self):
        root = Path(tempfile.mkdtemp())
        index_path = root / "public/index.json"
        index_path.parent.mkdir(parents=True)
        index_path.write_text("[]", encoding="utf-8")
        config_path = root / "archive.yaml"
        config_path.write_text(
            "pages_url: https://owner.github.io/archive\n", encoding="utf-8"
        )

        with self.assertRaisesRegex(ArchiveError, "archive index root must be an object"):
            cache_event_images(
                Namespace(
                    index=index_path,
                    config=config_path,
                    cache=root / "cache",
                    output_assets=root / "public/assets/events",
                    pages_base_url=None,
                    timeout=1,
                    delay=0,
                )
            )

    def test_rejects_event_without_required_fields(self):
        with self.assertRaisesRegex(
            ArchiveError,
            r"archive index\.events\[0\]\.uid must be a non-empty string",
        ):
            validate_index_events(
                {"events": [{"event_url": "https://example.com/events/1"}]},
                "archive index",
            )

    def test_reports_processing_dependency_read_error(self):
        processing_fingerprint.cache_clear()
        try:
            with patch.object(Path, "read_bytes", side_effect=OSError("denied")):
                with self.assertRaisesRegex(
                    ArchiveError, "could not read image processing dependency"
                ):
                    processing_fingerprint()
        finally:
            processing_fingerprint.cache_clear()

    def test_rejects_local_and_non_global_ip_urls(self):
        rejected_urls = [
            "http://localhost/event",
            "http://images.localhost/event.png",
            "http://127.0.0.1/event",
            "http://10.0.0.1/event",
            "http://169.254.169.254/latest/meta-data",
            "http://[::1]/event",
        ]

        for url in rejected_urls:
            with self.subTest(url=url):
                with self.assertRaises(ArchiveError):
                    validate_http_url(url, "test URL")

        validate_http_url("https://example.com/event", "test URL")
        validate_http_url("https://8.8.8.8/event", "test URL")

    def test_rejects_non_global_redirect_before_following(self):
        handler = SafeRedirectHandler()
        with self.assertRaisesRegex(ArchiveError, "redirect URL must not target"):
            handler.redirect_request(
                Request("https://example.com/event"),
                None,
                302,
                "Found",
                {},
                "http://127.0.0.1/internal",
            )

    def test_encodes_non_ascii_image_url_without_double_encoding(self):
        url = (
            "https://web.archive.org/web/20211024073139im_/"
            "http://yama-web.com/uploads/名称未設定-4.jpg"
            "?label=山梨&existing=already%20encoded"
        )

        encoded = encode_http_url(url, "OGP image URL")

        self.assertEqual(
            encoded,
            "https://web.archive.org/web/20211024073139im_/"
            "http://yama-web.com/uploads/"
            "%E5%90%8D%E7%A7%B0%E6%9C%AA%E8%A8%AD%E5%AE%9A-4.jpg"
            "?label=%E5%B1%B1%E6%A2%A8&existing=already%20encoded",
        )
        self.assertTrue(encoded.isascii())

    def test_web_archive_request_uses_longer_timeout_and_retries_once(self):
        url = "https://web.archive.org./web/20200101000000/https://example.com/"
        response = MagicMock()
        response.__enter__.return_value = response
        response.headers = {}
        response.geturl.return_value = url
        response.read.return_value = b"archived page"
        opener = MagicMock()
        opener.open.side_effect = [
            URLError(TimeoutError("timed out")),
            response,
        ]

        with (
            patch(
                "scripts.cache_event_images.build_opener",
                return_value=opener,
            ),
            patch("scripts.cache_event_images.time.sleep") as sleep,
            patch("sys.stderr", new_callable=StringIO) as stderr,
        ):
            data, final_url = request_bytes(url, 1024, "event page", timeout=20)

        self.assertEqual(data, b"archived page")
        self.assertEqual(final_url, url)
        self.assertEqual(opener.open.call_count, 2)
        self.assertEqual(
            [call.kwargs["timeout"] for call in opener.open.call_args_list],
            [60, 60],
        )
        sleep.assert_called_once_with(2)
        self.assertIn("retrying Web Archive request", stderr.getvalue())

    def test_regular_request_does_not_retry_timeout(self):
        opener = MagicMock()
        opener.open.side_effect = TimeoutError("timed out")

        with (
            patch(
                "scripts.cache_event_images.build_opener",
                return_value=opener,
            ),
            patch("scripts.cache_event_images.time.sleep") as sleep,
        ):
            with self.assertRaises(TimeoutError):
                request_bytes(
                    "https://example.com/event",
                    1024,
                    "event page",
                    timeout=20,
                )

        opener.open.assert_called_once()
        self.assertEqual(opener.open.call_args.kwargs["timeout"], 20)
        sleep.assert_not_called()

    def test_ignores_corrupted_cache_manifest(self):
        root = Path(tempfile.mkdtemp())
        manifest_path = root / "manifest.json"
        manifest_path.write_text("{invalid", encoding="utf-8")

        with patch("sys.stderr") as stderr:
            manifest = load_manifest(manifest_path)

        self.assertEqual(manifest, {"version": 2, "events": {}})
        self.assertTrue(stderr.write.called)

    @unittest.skipUnless(PILLOW_AVAILABLE, "Pillow is not installed")
    def test_resizes_to_640px_and_preserves_common_image_formats(self):
        root = Path(tempfile.mkdtemp())
        formats = {
            "JPEG": ".jpg",
            "PNG": ".png",
            "WEBP": ".webp",
            "GIF": ".gif",
        }

        for image_format, extension in formats.items():
            with self.subTest(image_format=image_format):
                source_path = root / f"source{extension}"
                Image.new("RGB", (1280, 800), (255, 0, 0)).save(
                    source_path, image_format
                )
                output_path = render_image(
                    source_path.read_bytes(), root / f"output-{image_format.lower()}"
                )

                with Image.open(output_path) as result:
                    self.assertEqual(output_path.suffix, extension)
                    self.assertEqual(result.format, image_format)
                    self.assertEqual(result.size, (640, 400))


if __name__ == "__main__":
    unittest.main()
