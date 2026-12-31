# Playlist Sync

This context describes the playlists, downloads, and review decisions managed by the music sync app.

## Language

**Source playlist**:
A saved collection of tracks hosted by a supported music service and identified by its URL.
_Avoid_: playlist folder

**Playlist folder**:
The local folder containing audio obtained for one or more source playlists. Renaming a source playlist carries this folder and its download history forward.
_Avoid_: source playlist

**Sync run**:
A manual or automatically queued attempt to check configured source playlists and download tracks that are not already in the local library.
The Mac app queues a run on launch and when a playlist is saved.

**Local library**:
The user's chosen collection of playlist folders and their downloaded audio. A sync run never removes audio when a source playlist or track disappears.
_Avoid_: source playlist

**Replacement candidate**:
An alternate source proposed for a track that the original service could not provide. It requires a person's approval before download.
_Avoid_: automatic replacement
