"""Offline regression suite for the unified panel. Use -I -B and pass the AstrBot source root."""
import contextlib
import io
import logging
import os
from pathlib import Path
import sys
import tempfile
import unittest

def guard(event,args):
    if event in ("subprocess.Popen","os.startfile","os.system","os.kill"):
        raise PermissionError("No external processes allowed")
    if event=="socket.connect" and (args[1][0] not in ("127.0.0.1","::1") or
                                    args[1][1] in (6099,6185,6199,8131)):
        raise PermissionError("No external or production connections")

if __name__=="__main__":
    here=Path(__file__).resolve().parent
    host=Path(sys.argv[1]).resolve()
    assert sys.flags.isolated and sys.flags.dont_write_bytecode and __debug__
    sys.addaudithook(guard)
    logging.disable(logging.CRITICAL)
    with tempfile.TemporaryDirectory(dir=here,prefix="panel-test-") as tmp:
        folder=Path(tmp)
        assert folder.resolve()==folder and folder.parent==here
        os.environ.update(ASTRBOT_ROOT=tmp,ASTRBOT_RELOAD="0",TEMP=tmp,TMP=tmp,TMPDIR=tmp)
        tempfile.tempdir=tmp
        os.chdir(tmp)
        sys.path[:0]=[str(here.parents[1]),str(host)]
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                from astrbot.core import db_helper
                assert Path(db_helper.db_path).resolve().is_relative_to(folder)
                suite=unittest.defaultTestLoader.discover(str(here.parent),pattern="test_*.py")
                result=unittest.TextTestRunner(verbosity=1).run(suite)
        finally:
            os.chdir(here)
    assert not folder.exists()
    sys.exit(0 if result.wasSuccessful() else 1)
