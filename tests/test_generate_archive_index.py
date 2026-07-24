import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from scripts.generate_archive_index import ArchiveError, build_index, load_events


class GenerateArchiveIndexTest(unittest.TestCase):
    def test_builds_api_compatible_archive_index(self):
        root = Path(tempfile.mkdtemp())
        (root / "content/communities").mkdir(parents=True)
        (root / "content/events/yamanashi-web").mkdir(parents=True)
        (root / "archive.yaml").write_text(
            """schema_version: "1.0"
""",
            encoding="utf-8",
        )
        (root / "content/communities/yamanashi-web.md").write_text(
            """---
key: yamanashi-web
title: 山梨Web勉強会
url: https://example.com/yamanashi-web
---
山梨県内のWeb制作・Web開発勉強会です。
""",
            encoding="utf-8",
        )
        (root / "content/events/yamanashi-web/2012-05-19-001.md").write_text(
            """---
title: 山梨Web勉強会 第1回
event_url: https://example.com/archive/yamanashi-web/2012-05-19-001
started_at: 2012-05-19T14:00:00+09:00
ended_at: 2012-05-19T17:00:00+09:00
updated_at: 2012-05-18T20:00:00+09:00
open_status: close
---
山梨Web勉強会の初回イベント。
""",
            encoding="utf-8",
        )

        with patch.dict(
            "os.environ",
            {
                "GITHUB_REPOSITORY": "yuukis/yamanashi-event-archive",
                "GITHUB_SERVER_URL": "https://github.com",
                "GITHUB_REF_NAME": "main",
            },
            clear=True,
        ):
            index = build_index(
                Namespace(
                    config=root / "archive.yaml",
                    communities=root / "content/communities",
                    events=root / "content/events",
                    output=root / "public/index.json",
                    generated_at="2026-06-30T00:00:00+09:00",
                )
            )

        self.assertEqual(index["schema_version"], "1.0")
        self.assertEqual(index["source"]["type"], "archive_index")
        self.assertEqual(index["source"]["name"], "yamanashi-event-archive")
        self.assertEqual(index["source"]["url"], "https://github.com/yuukis/yamanashi-event-archive")
        self.assertEqual(index["source"]["ref"], "main")
        self.assertEqual(index["communities"][0]["key"], "yamanashi-web")
        self.assertEqual(index["communities"][0]["description"], "山梨県内のWeb制作・Web開発勉強会です。")
        self.assertEqual(
            index["events"][0]["uid"],
            "yamanashi-web-2012-05-19-001@yamanashi-event-archive",
        )
        self.assertEqual(index["events"][0]["group_key"], "yamanashi-web")
        self.assertEqual(index["events"][0]["group_name"], "山梨Web勉強会")
        self.assertIsNone(index["events"][0]["image_url"])
        self.assertEqual(index["events"][0]["updated_at"], "2012-05-18T20:00:00+09:00")
        self.assertEqual(index["events"][0]["description"], "山梨Web勉強会の初回イベント。")

    def test_rejects_event_without_updated_at(self):
        root = Path(tempfile.mkdtemp())
        events = root / "content/events/yamanashi-web"
        events.mkdir(parents=True)
        (events / "2012-05-19-001.md").write_text(
            """---
title: 山梨Web勉強会 第1回
event_url: https://example.com/archive/yamanashi-web/2012-05-19-001
started_at: 2012-05-19T14:00:00+09:00
ended_at: 2012-05-19T17:00:00+09:00
open_status: close
---
""",
            encoding="utf-8",
        )

        with self.assertRaisesRegex(ArchiveError, "missing required fields: updated_at"):
            load_events(root / "content/events", {}, "yamanashi-event-archive")


if __name__ == "__main__":
    unittest.main()
