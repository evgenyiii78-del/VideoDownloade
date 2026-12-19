import base64
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, patch

import yt_dlp
from youtube_session import YouTubeSession

with patch.dict(os.environ, {"BOT_TOKEN": "test-only"}):
    import bot

NETSCAPE = ("# Netscape HTTP Cookie File\r\n"
            "#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t0\tSAPISID\ttest-value\r\n"
            ".youtube.com.evil.example\tTRUE\t/\tTRUE\t0\tSID\tother-domain\r\n"
            ".instagram.com\tTRUE\t/\tTRUE\t0\tSID\tother-domain\r\n"
            ".youtube.com\tTRUE\t/\tTRUE\t1\tSID\texpired\r\n")
ENCODED = base64.b64encode(NETSCAPE.encode()).decode()
CHALLENGE = "ERROR: [youtube] Sign in to confirm you’re not a bot"
SHORT = "https://www.youtube.com/shorts/abcdefghijk"


class SessionConfigTests(unittest.TestCase):
    def test_isolated_copy_loads_in_real_ytdlp(self):
        env = {"YOUTUBE_COOKIES_B64": ENCODED, "YOUTUBE_ALLOWED_IDS": "11, 12"}
        with patch.dict(os.environ, env, clear=True):
            session = YouTubeSession.from_env(10)
        self.assertNotIn("test-value", repr(session))
        for user in (10, 11, 12):
            self.assertTrue(session.permits(user, user))
        with session.private_copy() as first, session.private_copy() as second:
            self.assertNotEqual(first, second)
            if os.name == "posix":
                self.assertEqual(first.stat().st_mode & 0o777, 0o600)
            with yt_dlp.YoutubeDL({"cookiefile": str(first), "quiet": True}) as ydl:
                self.assertEqual([(c.domain, c.value) for c in ydl.cookiejar],
                                 [(".youtube.com", "test-value")])
        self.assertFalse(first.exists() or second.exists())

    def test_file_settings_leave_source_intact(self):
        with tempfile.TemporaryDirectory() as tmp:
            original = Path(tmp) / "session.txt"
            original.write_bytes(NETSCAPE.encode())
            for key in ("YOUTUBE_COOKIES_FILE", "COOKIES_FILE"):
                with patch.dict(os.environ, {key: str(original)}, clear=True):
                    session = YouTubeSession.from_env(10)
                    self.assertTrue(session.permits(10, 10))
                    with session.private_copy() as path:
                        path.write_text("changed")
                    self.assertEqual(original.read_bytes(), NETSCAPE.encode())

    def test_invalid_or_missing_settings_fail_closed(self):
        for value, admin in [("bad!", 10), (ENCODED, None), ("", 10),
                             (base64.b64encode(NETSCAPE.replace("SAPISID", "PREF").encode()).decode(), 10)]:
            with patch.dict(os.environ, {"YOUTUBE_COOKIES_B64": value}, clear=True):
                self.assertFalse(YouTubeSession.from_env(admin).cookies)


class RetryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        with patch.dict(os.environ, {"YOUTUBE_COOKIES_B64": ENCODED}, clear=True):
            self.enterContext(patch.object(bot, "YOUTUBE_SESSION", YouTubeSession.from_env(10)))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.settings = replace(bot.SETTINGS, download_dir=self.root, cookies_file=Path("other.txt"))
        self.enterContext(patch.object(bot, "SETTINGS", self.settings))

    async def test_all_modes_reach_ytdlp_with_cookies_only_on_second_attempt(self):
        calls = []

        def extract(ydl, url, download):
            cookie = ydl.params.get("cookiefile")
            calls.append(cookie)
            if not cookie:
                raise yt_dlp.utils.DownloadError(CHALLENGE)
            self.assertEqual(ydl.cookiejar.get_cookie_header(url), "SAPISID=test-value")
            raise yt_dlp.utils.DownloadError(CHALLENGE)

        for mode, disk in [("video", ""), ("video", "mock"), ("original", "mock"),
                           ("audio", ""), ("ruvideo", ""), ("rusubs", "")]:
            calls.clear()
            settings = replace(self.settings, yandex_disk_token=disk)
            with self.subTest(mode=mode, disk=disk), patch.object(bot, "SETTINGS", settings), \
                    patch.object(yt_dlp.YoutubeDL, "extract_info", extract):
                with self.assertRaises(Exception) as caught:
                    await bot._download(SHORT, "YouTube", mode, user_id=10, chat_id=10)
                self.assertTrue(bot._youtube_sign_in_required("YouTube", caught.exception), str(caught.exception))
                self.assertEqual(len(calls), 2)
                self.assertIsNone(calls[0])
                self.assertFalse(Path(calls[1]).exists())
                self.assertEqual(list(self.root.iterdir()), [])

    async def test_successful_retry_and_cleanup(self):
        once = AsyncMock(side_effect=[RuntimeError(CHALLENGE), "done"])
        with patch.object(bot, "_download_once", once):
            result = await bot._download(SHORT, "YouTube", "video", user_id=10, chat_id=10)
        self.assertEqual(result, "done")
        self.assertFalse(once.await_args.args[-1].exists())

    async def test_no_session_for_groups_unknown_users_or_other_errors(self):
        for user, chat, error in [(10, -1, CHALLENGE), (11, 11, CHALLENGE),
                                  (10, 11, CHALLENGE), (10, 10, "403 Forbidden")]:
            once = AsyncMock(side_effect=RuntimeError(error))
            with patch.object(bot, "_download_once", once), self.assertRaises(RuntimeError):
                await bot._download(SHORT, "YouTube", "video", user_id=user, chat_id=chat)
            once.assert_awaited_once_with(SHORT, "YouTube", "video", None)

    async def test_public_success_and_other_services(self):
        with patch.object(bot, "_download_once", AsyncMock(return_value="ok")) as once:
            await bot._download(SHORT, "YouTube", "original", user_id=10, chat_id=10)
            once.assert_awaited_once_with(SHORT, "YouTube", "original", None)
            await bot._download("other", "Instagram", "video", user_id=10, chat_id=10)
            self.assertEqual(once.await_args.args[-1], self.settings.cookies_file)
