# Playlist Sync for Windows testers

This beta targets Windows 10/11 x64. Its build, offline package probes and ZIP-extracted GUI rendering passed under Windows 11 ARM64 emulation on 2026-10-17. Native folder selection and a single public YouTube fixture were exercised; broader service/account workflows and native Intel/AMD testing remain pending. This is distinct from a native ARM64 build. The app uses Microsoft Edge WebView2 Runtime and .NET Framework 4.8; Windows 11 normally has both. If WebView2 is missing, ask the maintainer about installing Microsoft's runtime. The app does not install software or change security settings automatically.

1. Extract the entire `Playlist Sync Windows x64.zip` to a local folder. Keep `Playlist Sync.exe`, `playlist-sync-worker.exe`, and `_internal` together. Do not open the app from inside the ZIP or move just the EXE.
2. Open `Playlist Sync.exe`. This tester build is unsigned, so Windows may warn or your organization's policy may block it. Confirm the package came from the maintainer; do not disable antivirus, SmartScreen, or organizational policy. Ask the maintainer if it is blocked.
3. Choose a local music folder, then add a SoundCloud set, YouTube playlist, or YouTube Music playlist. The app checks the link and displays the source title. Use a short music-folder path for this beta; Windows path-length limits still apply.
4. Click **Sync** for one small playlist first. **Open in Explorer** opens the music folder. New songs are AAC-LC M4A with a 256 kbps encoding target, embedded metadata and available artwork. The app never removes audio when a track or source playlist disappears.
5. Click **Stop after this track** to finish the active song and save its history. Close the window after the run has stopped. The next sync skips completed songs.
6. Use **Review** for proposed replacements. Checking **Approved** saves the choice. **Sync approved** downloads only checked candidates. Failed candidates stay checked for retry. A duration match alone does not approve anything.

Public playlists work without account setup. In **Accounts…**, optionally import a Netscape `cookies.txt` export for each service and use **Test connection**. Imports are encrypted with your Windows account's DPAPI; temporary decrypted copies are removed when each operation finishes. Export files you originally created remain where you saved them. Import a fresh export if a session expires. **Disconnect both accounts** deletes the app's saved imports. The initial Windows beta uses cookie imports; the Mac browser-selection and OAuth-token editors are not included.

Settings and private run reports live at `%LOCALAPPDATA%\Playlist Sync`. History is separate for each music folder. Your music stays in the folder you selected. To update, close the app and replace the extracted app folder; keep your music and profile folder. Back up these folders before trying a new beta. Do not share cookies, `accounts.bin`, or complete private logs.

The build's offline probes do not establish that the window, account access, or music services work on your Windows PC. Please test:

- First launch with no Python/FFmpeg/QuickJS installed; choose a folder whose path contains spaces and a non-ASCII character.
- Add one small playlist, sync it, inspect playback and artwork, then sync again and confirm existing tracks are skipped.
- Stop after a track, resume, quit/relaunch, rename a playlist folder, remove/re-add its source, and check that music and history remain intact.
- Review a proposed replacement, leave it unchecked and confirm it stays undownloaded; approve one and sync it, including a failed-retry case.
- Try cookie imports and connection tests only if you need signed-in access. Verify your account data is never copied into the app's distribution folder.

Report the Windows version, the app behavior, and a short redacted error excerpt. Avoid sending whole profiles or cookie exports.
