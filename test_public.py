import tempfile
from unittest import TestCase
from unittest.mock import patch
from app import Console


class PublicBoundary(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.c = Console(temp.name)
        self.addCleanup(self.c.engine.db.close)
        self.addCleanup(self.c.brain.close)

    def test_denied_channels(self):
        with patch("subprocess.Popen") as launch:
            for endpoint in ("direct", "codex-direct", "watch", "passive", "diagnostics"):
                with self.assertRaises(ValueError):
                    self.c.dispatch("/api/"+endpoint, {})
            launch.assert_not_called()
        for field in ("send_allowed","read_body"):
            self.assertIs(self.c.state()[field],False)

    def test_synthetic_only_explicit_opt_in(self):
        with patch("dm_engine.Worker.start") as start:
            for data in ({}, {"mode":"codex-synthetic"}, {"mode":"codex-synthetic","consent":1},
                         {"mode":"codex-synthetic","consent":True,"text":"extra"}):
                with self.assertRaises(ValueError):
                    self.c.dispatch("/api/warm",data)
            start.assert_not_called()
            self.c.dispatch("/api/warm",{"mode":"codex-synthetic","consent":True})
            start.assert_called_once()
            self.c.dispatch("/api/control",{"action":"stop"})
            self.assertEqual(self.c.brain.view()["stage"],"STOPPED")

    def test_entry_help(self):
        import subprocess,sys
        from pathlib import Path
        result=subprocess.run([sys.executable,"-B","-X","utf8",str(Path(__file__).with_name("app.py")),"--help"], capture_output=True,timeout=6,check=True)
        self.assertIn(b"--port",result.stdout)
        self.assertIn(b"--open",result.stdout)
