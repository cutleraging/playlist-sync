# Playlist Sync for macOS

Version 0.7.8 (build 23) saves new tracks as AAC-LC in M4A. After successful processing, it saves the finished track and quality report without a separate original. Older backups remain available. The default loudness target is now −10 LUFS. On upgrade, a previous −16 LUFS setting can change to −10 LUFS. Check Download settings before using this beta with a live library.

**First launch can start a sync automatically.** Back up existing music and settings before upgrading. Use an isolated test profile for a trial. Filename cleanup can rename older files and break paths in DJ software.

Use **Add playlist**, or **Edit** on an existing playlist, and paste one
playlist link per line. Choose one folder name for all of them. You can mix
Spotify, SoundCloud, YouTube, and YouTube Music links (up to 50 per folder).
Checks combine the source lists and merge overlapping source identities. A
failed source check keeps the previous complete song list. Removing a link
does not delete downloaded music. Different recordings from different services
remain separate unless the existing source-aware reuse rules identify them.

The Windows implementation and native Windows packaging commands are documented in [windows/README.md](windows/README.md). Its build and runtime verification are tracked separately from this working Mac package.

Playlist Sync starts with an empty playlist list, works with YouTube, YouTube Music, and SoundCloud playlists your account can access, and stores each playlist's downloads in the music folder you choose. Account access is optional and is configured through **Account login** in the sidebar. The account status shows each service's latest verification result, account name, and SoundCloud listener plan when verified.

The first release supports macOS 12 or newer.

## For testers

1. Unzip `Playlist Sync macOS.zip` and move `Playlist Sync.app` somewhere convenient, such as Applications.
2. The first time you open it, Control-click the app and choose **Open**, then choose **Open** again in the macOS warning. This beta is not Developer ID-signed or notarized, so macOS may show an unidentified-developer warning.
3. Choose a music folder, open **Account login** if you need signed-in access, and add playlist links. You can drop playlist links onto the app to open the Add form. Enter a name for the banner and folder, or leave the name blank to derive it from the link. The saved playlist syncs automatically.
4. Press **Check for updates** to refresh song lists without downloading audio. Expand a playlist card to see titles, artists, available artwork, and local download status. Existing playlists show **Not checked yet** until their first complete check. Saved lists open immediately on later launches.
5. Open **Download settings** to choose concurrency and audio finishing. Sync runs on launch and after a playlist is saved. Select playlist checkboxes and use **Queue selected playlists** for a specific group. Select songs and use **Prioritize selected songs** to move them ahead of waiting work. Sync includes missing original songs and approved replacements.
6. Use **Open in Finder** on a playlist card to open that playlist's folder. The sidebar's Finder button opens the whole music folder.

Some playlists include recordings blocked by the source. Choose **Fix** beside a song to inspect the issue, retry its original source, connect an account, find a supported replacement, or supply a direct replacement link. Listen to the proposed recording before checking **Approved**. Changing a link clears its approval. Selecting songs for download does not approve replacements. Failed approved downloads stay selected for retry. **Review errors** filters the playlist view.

Downloaded status requires a matching local file. An old archive entry without an identifiable file is **Unverified**; open that song's details to decide whether to download it again. Audio found in another playlist can be reused during a download job. Downloaded replacements are labelled. Source services can omit deleted/private items or metadata; the app shows placeholders when supplied and retains the previous list if a check is incomplete. Songs removed from a source playlist remain under **No longer in source playlist**, and their files are kept. Issue counts are separate from downloaded/missing/unverified totals.

The Mac app uses playlist cards. Windows keeps its existing playlist/review interface until its host supports the new inventory actions.

The app does not need a separate installation step, and the ZIP includes its runtime tools. Developer ID signing and notarization are still needed for a smoother release outside the small tester group.

## Spotify playlists

Paste a public `https://open.spotify.com/playlist/...` link into **Add playlist** and save it. The app reads the Spotify song list and converts missing songs into internal YouTube Music mappings. It then uses the existing audio downloader and finishing settings. No external transfer website or online YouTube playlist is required.

**Check for updates** reads Spotify metadata without downloading or matching audio. During Sync, reliable matches download automatically. Titles, artists, durations, recording versions, explicit labels when available, and album names help select recordings. Missing or ambiguous matches remain visible as issues; retry or add a replacement link through the normal review controls. Private Spotify playlists, local Spotify files, and podcasts are not supported in this version.

Recording codes now supplement metadata matching. Song details show **ISRC match**, **MusicBrainz ISRC cross-reference**, or **Metadata match**, with available codes and an inspectable MusicBrainz recording reference. Explicit conflicting codes exclude a candidate. The public YouTube Music interface does not provide a documented ISRC field, so a code search alone is never labelled verified. Where MusicBrainz links the exact Spotify track to a recording with ISRCs and a YouTube audio URL, the app uses that cross-reference and checks the target metadata. Coverage varies; missing or ambiguous references fall back to metadata matching.

The saved inventory retains Spotify track identities and matched YouTube URLs. Unchanged mappings are reused; changed track metadata triggers a new match. Downloaded files retain both source URLs and Spotify title, artist, and album metadata. yt-dlp archives contain actual YouTube IDs. Removing a Spotify track does not delete local audio.

Spotify catalog access (SpotAPI) and YouTube Music search (ytmusicapi) use unofficial clients bundled with the app. Availability can change with the source services. This behavior applies to desktop Spotify conversion; the existing shell Spotify workflow still requires explicit mapping approval.

## Downloads, sound and song names

The app downloads up to **three tracks at once** by default. Choose a fixed
count from 1 to 24, or choose **Auto · up to 24**. Auto starts at three and
increases the count when transfer throughput improves. It samples windows
of at least ten seconds and six successful transfers, with larger samples at
higher counts. It steps back when gains flatten or performance drops. A
reported rate limit or connection failure halves the count, down to one,
with a thirty-second cooldown.

Download slots become available as soon as each transfer finishes. A separate,
bounded queue feeds the audio processing stage. The app sizes that stage to
the logical CPUs available to the process, reserving two for other work,
with a minimum of one and a maximum of twelve. It reserves two GiB of installed RAM and
budgets one GiB per finishing job. The run card shows the audio slot count
and the current Auto download limit. PCM diagnostics run in separate processes
so several songs can be checked on different CPU cores. Existing Auto settings that used the
old ceiling of 12 now use 24.

**Stop** and closing the app ask for confirmation while work is active. A confirmed stop cancels active transfers and clears their staged partial files. Completed songs and their archive entries are kept. The app monitors the selected music volume and stops when its free space falls below 256 MiB.
Parallel workers use separate archives and temporary cookie copies so downloader
processes cannot overwrite each other's session files.
Playlist discovery, source reuse and final naming remain serialized under the
library lock. Reviewed replacement batches retain their existing serial runner.

The default **Match loudness** profile keeps the original tonal balance and
uses constant gain to target **−10 LUFS**, with a default **−2 dBTP** ceiling.
Set a target from −24 to −6 LUFS and a ceiling from −6 to −0.5 dBTP.
A track that needs to stay below the loudness target to meet the ceiling is
reported as **Peak limited**. Optional **Balanced audio** adds broad bass/treble
adjustments capped at ±2 dB. **Check only** analyzes native downloaded audio
without changing EQ or loudness. It converts the file when needed for AAC-LC output. A one-time settings migration turns older Balanced
defaults into Match loudness; Balanced can be explicitly re-enabled afterward.
Settings apply to new downloads. Existing archived songs are not reprocessed.

The downloader prefers native AAC-LC near 256 kbps from YouTube and SoundCloud,
with the best exposed audio as a fallback. It records a sanitized list of exposed
audio formats and the selected format. Reports distinguish an
original download, reported HQ stream, standard stream and unverified quality.
A standard-quality source is allowed with a warning. Rejected configured account
sessions stop rather than silently becoming a guest download. The report cannot
establish access to formats that the service did not expose, or certify the
fidelity of the original master. Codec and bitrate are descriptive evidence.

Audio QC decodes the complete track and compares source and output loudness,
short-term loudness over time, true peak, headroom, PLR, loudness range, and bass
energy and its change in mono. It also records sample peaks, duration, sample
rate, channels, and DC offset. Experimental
per-channel rules locate flat clipping-like passages, isolated click-like
excursions, internal gaps, channel imbalance and possible mono cancellation.
These are warnings for listening review: music pauses, saturation, percussion
and stereo effects can be intentional. Earlier clipping can also be missed after
attenuation or lossy encoding. Safe output peaks do not prove an undamaged source.

New songs are saved as **AAC-LC in M4A**, using a 256 kbps target when encoding.
The app copies compatible AAC-LC near 256 kbps when no adjustment is needed.
For deck playback, it uses 44.1 or 48 kHz and mixes multichannel sources to stereo.
The app decodes the finished file to verify the format, duration and audio levels.
Loudness processing checks the encoded output against the chosen true-peak ceiling.
It matches the loudness target within 0.8 LU or reports a headroom exception.
Technical failures keep the downloaded input available for retry.

Expand a downloaded song and choose **Audio QC**, or use a playlist's
**Audio QC reports** menu to reopen stored reports after restarting. Reports summarize findings and display an amplitude envelope for newly measured tracks. To check an existing collection, use **Scan audio folder…** in the sidebar. This reads audio in the selected folder and its subfolders and displays the results without writing to those files.
For supported clipping/click findings, **Create repair preview** produces a
separate candidate. Compare the current file and candidate at matched full-track
loudness, then apply or discard the repair. New previews use findings from the
saved song. Older reports with a retained original still use that original.
Repairs are estimates and require listening review.

The app keeps QC reports in `.playlist-sync-audio` and temporary previews in
`.playlist-sync-repairs`. After successful processing, it keeps the finished
song and report. Older source copies remain accessible from **Older audio backups…**.

Song-name cleanup removes artist prefixes, known source IDs and upload labels
such as “Official Music Video”, “Lyrics”, “HD” and “4K” from M4A/FLAC filenames and
title tags. It preserves accents, capitalization and musical versions such as
“Live”, “Acoustic”, “Extended Mix” and “Remaster”. Artist metadata remains in its
own tag. Same-title songs receive a numeric suffix instead of overwriting one
another. For example, `Artist – Morning (Official Audio) [4K]` becomes
`Morning.m4a`, while `Morning (Extended Mix)` keeps its version label.

As in the existing synchronizer, final cleanup scans the selected music library,
including older M4As. It can therefore rename existing files and affect paths
saved by DJ software. Each run writes a normalization manifest. To preview
changes without applying them, run:

```sh
python3 -B code/normalize_track_metadata.py --root "/path/to/music"
```

**Clean up song names** in Download settings is on by default. Turn it off to
keep current filenames/title tags on future syncs. This does not restore names
from an earlier cleanup. Collision-safe source IDs may remain when cleanup is
off. The same preference applies to normal and approved replacement downloads.
For command-line syncs, set `NORMALIZE_TRACK_METADATA=0` to disable cleanup.
The normalizer itself remains dry-run by default. No existing music was renamed
while testing this release.

Search filters playlists by name, source title or service. **Sort by** offers
alphabetical order, service provider or recently added. New playlists retain
their addition time; older playlists without a saved time use their configuration
order for the recent-order fallback. Sorting changes the view, not music paths
or download archives. Music-folder actions remain visible in the sidebar while
you scroll through a large library. Finished and declined
review items move out of the active queue; **Show reviewed** keeps them available.
Review decisions, run status and reports are scoped to the selected music folder.
Keyboard focus, labelled progress, reduced-motion behavior and narrow layouts
are covered by the native WebKit checks.


## Downloader controls and recovering a failed song

Expand **Download controls · yt-dlp** in Download settings:

| Setting | Default | Allowed range | Purpose |
| --- | ---: | ---: | --- |
| Download and fragment retries | 5 | 0–20 | Retry transient requests; 0 fails without retrying |
| Fragments per track | 1 | 1–4 | Parallel pieces of an HLS/DASH track; higher values multiply requests across tracks |
| Wait before each download | 2 s | 0–30 s | Pace requests |
| Connection timeout | 30 s | 5–120 s | Network connection timeout; not a whole-song deadline |
| Speed limit per track | Unlimited | 0–100,000 KiB/s | 0 means unlimited; total bandwidth can be the per-track limit times active tracks |

Account and playlist checks also have fixed safety timeouts. Downloads keep
resume and archive protection, use best available source audio, and reject an
incomplete stream when a required fragment is unavailable. Retry, timeout,
pacing, fragment and speed controls apply to normal and reviewed track downloads.

A review item without a candidate now says **Needs a link**. It shows a source
ID when the service supplies no title, links to the original/playlist when known,
and offers **Add replacement link…** or **Dismiss**. For SoundCloud songs, enter
a direct YouTube video link. For unavailable YouTube songs, a direct YouTube,
SoundCloud or Bandcamp track link is supported. A supplied title can identify an
otherwise unnamed song. Saving validates the link shape and keeps it unapproved;
listen and confirm the recording before checking Approved. Downloading re-fetches
metadata and compares duration when both source durations are known.

Failure reports now retain each track's identity rather than inferring it from
interleaved console output. A successful retry removes that track's earlier
failure from the final report. Metadata-only SoundCloud lookup by ID can recover
a title omitted by a flat playlist; if no title can be recovered, the app does
not make a replacement search from an ID alone.

For a refused request, reconnect the account if needed, wait, and reduce
simultaneous tracks/fragments. For a network error, check the connection and
retry. Deleted, DRM-protected, region-restricted and subscription-restricted
recordings can still be unavailable; more retries do not remove these limits.
Use a permitted replacement or dismiss the item. The app checks for at least
256 MiB of music-disk headroom and 64 MiB of temporary-disk headroom before a
run, then estimates additional finishing space before finishing each song.
Concurrent work can still exhaust space later; atomic publication and preserved
sources remain the final protection.

## Build a shareable beta

Run these commands from the repository root on a Mac with Apple's command line developer tools installed:

```sh
bash app/macos/build-runtime.sh /private/tmp/playlist-sync-runtime
BUNDLE_RUNTIME_DIRECTORY=/private/tmp/playlist-sync-runtime ./build-macos-app.sh
```

The first command downloads and verifies the pinned Python, yt-dlp, QuickJS-NG, and FFmpeg releases, then builds a universal FFmpeg runtime. The second builds the universal app and writes `build/macos/Playlist Sync macOS.zip`. The ZIP includes a short tester guide and all runtime components, so testers do not need Python, yt-dlp, QuickJS, or FFmpeg installed. Runtime source and notices are stored inside the app bundle under `Contents/Resources/runtime/`.

Use `DOWNLOAD_CACHE_DIRECTORY=/path/to/cache` with `build-runtime.sh` to reuse release downloads. Use `BUILD_JOBS=4` to limit parallel FFmpeg compilation. The build targets Apple Silicon and Intel Macs running macOS 12 or newer.

## Local development

`./build-macos-app.sh` without `BUNDLE_RUNTIME_DIRECTORY` creates a local development app only; it does not create a shareable ZIP. That app can use Python, yt-dlp, QuickJS, and FFmpeg already installed on the developer's Mac. The runtime builder may be used to make it self-contained.

The native shell owns settings and launches the existing `code/sync_v4.sh` runner. Settings, logs, run archives, and replacement decisions live in the current user's Application Support folder. A bounded worker pool emits structured per-track events and checks Stop before admitting each queued track. Replacement proposals remain review-only until a person approves a specific row in the app.

In **Accounts…**, choose a browser where you are signed in, import a Netscape cookies.txt export, or paste a SoundCloud OAuth token. SoundCloud Go+ can provide 256 kbps AAC where available; the app requests the best available audio. Existing downloads are kept, so connecting an account does not automatically upgrade them. Tokens and imported cookies are saved in macOS Keychain. Temporary cookie files are private and removed after a run. Browser access may trigger a macOS Keychain permission prompt. Cookies and tokens can expire; reconnect or import a fresh export when needed. **Disconnect both accounts** removes the app’s saved credentials. Account access does not override DRM or other service restrictions. The current beta is not Developer ID-signed or notarized; formal signing and notarization are future release work.

If macOS blocks browser data, the account check gives the repair steps:
open **System Settings → Privacy & Security → Files & Folders → Playlist Sync**,
enable access to the selected browser (for example, **Google Chrome.app**), then
quit and reopen Playlist Sync and test again. This permission lets Playlist Sync
read that browser's saved login sessions.

Use **Test connection** beside each service before saving. The check tests the
current browser choice, cookie import, or typed SoundCloud token without saving
new credentials. A result shows a confirmed sign-in, a missing/rejected session,
or a check that could not be completed, along with its check time. SoundCloud
shows the account name and listener plan (Free, Go, Go+, or Go+ DJ) when the
service reports a recognised plan. Creator plans are separate. An unreported or
unknown plan is labelled unknown; it does not count as verified Go+ access.
Changing a source, token, or import clears its earlier result. **Save** retains
the check result and settings; **Cancel** discards these changes. Session checks
do not download songs and can take up to about one minute.

During a sync, **Selected SoundCloud audio** lists the source codec, bitrate,
sample rate, and Premium or preview designation where the downloader reports
them. It includes approved SoundCloud replacements and retains the latest 12
selected tracks in the run. Missing codec/bitrate data is explicit. These are
source-stream details, not measurements of the final M4A file or proof that the
download finished. Existing archived files are skipped and have no new quality
measurement.

Account sessions in 0.7.2: testing a browser connection prepares a copy of only
that service's verified cookies. Save stores the session in macOS Keychain and
selects Saved session / imported cookies. Syncs and future account tests then
use the saved session without reading Chrome app data. Cancel discards the
prepared copy. Sessions can expire or be revoked; select a signed-in browser
and test again to refresh. Disconnect both accounts removes the saved copies.
A local ad-hoc app update can invalidate macOS's browser-data permission record;
a saved service session avoids that dependency for routine account access.

YouTube sessions in 0.7.4: regular YouTube tabs can rotate login cookies and
invalidate saved copies. Use Accounts → Sign in separately to YouTube… to open
a separate Chrome profile stored under Playlist Sync's application-support
folder. Sign in to your existing account there, close that window, then Test
connection and Save. Use that profile only for the app's sign-in refreshes.
The downloader reads this separate profile, not the regular Chrome profile or
a snapshot of it. The profile remains protected by Chrome's normal cookie
encryption. Sessions can still expire or be revoked. Disconnect stops the app
from using the profile; sign out in the separate window to revoke that login.
SoundCloud saved sessions are unchanged.
