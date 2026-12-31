"""Track identity must survive interleaved console output and transient errors."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
import app_playlist_runner as runner

class FailureIdentityTests(unittest.TestCase):
    def test_rejected_soundcloud_session_never_downloads_a_public_fallback(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            binary = root / "downloader"
            media = root / "media-requested"
            archive = root / "archive.txt"
            binary.write_text('''#!/usr/bin/env python3
import sys,time
from pathlib import Path
print('WARNING: [soundcloud] Provided authorization token is invalid. Continuing as guest',flush=True)
time.sleep(.3)
Path(MEDIA_PATH).write_text('public stream')
Path(ARCHIVE_PATH).write_text('soundcloud 123\\n')
'''.replace("MEDIA_PATH", repr(str(media))).replace("ARCHIVE_PATH", repr(str(archive))))
            binary.chmod(0o755)
            entries = [dict(id="123", title="Original song", ie_key="Soundcloud", webpage_url="https://soundcloud.com/artist/song")]
            output = io.StringIO()
            with patch.dict(os.environ, APP_AUDIO_PROFILE=""), contextlib.redirect_stdout(output):
                counts, _ = runner.run_entries(str(binary), ["--download-archive", str(archive)], archive,
                                               entries, "Test", None, 1)
            self.assertEqual(counts["failed"], 1)
            self.assertFalse(media.exists(), "an expired session must not silently select public-quality audio")
            self.assertFalse(runner.archive_keys(archive))
            self.assertIn("Reconnect", output.getvalue())

    def test_parallel_failures_retain_metadata_from_each_source_entry(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary); binary=root/'downloader'
            binary.write_text('#!/usr/bin/env python3\nimport sys,time\nid=sys.argv[-1].rsplit("/",1)[-1]\ntime.sleep(.03 if id=="111" else .01)\nprint("ERROR: [soundcloud] "+id+": This video is DRM protected")\nraise SystemExit(1)\n')
            binary.chmod(0o755)
            entries=[dict(id=key,title=title,uploader=artist,duration=123,ie_key='Soundcloud',webpage_url='https://soundcloud.com/artist/'+key) for key,title,artist in [('111','First song','First artist'),('222','Second song','Second artist')]]
            output=io.StringIO()
            with contextlib.redirect_stdout(output):
                counts,_=runner.run_entries(str(binary),[],None,entries,'Test',None,2)
            events=[json.loads(line.split('\t',1)[1]) for line in output.getvalue().splitlines() if line.startswith('APP_EVENT\t')]
            finished={event['sourceID']:event for event in events if event['event']=='trackFinished'}
            self.assertEqual(counts['failed'],2)
            self.assertEqual(finished['111']['sourceArtist'],'First artist')
            self.assertEqual(finished['222']['sourceTitle'],'Second song')
            self.assertEqual(finished['222']['sourceDuration'],123)

    def test_reports_keep_identity_and_remove_failures_resolved_by_retry(self):
        import csv
        from download_failures import write_reports
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);log=root/'run.log';paths=[root/str(index) for index in range(5)]
            failed=dict(event='trackFinished',playlist='Test',trackKey='soundcloud:111',status='failed',sourceID='111',sourceTitle='First song',sourceArtist='Artist',sourceDuration=123,sourceURL='https://soundcloud.com/a/first',diagnostic='ERROR: [soundcloud] 111: This video is DRM protected')
            other={**failed,'trackKey':'soundcloud:222','sourceID':'222','sourceTitle':'Second song'}
            recovered={**failed,'status':'downloaded'}
            log.write_text('\n'.join('APP_EVENT\t'+json.dumps(row) for row in [failed,other,recovered]))
            self.assertTrue(write_reports(log,'SoundCloud','Test','https://soundcloud.com/a/sets/test',paths))
            with paths[-1].open() as handle: rows=list(csv.reader(handle,delimiter='\t'))
            self.assertEqual(len(rows),1)
            self.assertEqual(rows[0][1:6],['222','https://soundcloud.com/a/first','Second song','Artist','123'])
            self.assertNotIn('First song',paths[0].read_text())

    def test_format_and_network_errors_are_not_misclassified_as_removed_songs(self):
        from download_failures import category,describe_error
        self.assertEqual(category('Requested format is not available'),'format')
        self.assertEqual(category('Unable to download JSON metadata: HTTP Error 403: Forbidden'),'forbidden')
        self.assertEqual(category('HTTP Error 504: Gateway Time-out'),'network')
        self.assertIn('Free space',describe_error('[Errno 28] No space left on device'))
        self.assertIn('Reconnect',describe_error('Sign in to confirm your age'))

    def test_missing_soundcloud_playlist_entry_recovers_identity_by_id_without_media(self):
        from unittest.mock import patch
        import subprocess
        import drm_replacements as drm
        metadata=dict(id='111',title='Recovered song',uploader='Artist',duration=123,webpage_url='https://soundcloud.com/artist/recovered')
        with tempfile.TemporaryDirectory() as temporary, patch.object(drm,'run_tool',return_value=subprocess.CompletedProcess([],0,json.dumps(metadata))) as lookup:
            track=drm.resolve_source_track('Test','111','https://soundcloud.com/artist/sets/test','yt-dlp',10,Path(temporary)/'log',playlist_records=[])
        self.assertEqual(track.title,'Recovered song')
        arguments=lookup.call_args.args[0]
        self.assertIn('--skip-download',arguments)
        self.assertIn('--ignore-no-formats-error',arguments)
        self.assertEqual(arguments[-1],'https://api-v2.soundcloud.com/tracks/111')

    def test_partial_first_track_does_not_poison_later_playlist_metadata_lookup(self):
        import csv
        import subprocess
        from unittest.mock import patch
        import drm_replacements as drm
        playlist='https://soundcloud.com/artist/sets/test'
        entry=dict(id='222',title='Recovered second',uploader='Artist',duration=123,webpage_url='https://soundcloud.com/artist/second')
        def tool(command,*args):
            data=json.dumps(entry) if command[-1]==playlist else ''
            return subprocess.CompletedProcess(command,0,data)
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            with (root/'drm_protected.tsv').open('w',newline='') as handle:
                writer=csv.writer(handle,delimiter='\t');writer.writerow(['Test','111',playlist,'First song','Artist','123']);writer.writerow(['Test','222',playlist])
            with patch.object(drm,'run_tool',side_effect=tool) as calls, patch.dict(os.environ,{'REQUIRE_EXPLICIT_APPROVAL':'1'}):
                drm.main(['discover','--run-dir',str(root),'--yt-dlp','/usr/bin/true'])
            self.assertTrue(any(call.args[0][-1]==playlist for call in calls.call_args_list))
            with (root/'drm_replacements.tsv').open() as handle:rows=list(csv.DictReader(handle,delimiter='\t'))
            self.assertEqual(rows[1]['soundcloud_title'],'Recovered second')
