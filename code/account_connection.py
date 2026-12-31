#!/usr/bin/env python3
"""Read-only account checks. Emit only a small, credential-free JSON result."""

from __future__ import annotations

import json
import http.cookiejar
import copy
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class QuietLogger:
    # Extractor errors can include request details. Never forward them to the UI.
    def debug(self, message: str) -> None: pass
    def warning(self, message: str) -> None: pass
    def error(self, message: str) -> None: pass


def result(status: str, message: str, **details: Any) -> dict[str, Any]:
    return {"status": status, "message": message,
            "checkedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"), **details}


def safe_text(value: Any) -> str:
    return " ".join(value.split())[:160] if isinstance(value, str) else ""


def product(subscription: Any) -> str:
    if not isinstance(subscription, dict): return ""
    item = subscription.get("product")
    return safe_text(item.get("id")) if isinstance(item, dict) else ""


def soundcloud_plan(me: dict[str, Any]) -> dict[str, Any]:
    # These are the product IDs used by SoundCloud's own web account model.
    # A creator Pro plan is separate from the listener's Go / Go+ subscription.
    plans = {"free": "Free", "consumer-free": "Free", "consumer-mid-tier": "Go",
             "consumer-high-tier": "Go+", "consumer-high-dj-tier": "Go+ DJ"}
    identifier = product(me.get("consumer_subscription"))
    if "consumer_subscription" in me and me["consumer_subscription"] is None:
        identifier = "free"
    plan = plans.get(identifier)
    creators = {"free": "Free", "creator-pro": "Pro", "creator-pro-unlimited": "Pro Unlimited",
                "creator-pro-distro": "Pro (distribution)"}
    creator = creators.get(product(me.get("creator_subscription")))
    creator_subscription = me.get("creator_subscription")
    if isinstance(creator_subscription, dict) and isinstance(creator_subscription.get("product"), dict):
        creator = safe_text(creator_subscription["product"].get("name")) or creator
    return {"plan": plan or "Unknown", "planVerified": plan is not None,
            "creatorPlan": creator or ""}


def check_soundcloud(extractor: Any) -> dict[str, Any]:
    cookie = extractor._get_cookies("https://soundcloud.com/").get("oauth_token")
    if cookie is None or not cookie.value:
        return result("signedOut", "No SoundCloud login was found. Sign in to the selected browser or refresh your cookies/token.")
    extractor._initialize_pre_login()
    me = extractor._call_api(
        "https://api-v2.soundcloud.com/me", None, note="Checking account",
        headers={"Authorization": "OAuth " + cookie.value})
    if not isinstance(me, dict) or not me.get("id") or not safe_text(me.get("username")):
        return result("unverified", "SoundCloud did not confirm an account. Try signing in again.")
    plan = soundcloud_plan(me)
    if not plan["planVerified"]:
        try:
            active = extractor._call_api(
                "https://api-v2.soundcloud.com/payments/consumer-subscriptions/active", None,
                note="Checking listener plan", headers={"Authorization": "OAuth " + cookie.value})
            package = active.get("package") if isinstance(active, dict) else None
            if isinstance(package, dict) and isinstance(package.get("plan"), str):
                plan.update({key: value for key, value in soundcloud_plan({
                    "consumer_subscription": {"product": {"id": package["plan"]}}
                }).items() if key != "creatorPlan"})
        except Exception:
            pass  # Identity remains verified when the separate plan lookup fails.
    message = "Signed in. Listener plan: " + plan["plan"] + "."
    if not plan["planVerified"]:
        message = "Signed in. SoundCloud did not report a recognised listener plan; Go+ could not be confirmed."
    return result("signedIn", message, accountName=safe_text(me["username"]), **plan)


def active_youtube_account(value: Any) -> str:
    if isinstance(value, dict):
        header = value.get("activeAccountHeaderRenderer")
        if isinstance(header, dict):
            name = header.get("accountName", {})
            if isinstance(name, dict):
                text = name.get("simpleText") or "".join(
                    run.get("text", "") for run in name.get("runs", []) if isinstance(run, dict))
                if safe_text(text): return safe_text(text)
        for child in value.values():
            if name := active_youtube_account(child): return name
    elif isinstance(value, list):
        for child in value:
            if name := active_youtube_account(child): return name
    return ""


def check_youtube(extractor: Any) -> dict[str, Any]:
    extractor.initialize()
    if not extractor.is_authenticated:
        return result("signedOut", "No YouTube login was found. Sign in to the selected browser or import fresh cookies.")
    config = extractor._download_ytcfg("web", None)
    # Cookie presence alone is not proof: require the server's logged-in flag.
    if config.get("LOGGED_IN") is False:
        return result("signedOut", "YouTube rejected this session. Regular browser copies can stop working when YouTube rotates cookies. Use Sign in separately in Accounts to create an app-only session.")
    if config.get("LOGGED_IN") is not True:
        return result("unverified", "YouTube could not confirm the session. Check your connection and try again.")
    name = ""
    try:
        menu = extractor._call_api(
            "account/account_menu", {}, None, context=extractor._extract_context(config),
            headers=extractor.generate_api_headers(ytcfg=config))
        name = active_youtube_account(menu)
    except Exception:
        # The account name is optional; LOGGED_IN was confirmed by the server.
        pass
    return result("signedIn", "YouTube confirmed a signed-in session.", accountName=name)


def failure(error: Exception, service: str) -> dict[str, Any]:
    # Do not return raw errors: browser/HTTP exceptions may contain secrets.
    cause = getattr(error, "cause", None) or getattr(error, "__cause__", None) or error
    status = getattr(cause, "status", None)
    if status == 401:
        return result("signedOut", "The session was rejected or has expired. Sign in again and refresh your credentials.")
    if status == 429:
        return result("unverified", "The service is limiting requests. Wait a while, then test again.")
    if status == 403:
        return result("unverified", "The service refused the account check. The session could not be verified.")
    if isinstance(error, CookieLoadFailure):
        return result("unverified", "Could not read the selected browser or cookie file. Check browser permissions, or import fresh cookies.")
    return result("unverified", "Could not reach or verify " + service + ". Check your connection and try again.")


class CookieLoadFailure(Exception): pass


def export_session(cookies: Any, service: str, path: Path) -> None:
    """Export only this service's cookies to the native helper's private file."""
    domains = ("soundcloud.com",) if service == "soundcloud" else ("youtube.com", "google.com", "youtu.be")
    jar = http.cookiejar.MozillaCookieJar(str(path))
    for cookie in cookies:
        domain = cookie.domain.lower().lstrip(".")
        if not cookie.is_expired() and any(domain == allowed or domain.endswith("." + allowed) for allowed in domains):
            saved = copy.copy(cookie)
            # The app and yt-dlp use Netscape's zero for session expiry. Python's
            # base cookie writer otherwise writes an empty, incompatible field.
            if saved.expires is None:
                saved.expires = 0
            jar.set_cookie(saved)
    if not len(jar):
        raise ValueError("No service session to save")
    # Never overwrite another file or create a broadly readable credential file.
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(descriptor)
    jar.save(ignore_discard=True, ignore_expires=True)


def browser_access_failure(browser: str, profile: str = "") -> dict[str, Any] | None:
    """Detect macOS app-data denial before yt-dlp hides it as a missing profile."""
    if sys.platform != "darwin":
        return None
    browsers = {
        "chrome": ("Google/Chrome", "Google Chrome.app"),
        "edge": ("Microsoft Edge", "Microsoft Edge.app"),
        "brave": ("BraveSoftware/Brave-Browser", "Brave Browser.app"),
        "firefox": ("Firefox", "Firefox.app"),
        "safari": ("../Cookies", "Safari.app"),
    }
    if browser not in browsers:
        return None
    relative, app_name = browsers[browser]
    directory = Path(profile) if profile else Path.home() / "Library/Application Support" / relative
    try:
        # os.walk silently skips denied directories, so yt-dlp reports that no
        # cookie database exists. Probe only directory access; never read cookies.
        with os.scandir(directory):
            pass
    except PermissionError:
        return result("unverified", "macOS blocks browser data. Open System Settings → Privacy & Security → "
                      "Files & Folders → Playlist Sync. Enable " + app_name +
                      "; quit and reopen Playlist Sync, then test again.")
    except OSError:
        pass  # A missing browser/profile is not evidence of a permission denial.
    return None


def check(service: str) -> dict[str, Any]:
    from yt_dlp import YoutubeDL
    from yt_dlp.extractor.soundcloud import SoundcloudIE
    from yt_dlp.extractor.youtube import YoutubeIE

    prefix = "SOUNDCLOUD" if service == "soundcloud" else "YOUTUBE"
    options: dict[str, Any] = {"quiet": True, "no_warnings": True, "logger": QuietLogger(),
                               "socket_timeout": 12, "retries": 0, "extractor_retries": 0,
                               "cachedir": False, "noplaylist": True}
    path = os.environ.get(prefix + "_COOKIE_FILE", "")
    browser = os.environ.get(prefix + "_COOKIE_BROWSER", "")
    if path and os.path.isfile(path): options["cookiefile"] = path
    elif browser:
        browser, _, profile = browser.partition(":")
        if blocked := browser_access_failure(browser, profile):
            return blocked
        options["cookiesfrombrowser"] = (browser, profile or None)
    else: return result("signedOut", "Public access is selected. Choose a signed-in browser, cookies, or a supported token first.")
    try:
        with YoutubeDL(options) as downloader:
            try: _ = downloader.cookiejar
            except Exception as error: raise CookieLoadFailure() from error
            response = check_soundcloud(SoundcloudIE(downloader)) if service == "soundcloud" else check_youtube(YoutubeIE(downloader))
            export_path = os.environ.get("ACCOUNT_SESSION_EXPORT", "")
            if browser and export_path and response["status"] == "signedIn":
                export_session(downloader.cookiejar, service, Path(export_path))
            return response
    except Exception as error:
        return failure(error, "SoundCloud" if service == "soundcloud" else "YouTube")


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in ("soundcloud", "youtube"):
        print(json.dumps(result("unverified", "Choose SoundCloud or YouTube to test.")))
        return 2
    try: response = check(sys.argv[1])
    except Exception: response = result("unverified", "The account test could not start. Check the app's runtime tools.")
    print(json.dumps(response, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
