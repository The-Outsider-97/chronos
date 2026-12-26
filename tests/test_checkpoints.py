"""Where checkpoints go when Windows could not open the paths: judged beforehand, saved in the short folder, restored from it, and said aloud when it cannot be done.

Windows itself is not needed: the limit is a parameter, and one test makes the file system refuse long names the way Windows does."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from applications.chronos import checkpoints as K
from applications.chronos import startup
from applications.chronos.app import SLUG, TITLE, load_settings
from applications.chronos.learner import ChronosLearner, policy_folder
from applications.chronos.tests.support import ROOT
from applications.tools.storage import default_data_dir

REAL = len(r"G:\WpSystem\S-1-5-21-1374911917-1482964867-3051221483-1001\AppData\Local\Packages\PythonSoftwareFoundation.Python.3.13_qbz5n2kfra8p0\LocalCache\Local\SLAI\Chronos")


class Folders(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="chr-", ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.dir = Path(os.path.realpath(tmp.name))
        self.short = self.dir / "s"
        pad = REAL - len(str(self.dir)) - 1
        self.long = self.dir / ("p" * (pad - 1)) if pad > 1 else self.dir
        self.long.mkdir(exist_ok=True)

    def test_the_usual_folder_is_kept_whenever_it_fits(self) -> None:
        self.assertEqual(K.checkpoint_folder(self.long / "learning", "style-x", self.short), (self.long / "learning" / "style-x", None) if os.name != "nt" else
                         K.checkpoint_folder(self.long / "learning", "style-x", self.short))
        self.assertEqual(K.checkpoint_folder(self.dir / "l", "style-x", self.short, limit=len(str(self.dir)) + 200), (self.dir / "l" / "style-x", None))

    def test_a_long_path_moves_only_the_checkpoints_and_always_to_the_same_place(self) -> None:
        a = K.checkpoint_folder(self.long / "learning", "style-x", self.short, limit=259)
        self.assertIsNone(a[1])
        self.assertTrue(a[0].is_relative_to(self.short))
        self.assertEqual(a, K.checkpoint_folder(self.long / "learning", "style-x", self.short, limit=259))
        self.assertNotEqual(a[0], K.checkpoint_folder(self.long / "other", "style-x", self.short, limit=259)[0])       # another installation, another policy

    def test_checkpoints_that_are_already_there_stay_in_use(self) -> None:
        there = self.long / "learning" / "style-x" / "s00000001-abc"
        there.mkdir(parents=True)
        (there / "manifest.json").write_text("{}")
        self.assertEqual(K.checkpoint_folder(self.long / "learning", "style-x", self.short, limit=259), (there.parent, None))

    def test_a_folder_chosen_by_hand_is_never_left(self) -> None:
        self.assertIsNone(load_settings(data_dir=str(self.dir)).checkpoint_home())
        self.assertEqual(K.short_home(default_data_dir(SLUG, TITLE), default_data_dir(SLUG, TITLE)), Path.home() / ".slai" / "chronos")
        folder, problem = K.checkpoint_folder(self.long / "learning", "style-x", None, limit=259)
        self.assertEqual(folder, self.long / "learning" / "style-x")
        self.assertIn("--data-dir", problem or "")


@unittest.skipIf(ROOT is None, "needs the SLAI checkout")
class RealLearner(Folders):
    def windows(self):
        """A file system that refuses a path of 260 characters, as Windows does, and Chronos knowing it."""
        real_mkdir, real_open = os.mkdir, os.open

        def mkdir(path, *a, **k):
            if len(os.fspath(path)) > 247:
                raise FileNotFoundError(206, "The filename or extension is too long", os.fspath(path))
            return real_mkdir(path, *a, **k)

        def opener(path, *a, **k):
            if len(os.fspath(path)) > 259:
                raise FileNotFoundError(206, "The filename or extension is too long", os.fspath(path))
            return real_open(path, *a, **k)

        fits = K.fits
        return patch.multiple(os, mkdir=mkdir, open=opener), patch.object(K, "fits", lambda folder, limit=None: fits(folder, 259))

    def save(self, learner: ChronosLearner) -> dict:
        return learner._call({"op": "checkpoint", "name": "chronos.style", "reason": "test", "force": True})           # noqa: SLF001

    def test_the_margin_covers_everything_slai_writes(self) -> None:
        longest = [0]
        root = str(self.dir / "learning" / policy_folder())

        def watch(event, args):
            if watching[0] and event in ("open", "os.mkdir", "os.rename"):
                for a in args[:2]:
                    if isinstance(a, (str, os.PathLike)) and os.fspath(a).startswith(root):
                        longest[0] = max(longest[0], len(os.fspath(a)) - len(root))

        watching = [True]
        sys.addaudithook(watch)
        learner = ChronosLearner("train", self.dir / "learning")
        self.addCleanup(learner.close)
        self.assertEqual(self.save(learner)["status"], "ok")
        watching[0] = False
        self.assertGreater(longest[0], 100)
        self.assertLessEqual(longest[0], K.LONGEST)

    def test_it_failed_before_and_is_saved_and_restored_now(self) -> None:
        limits, knows = self.windows()
        with limits:
            before = ChronosLearner("train", self.long / "learning")                                   # as in 3.7.0: nobody measures
            self.assertNotEqual(self.save(before)["status"], "ok")
            before.close()
            with knows:
                learner = ChronosLearner("train", self.long / "learning", short_dir=self.short)
                self.assertTrue(Path(learner.checkpoint_dir).is_relative_to(self.short))
                self.assertEqual(self.save(learner)["status"], "ok")
                want = learner.parameter_hash()
                self.assertIsNone(learner.status()["saveProblem"])
                learner.close()
                again = ChronosLearner("evaluate", self.long / "learning", short_dir=self.short)
                self.assertEqual((again.status()["head"]["restore"], again.parameter_hash()), ("restored", want))
                again.close()

    def test_when_it_cannot_be_done_it_is_said_and_play_goes_on(self) -> None:
        limits, knows = self.windows()
        with limits, knows:
            learner = ChronosLearner("train", self.long / "learning")
            self.assertTrue(learner.active())
            self.assertIn("too long", learner.status()["saveProblem"])
            self.assertEqual(learner.flush()["checkpoint"], "disabled")
            learner.close()
            self.assertEqual([f.status for f in startup.check_learner_persistence(self.long)], ["warn", "warn"])
            good = startup.check_learner_persistence(self.long, self.short)
            self.assertEqual([f.status for f in good], ["ok", "ok"], good)
        self.assertEqual(list(self.long.iterdir()), [self.long / "learning"])
        self.assertEqual(list(self.short.rglob("readiness-*")), [])

    def test_a_failed_save_stands_until_one_succeeds(self) -> None:
        learner = ChronosLearner("train", self.dir / "learning")
        self.addCleanup(learner.close)
        look = learner._look_at_saves                                                                 # noqa: SLF001
        look({"counters": {"checkpoint_failures": 1}, "last_error": {"message": "disk full"}})
        self.assertIn("disk full", learner.save_problem)
        look({"counters": {"checkpoint_failures": 1}, "last_error": {"message": "disk full"}})
        self.assertIn("disk full", learner.save_problem)
        look({"counters": {"checkpoint_failures": 1, "checkpoints_saved": 1}, "last_error": {"message": "disk full"}})
        self.assertIsNone(learner.save_problem)


if __name__ == "__main__":
    unittest.main()
