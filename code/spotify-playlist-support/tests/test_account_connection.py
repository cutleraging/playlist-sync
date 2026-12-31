import json
import http.cookiejar
import tempfile
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import account_connection as accounts
import app_playlist_runner as runner
import youtube_replacements
from soundcloud_quality import SOUNDCLOUD_QUALITY_TEMPLATE


class AccountConnectionTests(unittest.TestCase):
    def test_separate_profile_uses_its_own_directory_instead_of_regular_chrome(self):
        profile = "/fixture/Playlist Sync/YouTube Session"
        with patch.object(accounts.sys, "platform", "darwin"), patch.object(accounts.os, "scandir") as scan:
            self.assertIsNone(accounts.browser_access_failure("chrome", profile))
            scan.assert_called_once_with(Path(profile))
        modules = {"yt_dlp": Mock(), "yt_dlp.extractor.soundcloud": Mock(), "yt_dlp.extractor.youtube": Mock()}
        modules["yt_dlp"].YoutubeDL.return_value = MagicMock()
        with patch.dict(sys.modules, modules), patch.dict(accounts.os.environ, {
                "YOUTUBE_COOKIE_BROWSER": "chrome:" + profile, "YOUTUBE_COOKIE_FILE": "", "ACCOUNT_SESSION_EXPORT": ""}), \
             patch.object(accounts, "browser_access_failure", return_value=None), \
             patch.object(accounts, "check_youtube", return_value=accounts.result("signedIn", "Confirmed")):
            self.assertEqual(accounts.check("youtube")["status"], "signedIn")
        self.assertEqual(modules["yt_dlp"].YoutubeDL.call_args.args[0]["cookiesfrombrowser"], ("chrome", profile))

    def test_saved_session_contains_only_service_cookies_and_is_private(self):
        cookies = http.cookiejar.CookieJar()
        for domain in (".soundcloud.com", ".youtube.com", ".google.com", ".unrelated.example", ".soundcloud.com.evil.example"):
            cookies.set_cookie(http.cookiejar.Cookie(0, "session", "TEST_SECRET", None, False, domain, True, True,
                "/", True, True, None, True, None, None, {}))
        with tempfile.TemporaryDirectory() as directory:
            for service in ("soundcloud", "youtube"):
                path = Path(directory) / (service + ".txt")
                accounts.export_session(cookies, service, path)
                exported = path.read_text()
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertNotIn("unrelated.example", exported)
                self.assertNotIn("evil.example", exported)
                self.assertIn("\t0\tsession\tTEST_SECRET", exported)
                self.assertTrue(all(cookie.expires is None for cookie in cookies), "export cannot expire the browser's live cookies")
                self.assertEqual(".soundcloud.com\t" in exported, service == "soundcloud")
                self.assertEqual(".youtube.com\t" in exported, service == "youtube")
                with self.assertRaises(FileExistsError):
                    accounts.export_session(cookies, service, path)

    def test_macos_browser_denial_explains_the_exact_permission_and_restart(self):
        for browser, app_name in [("chrome", "Google Chrome.app"), ("edge", "Microsoft Edge.app"),
                                  ("brave", "Brave Browser.app"), ("firefox", "Firefox.app"),
                                  ("safari", "Safari.app")]:
            with self.subTest(browser=browser), patch.object(accounts.sys, "platform", "darwin"), \
                 patch.object(accounts.os, "scandir", side_effect=PermissionError(1, "PRIVATE_PATH")):
                response = accounts.browser_access_failure(browser)
            self.assertEqual(response["status"], "unverified")
            self.assertIn("System Settings", response["message"])
            self.assertIn("Privacy & Security", response["message"])
            self.assertIn("Files & Folders", response["message"])
            self.assertIn("Playlist Sync", response["message"])
            self.assertIn(app_name, response["message"])
            self.assertIn("reopen", response["message"])
            self.assertNotIn("PRIVATE_PATH", json.dumps(response))

    def test_browser_probe_does_not_mislabel_missing_profiles_or_other_platforms(self):
        with patch.object(accounts.sys, "platform", "darwin"), \
             patch.object(accounts.os, "scandir", side_effect=FileNotFoundError()):
            self.assertIsNone(accounts.browser_access_failure("chrome"))
        with patch.object(accounts.sys, "platform", "win32"), patch.object(accounts.os, "scandir") as scan:
            self.assertIsNone(accounts.browser_access_failure("chrome"))
            scan.assert_not_called()
        with patch.object(accounts.sys, "platform", "darwin"), patch.object(accounts.os, "scandir") as scan:
            self.assertIsNone(accounts.browser_access_failure("unsupported"))
            scan.assert_not_called()

    def test_blocked_browser_check_returns_help_before_loading_any_cookies(self):
        modules = {"yt_dlp": Mock(), "yt_dlp.extractor.soundcloud": Mock(), "yt_dlp.extractor.youtube": Mock()}
        with patch.dict(sys.modules, modules), patch.dict(accounts.os.environ, {
                "SOUNDCLOUD_COOKIE_BROWSER": "chrome", "SOUNDCLOUD_COOKIE_FILE": "",
                "YOUTUBE_COOKIE_BROWSER": "chrome", "YOUTUBE_COOKIE_FILE": ""}), \
             patch.object(accounts.sys, "platform", "darwin"), \
             patch.object(accounts.os, "scandir", side_effect=PermissionError(1, "PRIVATE_PATH")):
            for service in ("soundcloud", "youtube"):
                response = accounts.check(service)
                self.assertEqual(response["status"], "unverified")
                self.assertIn("Google Chrome.app", response["message"])
            modules["yt_dlp"].YoutubeDL.assert_not_called()

    def soundcloud(self, me):
        extractor = Mock()
        extractor._get_cookies.return_value = {"oauth_token": SimpleNamespace(value="TEST_SECRET")}
        extractor._call_api.return_value = me
        return extractor

    def test_soundcloud_confirms_identity_and_go_plus_from_service_product(self):
        extractor = self.soundcloud({"id": 1, "username": "Listener", "consumer_subscription": {"product": {"id": "consumer-high-tier"}}})
        result = accounts.check_soundcloud(extractor)
        self.assertEqual((result["status"], result["accountName"], result["plan"]), ("signedIn", "Listener", "Go+"))
        self.assertTrue(result["planVerified"])
        self.assertNotIn("TEST_SECRET", json.dumps(result))
        self.assertEqual(extractor._call_api.call_args.args[0], "https://api-v2.soundcloud.com/me")

    def test_free_go_and_dj_plans_are_distinct_from_creator_plans(self):
        for identifier, expected in [("free", "Free"), ("consumer-mid-tier", "Go"), ("consumer-high-dj-tier", "Go+ DJ")]:
            result = accounts.soundcloud_plan({"consumer_subscription": {"product": {"id": identifier}}, "creator_subscription": {"product": {"id": "creator-pro-unlimited"}}})
            self.assertEqual(result["plan"], expected)
            self.assertEqual(result["creatorPlan"], "Pro Unlimited")
        self.assertEqual(accounts.soundcloud_plan({"consumer_subscription": None})["plan"], "Free")
        creator_only = accounts.soundcloud_plan({"creator_subscription": {"product": {"id": "creator-pro-unlimited"}}})
        self.assertFalse(creator_only["planVerified"])
        self.assertEqual(creator_only["plan"], "Unknown")

    def test_missing_or_unknown_listener_plan_does_not_claim_free_or_go_plus(self):
        extractor = self.soundcloud({"id": 1, "username": "Listener"})
        result = accounts.check_soundcloud(extractor)
        self.assertEqual(result["status"], "signedIn")
        self.assertFalse(result["planVerified"])
        self.assertIn("could not be confirmed", result["message"])
        self.assertFalse(accounts.soundcloud_plan({"consumer_subscription": {"product": {"id": "future-tier"}}})["planVerified"])

    def test_listener_plan_can_be_read_from_active_subscription(self):
        extractor = self.soundcloud({})
        extractor._call_api.side_effect = [{"id": 1, "username": "Listener"}, {"package": {"plan": "consumer-high-tier"}}]
        self.assertEqual(accounts.check_soundcloud(extractor)["plan"], "Go+")

    def test_no_soundcloud_cookie_never_calls_account_api(self):
        extractor = self.soundcloud({})
        extractor._get_cookies.return_value = {}
        self.assertEqual(accounts.check_soundcloud(extractor)["status"], "signedOut")
        extractor._call_api.assert_not_called()

    def test_expired_session_network_and_permission_failures_hide_raw_errors(self):
        for status, expected in [(401, "signedOut"), (403, "unverified"), (429, "unverified"), (None, "unverified")]:
            error = RuntimeError("TEST_SECRET in https://private.example/request")
            error.cause = SimpleNamespace(status=status)
            result = accounts.failure(error, "SoundCloud")
            self.assertEqual(result["status"], expected)
            self.assertNotIn("TEST_SECRET", json.dumps(result))
        self.assertIn("permissions", accounts.failure(accounts.CookieLoadFailure(), "YouTube")["message"])

    def test_youtube_cookie_presence_alone_cannot_verify_login(self):
        extractor = Mock(is_authenticated=True)
        for config, expected in [({"LOGGED_IN": False}, "signedOut"), ({}, "unverified")]:
            extractor._download_ytcfg.return_value = config
            self.assertEqual(accounts.check_youtube(extractor)["status"], expected)
            extractor._call_api.assert_not_called()

    def test_youtube_requires_server_confirmation_and_reads_only_active_account_name(self):
        extractor = Mock(is_authenticated=True)
        extractor._download_ytcfg.return_value = {"LOGGED_IN": True}
        extractor._call_api.return_value = {"popup": [{"activeAccountHeaderRenderer": {"accountName": {"runs": [{"text": "Music account"}]}, "email": {"simpleText": "private@example.org"}}}]}
        result = accounts.check_youtube(extractor)
        self.assertEqual((result["status"], result["accountName"]), ("signedIn", "Music account"))
        self.assertNotIn("private@example.org", json.dumps(result))
        extractor._call_api.side_effect = RuntimeError("account menu unavailable")
        self.assertEqual(accounts.check_youtube(extractor)["status"], "signedIn")
        extractor.is_authenticated = False
        self.assertEqual(accounts.check_youtube(extractor)["status"], "signedOut")

    def test_quality_template_contains_only_selected_audio_fields(self):
        self.assertIn("before_dl:APP_AUDIO\t", SOUNDCLOUD_QUALITY_TEMPLATE)
        self.assertNotIn("url", SOUNDCLOUD_QUALITY_TEMPLATE)
        self.assertIn("abr", SOUNDCLOUD_QUALITY_TEMPLATE)
        for url, expected in [("https://soundcloud.com/a/track", True), ("https://www.youtube.com/watch?v=fixture", False)]:
            track = runner.TrackInfo(url, "Track", "fixture", None)
            with patch.object(runner, "download_track", return_value=(0, "")) as download, patch.object(runner, "emit"):
                runner.process_track("yt-dlp", [], None, set(), set(), "Playlist", track, 1, 1)
            self.assertEqual(SOUNDCLOUD_QUALITY_TEMPLATE in download.call_args.args[1], expected)
        replacement = youtube_replacements.replacement_download_args("yt-dlp", Path("/tmp/music"), Path("/tmp/archive"), "https://soundcloud.com/a/track", "soundcloud")
        self.assertIn(SOUNDCLOUD_QUALITY_TEMPLATE, replacement)


if __name__ == "__main__":
    unittest.main()
