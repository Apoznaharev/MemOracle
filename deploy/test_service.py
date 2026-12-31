"""Simulate host failures without access to Docker, Telegram, GitHub or the live database."""
import unittest
import tempfile
from unittest.mock import patch,Mock
from pathlib import Path
import time
import service as s

class Recovery(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root=Path(self.tmp.name)
        (root/'control').mkdir()
        (root/'src').mkdir()
        self.runner=Mock()
        self.reader=Mock(return_value='running unhealthy 0')
        state=patch.multiple(s,ROOT=root,STATE=root/'control',run=self.runner,read=self.reader)
        state.start()
        self.addCleanup(state.stop)
        s.mark('active','a'*40)
        s.mark('previous','b'*40)
        s.mark('activated',str(int(time.time())))
    def test_unhealthy_restarts_then_rolls_back(self):
        s.watch()
        self.runner.assert_called_with(*s.COMPOSE,'restart','bot')
        s.watch()
        s.watch()
        self.runner.assert_any_call('docker','tag',s.PREV,s.PROD)
        self.assertEqual(s.value('active'),'b'*40)
        self.assertEqual(s.value('blocked'),'a'*40)
    def test_healthy_does_not_restart(self):
        self.reader.return_value='running healthy 0'
        s.watch()
        self.runner.assert_not_called()
    def test_interrupted_release(self):
        s.mark('pending','c'*40)
        s.watch()
        self.assertEqual(s.value('blocked'),'c'*40)
        self.assertFalse(s.value('pending'))
    def test_failed_candidate_restores_previous(self):
        def fail_once():
            if not hasattr(self,'failed'):
                self.failed=True
                raise RuntimeError('Health probe failed')
        with patch.multiple(s,remote_head=Mock(return_value='c'*40),approve=Mock(return_value=True),
                            fetch=lambda sha,root:(root/'src').mkdir(),build=Mock(return_value='candidate'),start=Mock(side_effect=fail_once)):
            with self.assertRaisesRegex(RuntimeError,'Health probe failed'):
                s.deploy()
            self.assertEqual(s.start.call_count,2)
        self.assertEqual(s.value('active'),'a'*40)
        self.assertEqual(s.value('blocked'),'c'*40)
        self.assertFalse(s.value('pending'))

if __name__=='__main__': unittest.main(verbosity=2)
