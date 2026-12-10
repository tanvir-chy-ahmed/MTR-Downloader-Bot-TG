import os
import unittest


os.environ.setdefault("BOT_TOKEN", "test-token")

import main


class DownloaderHelperTests(unittest.TestCase):
    def test_detect_platform(self):
        cases = {
            "https://www.youtube.com/watch?v=test": "youtube",
            "https://x.com/example/status/1": "twitter",
            "https://www.instagram.com/reel/example/": "instagram",
            "https://www.facebook.com/watch/?v=1": "facebook",
            "https://www.reddit.com/r/test/comments/abc/title/": "reddit",
            "https://www.linkedin.com/posts/example": "linkedin",
            "https://example.com/media": "other",
            "not-a-url": None,
        }

        for url, expected in cases.items():
            with self.subTest(url=url):
                self.assertEqual(main.detect_platform(url), expected)

    def test_available_heights_and_keyboard(self):
        info = {
            "formats": [
                {"height": 720, "vcodec": "avc1"},
                {"height": 1080, "vcodec": "vp9"},
                {"height": 360, "vcodec": "avc1"},
                {"height": None, "vcodec": "none"},
            ]
        }

        self.assertEqual(main.available_video_heights(info), [1080, 720, 360])
        callbacks = [
            button.callback_data
            for row in main.format_keyboard(info).inline_keyboard
            for button in row
        ]
        self.assertIn("format:default", callbacks)
        self.assertIn("format:mp4:1080", callbacks)
        self.assertIn("format:mp4:720", callbacks)
        self.assertIn("format:mp3", callbacks)

    def test_preview_escapes_user_content(self):
        info = {
            "title": "<unsafe>",
            "uploader": "Creator & Co.",
            "duration": 125,
            "formats": [{"height": 720, "vcodec": "avc1"}],
        }

        preview = main.preview_text(info, "youtube")
        self.assertIn("&lt;unsafe&gt;", preview)
        self.assertIn("Creator &amp; Co.", preview)
        self.assertIn("2:05", preview)


if __name__ == "__main__":
    unittest.main()
