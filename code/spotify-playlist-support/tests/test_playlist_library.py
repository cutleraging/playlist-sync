from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "code"))
import playlist_library as library
from mutagen.mp4 import MP4


def entry(identifier="one", title="Artist - First"):
    return {"id": identifier, "title": title, "artist": "Artist", "ie_key": "Youtube",
            "webpage_url": "https://www.youtube.com/watch?v=" + identifier}


class PlaylistLibraryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.music, self.state = self.root / "music", self.root / "state"
        self.music.mkdir(); self.state.mkdir()
        self.playlist = dict(id="p", name="Test", service="YouTube", url="https://www.youtube.com/playlist?list=fixture", archiveName="youtube__test.txt")
        self.inventory = {"version": 1, "playlists": {}, "files": {}}

    def snapshot(self, entries=None):
        previous = self.inventory["playlists"].get("p", {})
        self.inventory["playlists"]["p"] = library.update_membership(previous, entries or [entry()], self.playlist)
        return self.inventory["playlists"]["p"]

    def test_multiple_sources_merge_overlap_and_keep_service_identity(self):
        second = {"url": "https://soundcloud.com/artist/sets/second", "service": "SoundCloud"}
        self.playlist["sources"] = [{"url": self.playlist["url"], "service": "YouTube"}, second]
        sc = {"id": "one", "title": "Different recording", "ie_key": "Soundcloud",
              "webpage_url": "https://soundcloud.com/artist/recording"}
        with patch.object(library, "metadata_entries", side_effect=[[entry()], [sc, entry()]]):
            rows = library.combined_entries(self.playlist, self.music, self.state, self.root / "stop")
        # Different services may use the same identifier. The YouTube overlap is
        # deduplicated using its extractor identity, not the source playlist host.
        self.assertEqual(len(rows), 2)
        snapshot = library.update_membership({}, rows, self.playlist)
        self.assertEqual(len({r["id"] for r in snapshot["tracks"]}), 2)
        self.assertEqual(rows[1]["_playlistService"], "SoundCloud")

    def test_failed_second_source_keeps_complete_previous_inventory(self):
        self.snapshot()
        before = copy.deepcopy(self.inventory["playlists"]["p"])
        self.playlist["sources"] = [{"url": self.playlist["url"], "service": "YouTube"},
            {"url": "https://www.youtube.com/playlist?list=second", "service": "YouTube"}]
        with patch.object(library, "metadata_entries", side_effect=[[entry("new")], ValueError("Cannot read second source")]), \
             patch.object(library, "emit_inventory"):
            done = library.check_playlists(self.inventory, [self.playlist], self.music, self.state, self.root / "stop")
        self.assertFalse(done)
        self.assertEqual(self.inventory["playlists"]["p"]["tracks"], before["tracks"])

    def test_sync_routes_each_source_to_same_folder_with_its_own_account_options(self):
        self.playlist["sources"] = [{"url": self.playlist["url"], "service": "YouTube"},
            {"url": "https://soundcloud.com/artist/sets/second", "service": "SoundCloud"}]
        sc = {"id": "123", "ie_key": "Soundcloud", "title": "SC song",
              "webpage_url": "https://soundcloud.com/artist/song"}
        job = dict(mode="sync", library=str(self.music), state=str(self.state), stop=str(self.root / "stop"), playlists=[self.playlist])
        with patch.object(library, "metadata_entries", side_effect=[[entry()], [sc]]), \
             patch.object(library, "local_records", return_value={}), \
             patch.object(library.desktop_sync, "sync", return_value=0) as sync:
            self.assertEqual(library.execute(job), 0)
        jobs = sync.call_args.args[0]
        self.assertEqual([p["service"] for p in jobs], ["YouTube", "SoundCloud"])
        self.assertEqual({p["name"] for p in jobs}, {"Test"})
        self.assertEqual({p["archiveName"] for p in jobs}, {self.playlist["archiveName"]})
        self.assertEqual([len(p["selectedEntries"]) for p in jobs], [1, 1])

    def reconcile(self, records=None, reviews=None):
        with patch.object(library, "local_records", return_value=records or {}):
            library.reconcile(self.inventory, [self.playlist], self.music, self.state, reviews or [])
        return self.inventory["playlists"]["p"]["tracks"]

    def test_first_check_baseline_additions_removals_duplicates_and_placeholders(self):
        initial = self.snapshot([entry(),entry(),{"title":"[Private video]","id":"hidden"}])
        self.assertEqual(len({row["id"] for row in initial["tracks"]}),3)
        self.assertFalse(any(row["isNew"] for row in initial["tracks"]))
        updated = self.snapshot([entry(),entry("two"),{"title":"[Private video]","id":"hidden"}])
        self.assertEqual([row["sourceID"] for row in updated["tracks"] if row["present"]],["one","two","hidden"])
        self.assertTrue(next(row for row in updated["tracks"] if row["sourceID"]=="two")["isNew"])
        self.assertEqual(sum(not row["present"] for row in updated["tracks"]),1)
        self.assertTrue(next(row for row in updated["tracks"] if row["sourceID"]=="hidden")["sourceIssue"])

    def test_soundcloud_enrichment_shares_deadline_and_rejects_changed_membership(self):
        playlist = {**self.playlist, "service": "SoundCloud", "url": "https://soundcloud.com/artist/sets/list"}
        sparse = {"entries": [{"id": "123", "url": "https://api-v2.soundcloud.com/tracks/123"}]}
        enriched = {"entries": [{**sparse["entries"][0], "title": "Known title", "artist": "Known artist"}]}
        with patch.dict(os.environ, YT_DLP_REAL_BIN="test-downloader"), patch.object(library, "_metadata_json", side_effect=[sparse, enriched]) as reader:
            rows = library.metadata_entries(playlist, self.music, self.state, self.root / "stop")
        self.assertEqual(rows[0]["title"], "Known title")
        self.assertEqual(reader.call_count, 2)
        first, second = reader.call_args_list
        self.assertEqual(first.args[2], second.args[2], "enrichment must use the original deadline")
        self.assertIn("--skip-download", second.args[0])
        self.assertNotIn("--download-archive", second.args[0])
        changed = {"entries": [{"id": "456", "title": "Different track"}]}
        with patch.dict(os.environ, YT_DLP_REAL_BIN="test-downloader"), patch.object(library, "_metadata_json", side_effect=[sparse, changed]):
            with self.assertRaisesRegex(ValueError, "conflicting"):
                library.metadata_entries(playlist, self.music, self.state, self.root / "stop")
        rows = library.update_membership({}, [{"id": "123", "url": sparse["entries"][0]["url"], "title": "Blocked", "availability": "unavailable"}], playlist)["tracks"]
        self.assertTrue(rows[0]["sourceIssue"])

    def test_history_is_unverified_but_missing_known_files_are_retryable(self):
        self.snapshot()
        archive = self.state / ".playlist-archives/youtube__test.txt"
        archive.parent.mkdir(); archive.write_text("youtube one\n")
        self.assertEqual(self.reconcile()[0]["downloadState"],"unverified")
        records={"Test/First.m4a":{"keys":["youtube:id:one"],"title":"First","artist":"Artist","signature":[1,2]}}
        self.inventory["playlists"]["p"]["tracks"][0]["artworkURL"]="https://example.test/image.jpg"
        self.assertEqual(self.reconcile(records)[0]["downloadState"],"downloaded")
        self.assertEqual(self.reconcile()[0]["downloadState"],"missing")

    def test_anonymous_placeholders_are_not_correlated_and_source_edits_keep_history(self):
        first=self.snapshot([{"title":"Unknown"}])["tracks"][0]["id"]
        second=self.snapshot([{"title":"Unknown"}])["tracks"]
        self.assertEqual(len(second),1);self.assertNotEqual(first,second[0]["id"])
        self.snapshot([entry()])
        self.playlist["url"]='https://www.youtube.com/playlist?list=changed'
        changed=self.snapshot([entry('two')])
        self.assertEqual({row['sourceID'] for row in changed['tracks']},{'one','two'})
        self.assertFalse(next(row for row in changed['tracks'] if row['sourceID']=='one')['present'])

    def test_downloaded_audio_warnings_are_separate_from_file_presence(self):
        self.snapshot()
        self.inventory['playlists']['p']['tracks'][0]['artworkURL']='https://example.test/cover'
        rows=self.reconcile({'Test/First.m4a':{'keys':['youtube:id:one'],'signature':[1,2],'audioWarning':'Source is silent'}})
        self.assertEqual(rows[0]['downloadState'],'downloaded');self.assertEqual(rows[0]['issue'],'Source is silent')

    def test_reuse_elsewhere_is_missing_here_and_title_alone_never_matches(self):
        self.snapshot()
        rows=self.reconcile({"Other/First.m4a":{"keys":["youtube:id:one"],"title":"First"},"Test/First.m4a":{"keys":[],"title":"Artist - First"}})
        self.assertEqual(rows[0]["downloadState"],"missing")
        self.assertTrue(rows[0]["reusable"])

    def test_downloaded_replacement_satisfies_original_only_in_its_playlist(self):
        self.snapshot()
        review=dict(id="r",playlist="Test",sourceID="one",originalURL="",candidateURL="https://www.youtube.com/watch?v=alternative",status="downloaded")
        record={"keys":["youtube:id:alternative"],"title":"First","signature":[1,2]}
        self.inventory["playlists"]["p"]["tracks"][0]["artworkURL"]="https://example.test/image.jpg"
        rows=self.reconcile({"Test/First.m4a":record},[review])
        self.assertEqual(rows[0]["downloadState"],"downloaded");self.assertTrue(rows[0]["replacement"])
        self.assertEqual(self.reconcile({"Other/First.m4a":record},[review])[0]["downloadState"],"missing")

    def test_failed_partial_and_canceled_checks_keep_complete_membership(self):
        self.snapshot()
        for error in (ValueError("Partial response"), TimeoutError("Timed out"), InterruptedError("Canceled")):
            before=copy.deepcopy(self.inventory["playlists"]["p"]["tracks"])
            with patch.object(library,"metadata_entries",side_effect=error),contextlib.redirect_stdout(io.StringIO()):
                successful=library.check_playlists(self.inventory,[self.playlist],self.music,self.state,self.root/"stop")
            self.assertEqual(successful,set());self.assertEqual(self.inventory["playlists"]["p"]["tracks"],before)
            self.assertTrue(self.inventory["playlists"]["p"]["checkError"])

    def test_failed_playlist_does_not_prevent_later_checks(self):
        second={**self.playlist,"id":"q","name":"Other"}
        with patch.object(library,"metadata_entries",side_effect=[ValueError("private"),[entry("two")]]),contextlib.redirect_stdout(io.StringIO()):
            successful=library.check_playlists(self.inventory,[self.playlist,second],self.music,self.state,self.root/"stop")
        self.assertEqual(successful,{"q"})

    def test_selected_scope_and_explicit_approval_are_separate(self):
        snapshot=self.snapshot([entry(),entry("two"),entry("three")]);self.reconcile()
        rows=snapshot["tracks"];rows[0]["reviewIDs"]=["r"]
        reviews=[dict(id="r",candidateURL="https://www.youtube.com/watch?v=other",selectedForSync=True)]
        self.assertEqual(library.select_entries(snapshot,{rows[0]["id"]},reviews),[])
        self.assertEqual(len(library.select_entries(snapshot,{rows[0]["id"]},reviews,True)),1)
        reviews[0]["selectedForSync"]=False
        self.assertEqual([value["id"] for value in library.select_entries(snapshot,{rows[1]["id"]},reviews)],["two"])

    def fake_downloader(self):
        tool=self.root/"downloader"
        tool.write_text("#!/usr/bin/env python3\n" + '''import json,os,shutil,sys,time
from pathlib import Path
args=sys.argv[1:]; root=Path(os.environ['LIBRARY_TEST_ROOT'])
if '--dump-single-json' in args:
    if (root/'slow').exists():time.sleep(10)
    values=json.loads((root/'entries.json').read_text())
    print(json.dumps(dict(entries=values,playlist_count=len(values)+(1 if (root/'partial').exists() else 0))))
    raise SystemExit(0)
identifier=args[-1].split('v=')[-1]
entries=json.loads((root/'entries.json').read_text())
track=next(t for t in entries if t['id']==identifier)
output=Path(args[args.index('--output')+1].replace('%(title)s',track['title']).replace('%(id)s',identifier).replace('%(ext)s','m4a'))
output.parent.mkdir(parents=True,exist_ok=True)
shutil.copyfile(root/'source.m4a',output)
from mutagen.mp4 import MP4
audio=MP4(output);audio['\\xa9nam']=[track['title']];audio['\\xa9ART']=['Artist'];audio['\\xa9cmt']=[args[-1]];audio.save()
with open(args[args.index('--download-archive')+1],'a') as h:h.write('youtube '+identifier+'\\n')
with open(root/'downloads','a') as h:h.write(identifier+'\\n')
print('APP_FINAL_OUTPUT\\t'+json.dumps(str(output)))
''')
        tool.chmod(0o755)
        return tool

    def test_metadata_process_rejects_partial_results_and_honors_deadline_and_cancel(self):
        tool=self.fake_downloader();(self.root/'entries.json').write_text(json.dumps([entry()]))
        stop=self.root/'stop'
        with patch.dict(os.environ,YT_DLP_REAL_BIN=str(tool),LIBRARY_TEST_ROOT=str(self.root)):
            (self.root/'partial').touch()
            with self.assertRaisesRegex(ValueError,"only part"):
                library.metadata_entries(self.playlist,self.music,self.state,stop)
            (self.root/'partial').unlink();(self.root/'slow').touch()
            with self.assertRaises(TimeoutError):library.metadata_entries(self.playlist,self.music,self.state,stop,timeout=.1)
            stop.touch()
            with self.assertRaises(InterruptedError):library.metadata_entries(self.playlist,self.music,self.state,stop)

    def test_check_only_and_selected_download_preserve_unselected_files_and_history(self):
        ffmpeg=ROOT/'build/macos/Playlist Sync.app/Contents/Resources/runtime/bin/ffmpeg'
        if not ffmpeg.exists():self.skipTest("Bundled FFmpeg unavailable")
        subprocess.run([str(ffmpeg),'-v','error','-f','lavfi','-i','sine=duration=0.1','-c:a','aac',str(self.root/'source.m4a')],check=True)
        tool=self.fake_downloader();(self.root/'entries.json').write_text(json.dumps([entry(),entry("two","Artist - Second")]))
        target=self.music/'Test';target.mkdir()
        untouched=target/'Unselected - Song (Official Audio).m4a';shutil.copyfile(self.root/'source.m4a',untouched)
        audio=MP4(untouched);audio['©cmt']=['https://www.youtube.com/watch?v=unselected'];audio.save()
        before=untouched.read_bytes()
        archive=self.state/'.playlist-archives/youtube__test.txt';archive.parent.mkdir();archive.write_text('youtube one\nyoutube unselected\n')
        job=dict(mode='check',library=str(self.music),state=str(self.state),stop=str(self.root/'stop'),playlists=[self.playlist],playlistIDs=['p'],reviews=[])
        with patch.dict(os.environ,YT_DLP_REAL_BIN=str(tool),LIBRARY_TEST_ROOT=str(self.root),APP_DOWNLOAD_WORKERS='1',APP_AUDIO_PROFILE='',NORMALIZE_TRACK_METADATA='1'),contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(library.execute(job),0)
            self.assertEqual(archive.read_text(),'youtube one\nyoutube unselected\n')
            self.assertEqual(untouched.read_bytes(),before)
            self.assertFalse((self.root/'downloads').exists())
            saved=library.load_inventory(self.state);row=saved['playlists']['p']['tracks'][0]
            self.assertEqual(row['downloadState'],'unverified')
            job.update(mode='download',tracks=[dict(playlistID='p',trackID=row['id'])],retryOriginal=True)
            self.assertEqual(library.execute(job),0)
        self.assertEqual((self.root/'downloads').read_text().splitlines(),['one'])
        self.assertEqual(untouched.read_bytes(),before);self.assertTrue(untouched.is_file())
        self.assertEqual(set(archive.read_text().splitlines()),{'youtube one','youtube unselected'})
        rows=library.load_inventory(self.state)['playlists']['p']['tracks']
        self.assertEqual([row['downloadState'] for row in rows],['downloaded','missing'])
        self.assertTrue((target/'First.m4a').is_file())
        (target/'First.m4a').unlink()
        job.update(mode='reconcile');job.pop('tracks')
        with patch.dict(os.environ,YT_DLP_REAL_BIN=str(tool)),contextlib.redirect_stdout(io.StringIO()):library.execute(job)
        self.assertEqual(library.load_inventory(self.state)['playlists']['p']['tracks'][0]['downloadState'],'missing')

    def test_selected_download_with_a_leading_dash_id_finishes_cleanup_and_archiving(self):
        ffmpeg = ROOT / 'build/macos/Playlist Sync.app/Contents/Resources/runtime/bin/ffmpeg'
        if not ffmpeg.exists():
            self.skipTest("Bundled FFmpeg unavailable")
        subprocess.run([str(ffmpeg), '-v', 'error', '-f', 'lavfi', '-i', 'sine=duration=0.1',
                        '-c:a', 'aac', str(self.root / 'source.m4a')], check=True)
        selected = entry('-JhwxTen6yA', 'Artist - Leading dash song')
        tool = self.fake_downloader()
        (self.root / 'entries.json').write_text(json.dumps([selected]))
        snapshot = self.snapshot([selected])
        library.emit_inventory(self.state, self.inventory)
        job = dict(mode='download', library=str(self.music), state=str(self.state), stop=str(self.root / 'stop'),
                   playlists=[self.playlist], playlistIDs=['p'], reviews=[], retryOriginal=True,
                   tracks=[dict(playlistID='p', trackID=snapshot['tracks'][0]['id'])])
        with patch.dict(os.environ, YT_DLP_REAL_BIN=str(tool), LIBRARY_TEST_ROOT=str(self.root),
                        APP_DOWNLOAD_WORKERS='1', APP_AUDIO_PROFILE='', NORMALIZE_TRACK_METADATA='1'), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(library.execute(job), 0)
        self.assertTrue((self.music / 'Test/Leading dash song.m4a').is_file())
        self.assertIn('youtube -JhwxTen6yA', (self.state / '.playlist-archives/youtube__test.txt').read_text())
        self.assertEqual(library.load_inventory(self.state)['playlists']['p']['tracks'][0]['downloadState'], 'downloaded')

    def test_parallel_completions_serialize_inventory_publication(self):
        self.snapshot([entry(),entry('two')]);self.reconcile()
        library.emit_inventory(self.state,self.inventory)
        barrier=threading.Barrier(2)
        concurrent=0; maximum=0; guard=threading.Lock()
        write=library.atomic_json
        def atomic(path,value):
            nonlocal concurrent,maximum
            with guard:
                concurrent+=1;maximum=max(maximum,concurrent)
            try:
                time.sleep(.02);write(path,value)
            finally:
                with guard:concurrent-=1
        def finish(*args,**kwargs):
            barrier.wait(timeout=3)
            library.runner.finish_track(args[5],args[6],'downloaded',args[7],args[8])
            return 'downloaded'
        rows=self.inventory['playlists']['p']['tracks']
        job=dict(mode='download',library=str(self.music),state=str(self.state),stop=str(self.root/'stop'),playlists=[self.playlist],tracks=[dict(playlistID='p',trackID=row['id']) for row in rows])
        with patch.dict(os.environ,YT_DLP_REAL_BIN='/usr/bin/true',APP_DOWNLOAD_WORKERS='2'),patch.object(library,'atomic_json',side_effect=atomic),patch.object(library.runner,'process_track',side_effect=finish),contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(library.execute(job),0)
        self.assertEqual(maximum,1,'parallel workers must never share a staging inventory write')


if __name__ == '__main__':
    unittest.main()
