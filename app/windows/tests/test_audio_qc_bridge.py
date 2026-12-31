"""Exercise the Windows QC IPC path without launching a GUI or music service."""
import importlib.util
import io
import json
from pathlib import Path
import sys
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch
ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/'app/windows'));sys.path.insert(0,str(ROOT/'code'))
import host


class InlineThread:
    def __init__(self,target):self.target=target
    def start(self):self.target()


class AudioQCBridgeTests(unittest.TestCase):
    def test_worker_dispatches_real_qc_job(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            library = root / "Empty Café"
            library.mkdir()
            job = root / "job.json"
            job.write_text(json.dumps(dict(mode="audioQC", library=str(library),
                state=str(root / "state"), stop=str(root / "stop"), playlists=[],
                qc=dict(operation="scanFolder"))), encoding="utf-8")
            result = subprocess.run([sys.executable, "-B", str(ROOT / "app/windows/worker.py"),
                "--audio-qc", "--job", str(job)], capture_output=True, encoding="utf-8", timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            event = json.loads(result.stdout.split("APP_EVENT\t", 1)[1])
            self.assertEqual((event["event"], event["operation"]), ("audioQC", "scanFolder"))
            self.assertEqual(event["report"]["entries"], [])

    def test_qc_uses_separate_job_without_authentication_or_download_counters(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);support=root/'support';support.mkdir()
            bridge=host.Bridge(support,root/'resources',root/'worker.exe')
            library=root/'music';library.mkdir()
            bridge._model['libraryPath']=str(library)
            bridge._model['playlists']=[dict(id='p',name='Songs',url='https://www.youtube.com/playlist?list=x',service='YouTube')]
            bridge._window=Mock()
            result={'event':'audioQC','operation':'details','report':{'status':'legacy'}}
            process=Mock(stdout=io.StringIO('APP_EVENT\t'+json.dumps(result)+'\n'))
            process.wait.return_value=0
            before=dict(bridge._model['run'])
            with patch.object(host.threading,'Thread',InlineThread),patch.object(host.subprocess,'Popen',return_value=process) as start,patch.object(host.credentials,'environment',side_effect=AssertionError('must not read accounts')):
                bridge.dispatch(dict(action='audioQC',playlistID='p',reportID='a'*64,operation='details'))
            self.assertIn('--audio-qc',start.call_args.args[0])
            job=Path(start.call_args.args[0][-1])
            self.assertEqual(json.loads(job.read_text())['qc']['reportID'],'a'*64)
            self.assertEqual(bridge._model['run'],before)
            self.assertFalse(bridge._audio_busy)
            self.assertTrue(any('receiveAudioQC' in call.args[0] for call in bridge._window.evaluate_js.call_args_list))

    def test_busy_operation_rejects_repair_action(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);root.joinpath('support').mkdir()
            bridge=host.Bridge(root/'support',root,root/'worker');bridge._window=Mock();bridge._audio_busy=True
            with patch.object(bridge,'_start_audio_qc') as start:
                bridge.dispatch(dict(action='audioQC',playlistID='p',operation='apply',token='a'*32))
                start.assert_not_called()

    def test_existing_balanced_profile_migrates_once(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);support=root/'support';support.mkdir()
            (support/'settings.json').write_text(json.dumps({'preferences':{'audioProfile':'balanced'}}))
            bridge=host.Bridge(support,root,root/'worker')
            self.assertEqual(bridge._model['preferences']['audioProfile'],'loudness')
            self.assertEqual(bridge._model['preferences']['audioQCVersion'],1)
            bridge._model['preferences']['audioProfile']='balanced';bridge._save()
            again=host.Bridge(support,root,root/'worker')
            self.assertEqual(again._model['preferences']['audioProfile'],'balanced')
