import shutil
import tempfile
import unittest
from pathlib import Path

from oacc.config import Workspace
from oacc.runtime import Runtime


class RuntimeCase(unittest.TestCase):
    """Fresh, pinned workspace with the default example organization for every test."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="oacc-test-"))
        self.ws = Workspace(self.tmp)
        self.ws.create()
        self.rt = Runtime.open(self.ws)
        self.rt.pin()
        self.owner = self.rt.owner
        self.coord = self.rt.registry.coordinator

    def tearDown(self):
        self.rt.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def edit(self, rel: str, old: str, new: str) -> None:
        path = self.ws.home / rel
        text = path.read_text()
        self.assertIn(old, text)
        path.write_text(text.replace(old, new))

    def reopen(self) -> Runtime:
        self.rt.close()
        self.rt = Runtime.open(self.ws)
        return self.rt


def noop(ctx):
    return "ok"
