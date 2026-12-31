"""Exercise source evidence, known defects, preservation and reviewed repairs."""
import array
import base64
import contextlib
import io
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import audio_processing as audio
import audio_qc as qc
import audio_review as review
import download_settings
import content_dedup
import playlist_library
from desktop_platform import exclusive_lock


class AudioQCTests(unittest.TestCase):
    def setUp(self):
        self.ffmpeg = os.environ.get('TEST_FFMPEG_LOCATION', 'ffmpeg')
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name); self.rate=48000

    def fixture(self, defect=None, seconds=3, channels=2):
        values=array.array('f')
        for n in range(int(seconds*self.rate)):
            normal=.1*math.sin(2*math.pi*997*n/self.rate)
            left=normal
            if defect=='clip': left=max(-.25,min(.25,.8*math.sin(2*math.pi*997*n/self.rate)))
            if defect=='attenuated_clip': left=.3*max(-.25,min(.25,.8*math.sin(2*math.pi*997*n/self.rate)))
            if defect in {'click','dynamic'} and n==self.rate: left=.95
            if defect=='dynamic' and n!=self.rate: left=normal*.02
            if defect=='gap' and self.rate<n<2*self.rate: left=0
            if defect=='dc': left=normal+.03
            right=-left if defect=='phase' else normal
            values.extend([left,right][:channels])
        raw=self.root/(str(defect)+'.pcm'); raw.write_bytes(values.tobytes())
        path=raw.with_suffix('.wav')
        subprocess.run([self.ffmpeg,'-v','error','-f','f32le','-ar',str(self.rate),'-ac',str(channels),'-i',str(raw),'-c:a','pcm_f32le',str(path)],check=True)
        return path

    def scan(self, path):
        return qc.scan_pcm(path,audio.analyze_audio(path,self.ffmpeg),self.ffmpeg)

    def finish(self, path, **kwargs):
        return audio.process_audio(path,ffmpeg=self.ffmpeg,download_metadata={'id':'fixture','extractor_key':'Youtube'},**kwargs)

    def test_isolated_scan_preserves_diagnostics(self):
        path = self.fixture("click")
        measured = audio.analyze_audio(path, self.ffmpeg)
        self.assertEqual(qc.scan_pcm_isolated(path, measured, self.ffmpeg),
                         qc.scan_pcm(path, measured, self.ffmpeg))

    def test_known_clean_clipping_attenuation_click_and_gap(self):
        self.assertFalse(self.scan(self.fixture())['findings'])
        for defect,kind in [('clip','suspected_clipping'),('attenuated_clip','suspected_clipping'),('click','click'),('gap','gap'),('dc','dc_offset'),('phase','mono_compatibility')]:
            with self.subTest(defect=defect):
                result=self.scan(self.fixture(defect))
                findings=[f for f in result['findings'] if f['kind']==kind]
                self.assertTrue(findings, (defect,result['counts']))
                if defect in {'click','gap'}: self.assertAlmostEqual(findings[0]['start'],1,delta=.002)
                self.assertTrue(result['experimental'])

    def test_dynamic_source_is_quieter_without_limiting_or_eq(self):
        result=self.finish(self.fixture('dynamic',channels=1))
        self.assertEqual(result['profile'],'loudness')
        self.assertEqual(result['output_status'],'headroom_limited')
        self.assertLess(result['output']['integrated_lufs'],-16.8)
        self.assertLessEqual(result['output']['true_peak_dbtp'],-2)
        self.assertEqual(result['peak_control'],'none')
        self.assertEqual(result['eq_db'],{'bass':0.0,'high':0.0})
        self.assertTrue(result['needs_review'])

    def test_source_audit_ignores_credentials_and_distinguishes_exposed_formats(self):
        selected={'format_id':'low','acodec':'aac','url':'secret','http_headers':{'Authorization':'secret'},'formats':[
            {'format_id':'low','acodec':'aac','vcodec':'none','abr':128},
            {'format_id':'high','acodec':'aac','vcodec':'none','abr':256,'format_note':'Premium','url':'secret'},
            {'format_id':'video','acodec':'aac','vcodec':'h264','abr':300},
            {'format_id':'drm','vcodec':'none','has_drm':True}]}
        audit=qc.source_audit(selected,{'codec':'aac'})
        self.assertTrue(audit['fallback']);self.assertEqual(len(audit['alternatives']),2)
        self.assertNotIn('secret',json.dumps(audit));self.assertNotIn('url',json.dumps(audit))
        self.assertEqual(qc.source_audit({'format_id':'download','format_note':'Original'},{'codec':'pcm_s24le'})['tier'],'original_download')
        self.assertEqual(qc.source_audit({'format_note':'Premium'},{'codec':'aac'})['tier'],'hq_stream')
        self.assertEqual(qc.source_audit({}, {'codec':'unknown'})['selection'],'ranking_unverified')

    def test_youtube_high_stream_and_soundcloud_original_are_ranked_as_audio(self):
        high = dict(format_id="774", acodec="opus", vcodec="none", format_note="high", abr=259.617)
        storyboard = dict(format_id="sb0", acodec="none", vcodec="none", format_note="storyboard")
        quality = qc.source_audit({**high, "formats": [high, storyboard]}, {"codec": "opus"})
        self.assertEqual(quality["tier"], "hq_stream")
        self.assertEqual(quality["selection"], "highest_exposed_rank")
        self.assertEqual(quality["alternatives"], [high])
        self.assertEqual(quality["warnings"], [])
        self.assertFalse(quality["lossless_codec"])
        original = dict(format_id="download", vcodec="none", format_note="Original", ext="wav")
        quality = qc.source_audit({**original, "formats": [original]}, {"codec": "pcm_s24le"})
        self.assertEqual(quality["selection"], "highest_exposed_rank")

    def test_migration_changes_balanced_once_and_preserves_explicit_reenable(self):
        prefs,changed=download_settings.migrate_preferences({'audioProfile':'balanced'})
        self.assertTrue(changed);self.assertEqual(prefs['audioProfile'],'loudness')
        prefs['audioProfile']='balanced'
        again,changed=download_settings.migrate_preferences(prefs)
        self.assertFalse(changed);self.assertEqual(again['audioProfile'],'balanced')
        self.assertEqual(download_settings.DEFAULTS['audioProfile'],'loudness')

    def test_check_only_finishes_incompatible_input_without_gain_and_keeps_report(self):
        path = self.fixture()
        result = self.finish(path, profile="original")
        output = Path(result["output_path"])
        self.assertEqual(result["output_status"], "check_only")
        self.assertEqual(result["processing_gain_db"], 0)
        self.assertEqual(result["output"]["codec"], "aac")
        self.assertFalse(path.exists())
        self.assertFalse((self.root / ".playlist-sync-originals").exists())
        self.assertEqual(review.details(output)["status"], "checked")
        self.assertIn("youtube:id:fixture", content_dedup._tag_data(output)[2])

    def test_clipping_is_still_reported_after_peak_reduction(self):
        result=self.finish(self.fixture('clip'))
        self.assertLessEqual(result['output']['true_peak_dbtp'],-2)
        self.assertGreater(result['source_diagnostics']['counts']['suspected_clipping'],0)
        self.assertTrue(result['needs_review'])
        self.assertEqual(review.details(Path(result['output_path']))['source_diagnostics'],result['source_diagnostics'])

    def test_preview_and_discard_never_change_library_audio(self):
        result=self.finish(self.fixture('click'));path=Path(result['output_path']);before=path.read_bytes()
        finding=next(f for f in result['output_diagnostics']['findings'] if f['kind']=='click')
        candidate=review.handle(path,{'operation':'prepare','findingID':finding['id']},self.ffmpeg)
        self.assertEqual(path.read_bytes(),before)
        for key in ('current','candidate'):
            self.assertTrue(base64.b64decode(candidate[key].split(',',1)[1]).startswith(b'RIFF'))
        review.handle(path,{'operation':'discard','token':candidate['token']},self.ffmpeg)
        self.assertEqual(path.read_bytes(),before)
        self.assertFalse((path.parent/'.playlist-sync-repairs'/candidate['token']).exists())

    def test_apply_preserves_source_qc_and_survives_restart(self):
        source=self.fixture('click')
        result=self.finish(source);path=Path(result['output_path'])
        finding=next(f for f in result['output_diagnostics']['findings'] if f['kind']=='click')
        candidate=review.handle(path,{'operation':'prepare','findingID':finding['id']},self.ffmpeg)
        applied=review.handle(path,{'operation':'apply','token':candidate['token']},self.ffmpeg)
        self.assertEqual(applied['report']['repair_history'][0]['id'],finding['id'])
        self.assertEqual(applied['report']['source_diagnostics'], result['source_diagnostics'])
        self.assertFalse((self.root / '.playlist-sync-originals').exists())
        self.assertEqual(review.details(path)['repair_history'],applied['report']['repair_history'])
        self.assertEqual(review.details(path)['output']['codec'],'aac')
        self.assertFalse(list(path.parent.glob('*.pending')))

    def test_repair_preserves_unselected_channel_and_timing(self):
        source=self.fixture('click');finding=next(f for f in self.scan(source)['findings'] if f['kind']=='click')
        work=self.root/'work';work.mkdir()
        repaired=review.repair_pcm(source,[finding],work,self.ffmpeg,None)
        decoded=[]
        for p in (source,repaired):
            raw=subprocess.check_output([self.ffmpeg,'-v','error','-i',str(p),'-map','0:a:0','-c:a','pcm_f32le','-f','f32le','pipe:1'])
            values=array.array('f');values.frombytes(raw);decoded.append(values)
        self.assertEqual(len(decoded[0]),len(decoded[1]))
        self.assertEqual(decoded[0][1::2],decoded[1][1::2])
        self.assertNotEqual(decoded[0][0::2],decoded[1][0::2])

    def test_stale_candidate_changed_original_and_cancellation_are_rejected(self):
        result=self.finish(self.fixture('click'));path=Path(result['output_path'])
        finding=next(f for f in result['output_diagnostics']['findings'] if f['kind']=='click')
        candidate=review.handle(path,{'operation':'prepare','findingID':finding['id']},self.ffmpeg)
        stop=self.root/'stop';stop.touch();before=path.read_bytes()
        with self.assertRaises(InterruptedError):review.handle(path,{'operation':'apply','token':candidate['token']},self.ffmpeg,stop)
        self.assertEqual(path.read_bytes(),before);stop.unlink()
        from audio_metadata import write_audio_metadata
        write_audio_metadata(path,{'©nam':['Changed']})
        with self.assertRaisesRegex(ValueError,'changed'):review.handle(path,{'operation':'apply','token':candidate['token']},self.ffmpeg)
        self.assertEqual(review.details(path)['status'],'checked')

    def test_legacy_details_never_start_an_audio_scan(self):
        source=self.fixture()
        with patch.object(qc,'scan_pcm',side_effect=AssertionError('must not scan')):
            self.assertEqual(review.details(source)['status'],'legacy')

    def test_locator_and_library_lock_reject_unsafe_paths(self):
        library=self.root/'library';library.mkdir();(library/'Songs').mkdir()
        playlists=[dict(id='p',name='Songs')]
        inventory={'playlists':{'p':{'tracks':[dict(id='t',localPath='../outside.wav')]}}}
        with self.assertRaises(ValueError):review.locate(library,playlists,inventory,{'playlistID':'p','trackID':'t'})
        with exclusive_lock(library/'.playlist-sync.lock'):
            with self.assertRaises(RuntimeError):
                with exclusive_lock(library/'.playlist-sync.lock'):pass

    def test_identical_download_bytes_keep_distinct_track_reports(self):
        source=self.fixture();second=self.root/'other.wav';second.write_bytes(source.read_bytes())
        one=audio.process_audio(source,ffmpeg=self.ffmpeg,download_metadata={'id':'one','extractor_key':'Youtube'})
        two=audio.process_audio(second,ffmpeg=self.ffmpeg,download_metadata={'id':'two','extractor_key':'Youtube'})
        self.assertEqual(one['source_sha256'],two['source_sha256'])
        self.assertNotEqual(one['report_id'],two['report_id'])
        self.assertEqual(qc.read_report(Path(one['output_path']))['source_identity']['id'],'one')
        self.assertEqual(qc.read_report(Path(two['output_path']))['source_identity']['id'],'two')
        self.assertEqual(len(review.catalog(self.root)['report']['entries']),2)

    def test_failed_apply_restores_report_and_current_file(self):
        result=self.finish(self.fixture('click'));path=Path(result['output_path']);before=path.read_bytes()
        old_report=qc.read_report(path)
        finding=next(f for f in result['output_diagnostics']['findings'] if f['kind']=='click')
        candidate=review.handle(path,{'operation':'prepare','findingID':finding['id']},self.ffmpeg)
        replace=audio.os.replace
        def fail_publication(source,destination):
            if Path(source).name=='finished.m4a' and Path(destination)==path:raise OSError('Synthetic publication failure')
            return replace(source,destination)
        with patch.object(audio.os,'replace',side_effect=fail_publication):
            with self.assertRaises(OSError):review.handle(path,{'operation':'apply','token':candidate['token']},self.ffmpeg)
        self.assertEqual(path.read_bytes(),before)
        self.assertEqual(qc.read_report(path),old_report)
        self.assertEqual(review.details(path)['status'],'checked')
        self.assertFalse(list((path.parent/'.playlist-sync-audio').glob('*.pending')))

    def test_legacy_report_with_a_changed_backup_does_not_use_it(self):
        source = self.fixture("click")
        original = source.read_bytes()
        result = self.finish(source)
        path = Path(result["output_path"])
        backup_directory = self.root / ".playlist-sync-originals"
        backup_directory.mkdir()
        backup = backup_directory / "source.wav"
        backup.write_bytes(original)
        record = {**result, "original_file": backup.name}
        self.assertEqual(review.original(path, record), backup)
        backup.write_bytes(original + b"changed")
        with self.assertRaisesRegex(ValueError, "original source"):
            review.original(path, record)

    def test_short_overrange_audio_gets_headroom_even_without_measurable_lufs(self):
        source=self.fixture('click',seconds=.2)
        # A 100 ms clipped block is loud enough to have meaningful peaks, but
        # shorter than a standard integrated-loudness measurement block.
        subprocess.run([self.ffmpeg,'-v','error','-y','-f','lavfi','-i','sine=frequency=997:duration=0.1','-af','volume=12','-c:a','pcm_f32le',str(source)],check=True)
        result=self.finish(source)
        self.assertLessEqual(result['output']['true_peak_dbtp'],-2)

    def test_clean_signal_retains_loudness_and_timing_after_aac(self):
        result = self.finish(self.fixture())
        self.assertEqual(result["output"]["codec_profile"], "LC")
        self.assertAlmostEqual(result["output"]["duration"], result["input"]["duration"], delta=0.05)
        self.assertAlmostEqual(result["output"]["integrated_lufs"], -10, delta=0.8)
        self.assertLessEqual(result["output"]["true_peak_dbtp"], -2)
        self.assertEqual(result["peak_control"], "none")

    def test_lossy_versions_and_intentional_saturation_remain_review_only(self):
        source=self.fixture('clip')
        for codec,ext,options in [('aac','m4a',[]),('opus','opus',['-strict','experimental'])]:
            target=self.root/('encoded.'+ext)
            subprocess.run([self.ffmpeg,'-v','error','-i',str(source),'-c:a',codec,*options,str(target)],check=True)
            scan=self.scan(target)
            self.assertTrue(scan['experimental'])
            self.assertIn('miss clipping',scan['limitation'])
        result=self.finish(source)
        self.assertTrue(result['needs_review'])
        self.assertEqual(result['repair_history'],[],'intentional clipping is never repaired automatically')

    def test_check_only_artwork_is_embedded_in_the_final_m4a(self):
        from mutagen.mp4 import MP4
        source = self.fixture()
        cover = self.root / "cover.png"
        subprocess.run([self.ffmpeg, "-v", "error", "-f", "lavfi", "-i",
                        "color=blue:size=32x32", "-frames:v", "1", str(cover)], check=True)
        result = self.finish(source, profile="original", artwork=cover)
        self.assertEqual(bytes(MP4(result["output_path"])["covr"][0]), cover.read_bytes())

    def test_processed_aac_removes_inherited_player_gain(self):
        from mutagen.mp4 import MP4
        result = self.finish(self.fixture())
        path = Path(result["output_path"])
        tags = MP4(path)
        del tags[audio.MARKER]
        gain = "----:com.apple.iTunes:replaygain_track_gain"
        tags[gain] = [b"8 dB"]
        tags.save()
        audio.process_audio(path, ffmpeg=self.ffmpeg)
        self.assertNotIn(gain, MP4(path))

    def test_check_only_repair_keeps_aac_and_retains_report_identity(self):
        source = self.fixture("click")
        result = self.finish(source, profile="original", source_stream={"format_id": "download"})
        output = Path(result["output_path"])
        finding = next(f for f in result["output_diagnostics"]["findings"] if f["kind"] == "click")
        candidate = review.handle(output, {"operation": "prepare", "findingID": finding["id"]}, self.ffmpeg)
        review.handle(output, {"operation": "apply", "token": candidate["token"]}, self.ffmpeg)
        report = qc.read_report(output)
        self.assertEqual(report["report_id"], result["report_id"])
        self.assertEqual(report["source_identity"], result["source_identity"])
        self.assertEqual(report["source_quality"]["tier"], "original_download")
        self.assertEqual(report["output_status"], "repair_only")
        self.assertEqual(report["output"]["codec"], "aac")
        self.assertFalse((self.root / ".playlist-sync-originals").exists())

    def test_upstream_processing_tag_without_local_evidence_is_not_reused(self):
        result=self.finish(self.fixture());path=Path(result['output_path'])
        incoming=self.root/'incoming';incoming.mkdir();copied=incoming/'download.m4a'
        copied.write_bytes(path.read_bytes())
        again=audio.process_audio(copied,ffmpeg=self.ffmpeg,download_metadata={'id':'different','extractor_key':'Soundcloud'})
        self.assertNotEqual(again['status'],'already_processed')
        self.assertEqual(again['source_identity']['id'],'different')
        self.assertFalse((incoming / '.playlist-sync-originals').exists())

    def test_low_frequency_clean_sine_does_not_trigger_flat_peak_warning(self):
        path=self.root/'bass.wav'
        subprocess.run([self.ffmpeg,'-v','error','-f','lavfi','-i','sine=frequency=40:sample_rate=48000:duration=2','-c:a','pcm_f32le',str(path)],check=True)
        self.assertNotIn('suspected_clipping',self.scan(path)['counts'])

    def test_check_only_report_rename_keeps_identical_payload_identities_distinct(self):
        first=self.fixture();second=self.root/'two.wav';second.write_bytes(first.read_bytes())
        one=audio.process_audio(first,profile='original',ffmpeg=self.ffmpeg,download_metadata={'id':'one','extractor_key':'Youtube'})
        two=audio.process_audio(second,profile='original',ffmpeg=self.ffmpeg,download_metadata={'id':'two','extractor_key':'Youtube'})
        first, second = Path(one['output_path']), Path(two['output_path'])
        renamed=first.with_name('Renamed.m4a');first.rename(renamed);qc.relocate_reports([(first,renamed)])
        self.assertEqual(qc.read_report(renamed)['report_id'],one['report_id'])
        self.assertEqual(qc.read_report(second)['source_identity']['id'],'two')
