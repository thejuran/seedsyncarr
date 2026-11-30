"""
Tests of the staging vocabulary of TransferOwnership.

Where a transfer's private staging folder is and how it is created and
trusted, whether a destination in the downloads folder collides, the record
transitions of a publication (begin, abort, complete, confirm, reopen), the
held and unverified states, the safe-publication status, the collision
markers and the strict save. Everything runs against a real temporary
downloads folder and a real ControllerPersist.
"""

import os
import shutil
import stat
import uuid
from unittest.mock import MagicMock, patch

from common import Constants, sanitize_log_value
from controller import staged_publish, transfer_ownership
from controller.controller_persist import ControllerPersist
from controller.transfer_ownership import REASON_NO_RECORD, TransferOwnership

from tests.unittests.test_controller.ownership_support import seed_owned
from tests.unittests.test_controller.staging_support import seed_staged, staged_path
from tests.unittests.test_controller.test_transfer_ownership import BaseTransferOwnershipTestCase


HELD_REASONS = ("collision", "source_gone", "publish_failed", "staged_invalid")
VERIFIED_LINE = "Transfer of '{}' verified complete; eligible for pruning after import"

_REAL_OPEN_RECORD_DIR = staged_publish.open_record_dir


def _identity(seed=1):
    """An identity as the publisher captures it (no run)."""
    return {"size": 10 * seed, "mtime_ns": 1_700_000_000_000_000_000 + seed, "ino": 1000 + seed, "dev": 7}


class BaseStagingTestCase(BaseTransferOwnershipTestCase):
    """Adds staging helpers to the ownership fixture."""

    def setUp(self):
        super().setUp()
        self.root = os.path.join(self.tmp, Constants.TRANSFER_STAGING_DIR_NAME)

    def _seed(self, name="Pack", is_dir=True, **kwargs):
        return seed_staged(self.persist, self.tmp, name, is_dir, **kwargs)

    def _seed_bare(self, name="Pack", is_dir=True):
        """A transferring record whose staging folder does not exist yet."""
        record_id = self._seed(name, is_dir)
        shutil.rmtree(self.root)
        return record_id

    def _decoy(self):
        decoy = os.path.join(self.parent, "decoy-" + uuid.uuid4().hex)
        os.mkdir(decoy)
        return decoy

    @staticmethod
    def _mode(path):
        return stat.S_IMODE(os.lstat(path).st_mode)

    def _assert_one_warning(self, name, code):
        warnings = [m for m in self._messages("warning") if sanitize_log_value(name) in m]
        self.assertEqual(1, len(warnings), warnings)
        self.assertIn(code, warnings[0])
        self.assertNotIn(self.tmp, warnings[0])
        self.assertNotIn(self.parent, warnings[0])

    def _begin(self, name="Pack", pending=None):
        if pending is None:
            pending = {"e1.mkv": _identity(1)}
        self.assertTrue(self.own.begin_publication(name, pending))
        return pending


class TestStagingPaths(BaseStagingTestCase):
    """Staging folder location and its creation through the trusted chain (D-31, D-32, D-53)."""

    def test_valid_record_id(self):
        self.assertTrue(TransferOwnership.valid_record_id(uuid.uuid4().hex))
        for value in ("a" * 31, "a" * 33, "A" * 32, "../" + "a" * 29, 5, None):
            with self.subTest(value=value):
                self.assertFalse(TransferOwnership.valid_record_id(value))

    def test_staging_root(self):
        self.assertEqual(self.root, self.own.staging_root())
        for value in (None, ""):
            with self.subTest(value=value):
                self.context.config.lftp.local_path = value
                self.assertIsNone(self.own.staging_root())

    def test_downloads_dir(self):
        self.assertEqual(self.tmp, self.own.downloads_dir())
        self.context.config.lftp.local_path = None
        self.assertIsNone(self.own.downloads_dir())

    def test_staging_dir(self):
        record_id = self._seed("Pack")
        self.assertEqual(os.path.join(self.root, record_id), self.own.staging_dir("Pack"))
        self.assertIsNone(self.own.staging_dir("Unknown"))
        self._seed("Bad", phase="published", record_id="x" * 32)
        self.assertIsNone(self.own.staging_dir("Bad"))
        self._seed("..", phase="published")
        self.assertIsNone(self.own.staging_dir(".."))

    def test_ensure_creates_private_folders(self):
        old = os.umask(0)
        self.addCleanup(os.umask, old)
        record_id = self._seed_bare("Pack")
        path = self.own.ensure_staging_dir("Pack")
        self.assertEqual(os.path.join(self.root, record_id), path)
        self.assertTrue(os.path.isdir(path))
        self.assertEqual(0o700, self._mode(self.root))
        self.assertEqual(0o700, self._mode(path))
        self.assertEqual(path, self.own.ensure_staging_dir("Pack"))

    def test_ensure_refuses_root_symlink(self):
        self._seed_bare("Pack")
        decoy = self._decoy()
        os.symlink(decoy, self.root)
        self.assertIsNone(self.own.ensure_staging_dir("Pack"))
        self.assertEqual([], os.listdir(decoy))
        self._assert_one_warning("Pack", "symlink")

    def test_ensure_refuses_record_symlink(self):
        record_id = self._seed_bare("Pack")
        os.mkdir(self.root, 0o700)
        os.chmod(self.root, 0o700)
        decoy = self._decoy()
        os.symlink(decoy, os.path.join(self.root, record_id))
        self.assertIsNone(self.own.ensure_staging_dir("Pack"))
        self.assertEqual([], os.listdir(decoy))
        self._assert_one_warning("Pack", "symlink")

    def test_ensure_refuses_record_regular_file(self):
        record_id = self._seed_bare("Pack")
        os.mkdir(self.root, 0o700)
        os.chmod(self.root, 0o700)
        path = os.path.join(self.root, record_id)
        with open(path, "wb"):
            pass
        self.assertIsNone(self.own.ensure_staging_dir("Pack"))
        self.assertTrue(stat.S_ISREG(os.lstat(path).st_mode))
        self._assert_one_warning("Pack", "wrong_type")

    def test_ensure_without_record_creates_nothing(self):
        self.assertIsNone(self.own.ensure_staging_dir("Pack"))
        self.assertFalse(os.path.lexists(self.root))

    def test_ensure_refuses_record_folder_with_other_bits(self):
        record_id = self._seed_bare("Pack")
        os.mkdir(self.root, 0o700)
        os.chmod(self.root, 0o700)
        path = os.path.join(self.root, record_id)
        os.mkdir(path)
        os.chmod(path, 0o755)
        self.assertIsNone(self.own.ensure_staging_dir("Pack"))
        self.assertEqual(0o755, self._mode(path))
        self._assert_one_warning("Pack", "wrong_mode")

    def test_ensure_tightens_app_owned_root(self):
        self._seed_bare("Pack")
        os.mkdir(self.root)
        os.chmod(self.root, 0o755)
        self.assertIsNotNone(self.own.ensure_staging_dir("Pack"))
        self.assertEqual(0o700, self._mode(self.root))

    def test_ensure_refuses_root_of_another_owner(self):
        self._seed_bare("Pack")
        os.mkdir(self.root, 0o700)
        os.chmod(self.root, 0o700)
        with patch("controller.staged_publish.os.geteuid", return_value=os.geteuid() + 1):
            self.assertIsNone(self.own.ensure_staging_dir("Pack"))
        self._assert_one_warning("Pack", "wrong_owner")

    def _swap_after(self, target_of):
        """Wrap open_record_dir; after the real call, swap target_of(record_id) for a link to a decoy."""
        decoy = self._decoy()

        def wrapper(root_fd, record_id, create=False):
            fd = _REAL_OPEN_RECORD_DIR(root_fd, record_id, create=create)
            victim = target_of(record_id)
            os.rename(victim, victim + ".aside")
            os.mkdir(os.path.join(decoy, record_id), 0o700)
            os.symlink(decoy, victim)
            return fd
        return decoy, wrapper

    def test_ensure_refuses_root_swapped_for_symlink_after_verification(self):
        record_id = self._seed_bare("Pack")
        decoy, wrapper = self._swap_after(lambda rid: self.root)
        with patch("controller.staged_publish.open_record_dir", side_effect=wrapper):
            self.assertIsNone(self.own.ensure_staging_dir("Pack"))
        self.assertEqual([], os.listdir(os.path.join(decoy, record_id)))
        self._assert_one_warning("Pack", "swapped")

    def test_ensure_refuses_record_dir_swapped_for_symlink_after_verification(self):
        record_id = self._seed_bare("Pack")
        decoy, wrapper = self._swap_after(lambda rid: os.path.join(self.root, rid))
        with patch("controller.staged_publish.open_record_dir", side_effect=wrapper):
            self.assertIsNone(self.own.ensure_staging_dir("Pack"))
        self.assertEqual([], os.listdir(os.path.join(decoy, record_id)))
        self._assert_one_warning("Pack", "swapped")

    def test_ensure_refusal_log_sanitizes_name(self):
        name = "Bad\nName"
        self._seed_bare(name)
        decoy = self._decoy()
        os.symlink(decoy, self.root)
        self.assertIsNone(self.own.ensure_staging_dir(name))
        self._assert_one_warning(name, "symlink")
        self.assertFalse(any("\n" in m for m in self._messages("warning")))

    def test_staging_is_vacant(self):
        record_id = self._seed_bare("Pack")
        self.assertTrue(self.own.staging_is_vacant("Pack"))
        path = self.own.ensure_staging_dir("Pack")
        self.assertTrue(self.own.staging_is_vacant("Pack"))
        os.mkdir(os.path.join(path, "sub"))
        self.assertFalse(self.own.staging_is_vacant("Pack"))
        os.rmdir(os.path.join(path, "sub"))
        with open(os.path.join(path, "empty"), "wb"):
            pass
        self.assertFalse(self.own.staging_is_vacant("Pack"))
        os.remove(os.path.join(path, "empty"))
        os.rmdir(path)
        os.symlink(self._decoy(), os.path.join(self.root, record_id))
        self.assertFalse(self.own.staging_is_vacant("Pack"))

    def test_staging_is_vacant_refuses_root_symlink(self):
        record_id = self._seed_bare("Pack")
        decoy = self._decoy()
        os.mkdir(os.path.join(decoy, record_id), 0o700)
        os.symlink(decoy, self.root)
        self.assertFalse(self.own.staging_is_vacant("Pack"))

    def test_remove_vacant_staging_dir(self):
        self._seed_bare("Pack")
        path = self.own.ensure_staging_dir("Pack")
        self.assertTrue(self.own.remove_vacant_staging_dir("Pack"))
        self.assertFalse(os.path.lexists(path))
        self.assertTrue(os.path.isdir(self.root))

    def test_remove_keeps_non_empty_folder(self):
        self._seed("Pack")
        path = self.own.staging_dir("Pack")
        self.assertFalse(self.own.remove_vacant_staging_dir("Pack"))
        self.assertTrue(os.path.isdir(path))
        self.assertTrue(os.path.isdir(self.root))

    def test_remove_refuses_root_symlink(self):
        record_id = self._seed_bare("Pack")
        decoy = self._decoy()
        os.mkdir(os.path.join(decoy, record_id), 0o700)
        os.symlink(decoy, self.root)
        self.assertFalse(self.own.remove_vacant_staging_dir("Pack"))
        self.assertTrue(os.path.isdir(os.path.join(decoy, record_id)))


class TestDestinationCollision(BaseStagingTestCase):
    """Anything at the destination name, or an lftp leftover beside it, is a collision (D-41)."""

    def test_nothing_there(self):
        for name in ("Movie.mkv", "Pack"):
            with self.subTest(name=name):
                self.assertFalse(self.own.destination_collision(name))

    def test_entries_collide(self):
        cases = {
            "file": lambda p: open(p, "wb").write(b"x"),
            "empty_file": lambda p: open(p, "wb").close(),
            "folder": lambda p: (os.mkdir(p), open(os.path.join(p, "a"), "wb").close()),
            "empty_folder": os.mkdir,
            "link_to_file": lambda p: os.symlink(self._write("target.bin"), p),
            "dangling_link": lambda p: os.symlink(os.path.join(self.parent, "missing"), p),
        }
        for kind, make in cases.items():
            for name in ("Movie.mkv", "Pack"):
                with self.subTest(kind=kind, name=name):
                    path = os.path.join(self.tmp, name)
                    make(path)
                    try:
                        self.assertTrue(self.own.destination_collision(name))
                    finally:
                        if os.path.isdir(path) and not os.path.islink(path):
                            shutil.rmtree(path)
                        else:
                            os.remove(path)

    def test_leftovers_collide(self):
        for suffix in (".lftp", ".lftp.lftp-pget-status", ".lftp-pget-status"):
            with self.subTest(suffix=suffix):
                path = self._write("Movie.mkv" + suffix, b"")
                try:
                    self.assertTrue(self.own.destination_collision("Movie.mkv"))
                finally:
                    os.remove(path)

    def test_probe_error_collides(self):
        with patch("controller.transfer_ownership.os.lstat", side_effect=PermissionError(13, "denied")):
            self.assertTrue(self.own.destination_collision("Movie.mkv"))

    def test_unsafe_name_collides(self):
        for name in ("..", "a/b", "", None):
            with self.subTest(name=name):
                self.assertTrue(self.own.destination_collision(name))

    def test_no_downloads_folder_collides(self):
        self.context.config.lftp.local_path = None
        self.assertTrue(self.own.destination_collision("Movie.mkv"))

    def test_staged_copy_is_not_a_collision(self):
        self._seed("Movie.mkv", is_dir=False)
        self._seed("Pack", is_dir=True)
        self.assertFalse(self.own.destination_collision("Movie.mkv"))
        self.assertFalse(self.own.destination_collision("Pack"))


class TestPublicationTransitions(BaseStagingTestCase):
    """begin, abort, complete, confirm and reopen of a publication (STAGE-03, D-39)."""

    def test_begin(self):
        record_id = self._seed("Pack")
        pending = self._begin("Pack")
        record = self.persist.ownership_get("Pack")
        self.assertEqual("publishing", record["phase"])
        self.assertEqual(record_id, record["id"])
        self.assertFalse(record["complete"])
        self.assertEqual({}, record["files"])
        self.assertEqual(set(pending), set(record["pending_files"]))
        for rel, identity in record["pending_files"].items():
            self.assertEqual(self.own._run_id, identity["run"])
            self.assertEqual(dict(pending[rel], run=self.own._run_id), identity)

    def test_begin_refusals(self):
        self._seed("Published", phase="published")
        self._seed("Publishing", phase="publishing", pending_files={"e1.mkv": dict(_identity(), run="r")})
        self._seed("Unverified", phase="unverified")
        self.persist.ownership_put("Legacy", self._record())
        self._seed("Pack")
        missing_field = {"e1.mkv": {k: v for k, v in _identity().items() if k != "ino"}}
        cases = [
            ("Unknown", {"e1.mkv": _identity()}),
            ("Published", {"e1.mkv": _identity()}),
            ("Publishing", {"e1.mkv": _identity()}),
            ("Unverified", {"e1.mkv": _identity()}),
            ("Legacy", {"e1.mkv": _identity()}),
            ("Pack", missing_field),
        ]
        for name, pending in cases:
            with self.subTest(name=name):
                before = self.persist.ownership_get(name)
                self.assertFalse(self.own.begin_publication(name, pending))
                self.assertEqual(before, self.persist.ownership_get(name))

    def test_begin_refuses_too_many_identities(self):
        self._seed("Pack")
        before = self.persist.ownership_get("Pack")
        pending = {"f{}.mkv".format(i): _identity(i + 1) for i in range(3)}
        with patch.object(ControllerPersist, "OWNERSHIP_MAX_FILES_PER_ROOT", 2):
            self.assertFalse(self.own.begin_publication("Pack", pending))
        self.assertEqual(before, self.persist.ownership_get("Pack"))

    def test_begin_clears_held_reason(self):
        self._seed("Pack", held_reason="collision")
        self._begin("Pack")
        self.assertIsNone(self.persist.ownership_get("Pack")["held_reason"])

    def test_abort(self):
        self._seed("Pack")
        self._begin("Pack")
        self.assertTrue(self.own.abort_publication("Pack", "collision"))
        record = self.persist.ownership_get("Pack")
        self.assertEqual("transferring", record["phase"])
        self.assertEqual("collision", record["held_reason"])
        self.assertEqual({}, record["pending_files"])
        self._begin("Pack")
        self.assertTrue(self.own.abort_publication("Pack", None))
        self.assertIsNone(self.persist.ownership_get("Pack")["held_reason"])
        self.assertFalse(self.own.abort_publication("Pack", None))

    def test_complete(self):
        record_id = self._seed("Pack")
        self._begin("Pack")
        stored_pending = self.persist.ownership_get("Pack")["pending_files"]
        self.assertTrue(self.own.complete_publication("Pack"))
        record = self.persist.ownership_get("Pack")
        self.assertTrue(record["complete"])
        self.assertEqual("published", record["phase"])
        self.assertEqual(stored_pending, record["files"])
        self.assertEqual({}, record["pending_files"])
        self.assertEqual(record_id, record["id"])
        self.assertIn(VERIFIED_LINE.format("Pack"), self._messages("info"))

    def test_complete_refusals(self):
        self._seed("Pack")
        self.assertFalse(self.own.complete_publication("Pack"))
        self._seed("Empty", phase="publishing")
        self.assertFalse(self.own.complete_publication("Empty"))
        self.assertFalse(self.own.complete_publication("Unknown"))
        self.assertEqual("transferring", self.persist.ownership_phase("Pack"))
        self.assertEqual("publishing", self.persist.ownership_phase("Empty"))

    def test_transitions_never_save(self):
        self._seed("Pack")
        self._begin("Pack")
        self.own.abort_publication("Pack", "collision")
        self._begin("Pack")
        self.own.complete_publication("Pack")
        self.own.reopen_publication("Pack")
        self.own.complete_publication("Pack")
        self.own.confirm_completion("Pack")
        self.persist_callback.assert_not_called()

    def test_reopen_after_complete(self):
        record_id = self._seed("Pack")
        self._begin("Pack")
        stored_pending = self.persist.ownership_get("Pack")["pending_files"]
        self.assertTrue(self.own.complete_publication("Pack"))
        self.assertTrue(self.own.reopen_publication("Pack"))
        record = self.persist.ownership_get("Pack")
        self.assertEqual("publishing", record["phase"])
        self.assertFalse(record["complete"])
        self.assertEqual({}, record["files"])
        self.assertEqual(record_id, record["id"])
        self.assertEqual(stored_pending, record["pending_files"])
        self.assertIsNotNone(self.own.content_reason("Pack"))
        self.assertFalse(self.own.is_complete("Pack"))

    def test_reopen_refusals(self):
        self._seed("Pack")
        self._begin("Pack")
        self.assertFalse(self.own.reopen_publication("Pack"))
        self.assertTrue(self.own.complete_publication("Pack"))
        self.own.confirm_completion("Pack")
        before = self.persist.ownership_get("Pack")
        self.assertFalse(self.own.reopen_publication("Pack"))
        self.assertEqual(before, self.persist.ownership_get("Pack"))
        self.assertFalse(self.own.reopen_publication("Unknown"))

    def test_reopen_refuses_replaced_record(self):
        self._seed("Pack")
        self._begin("Pack")
        self.assertTrue(self.own.complete_publication("Pack"))
        self._seed("Pack")
        before = self.persist.ownership_get("Pack")
        self.assertFalse(self.own.reopen_publication("Pack"))
        self.assertEqual(before, self.persist.ownership_get("Pack"))

    def test_confirm_keeps_completion(self):
        self._seed("Pack")
        self._begin("Pack")
        self.assertTrue(self.own.complete_publication("Pack"))
        self.assertFalse(self.own.confirm_completion("Pack"))
        self.assertTrue(self.own.is_complete("Pack"))
        self.assertFalse(self.own.reopen_publication("Pack"))
        self.assertTrue(self.own.is_complete("Pack"))
        self.assertFalse(self.own.confirm_completion("Pack"))

    def _extraction_setup(self):
        """
        A transferring record whose release (already in the downloads folder,
        as after the publish move) holds an archive and its extracted output,
        with the extraction result kept for the record.
        """
        record_id = self._seed("Pack")
        archive = self._write("Pack/e1.rar")
        output = self._write("Pack/e1.mkv", b"y" * 20)
        kept = self.own.add_extracted("Pack", [self._ident(output)], sources=[self._ident(archive)],
                                      record_id=record_id, sources_complete=True)
        self.assertEqual(0, kept)
        ident = self._ident(archive)
        pending = {"e1.rar": {f: ident[f] for f in ("size", "mtime_ns", "ino", "dev")}}
        return pending

    def test_extraction_applied_on_confirm(self):
        pending = self._extraction_setup()
        self._begin("Pack", pending)
        self.assertTrue(self.own.complete_publication("Pack"))
        self.assertEqual({}, self.persist.ownership_get("Pack")["extracted"])
        self.assertTrue(self.own.confirm_completion("Pack"))
        self.assertIn("e1.mkv", self.persist.ownership_get("Pack")["extracted"])

    def test_extraction_waits_across_reopen(self):
        pending = self._extraction_setup()
        record_id = self.own.record_id("Pack")
        self._begin("Pack", pending)
        self.assertTrue(self.own.complete_publication("Pack"))
        self.assertTrue(self.own.reopen_publication("Pack"))
        self.assertEqual(record_id, self.own._pending_extraction_id("Pack"))
        self.assertEqual({}, self.persist.ownership_get("Pack")["extracted"])
        self.assertTrue(self.own.complete_publication("Pack"))
        self.assertEqual({}, self.persist.ownership_get("Pack")["extracted"])
        self.assertTrue(self.own.confirm_completion("Pack"))
        self.assertIn("e1.mkv", self.persist.ownership_get("Pack")["extracted"])
        self.assertIsNone(self.own._pending_extraction_id("Pack"))


class TestHeldAndUnverified(BaseStagingTestCase):
    """Held reasons, unverified notices, the staged view and the safe-publication status (D-50, D-51)."""

    def test_set_held_accepts_four_reasons(self):
        self._seed("Pack")
        for reason in HELD_REASONS:
            with self.subTest(reason=reason):
                self.assertTrue(self.own.set_held("Pack", reason))
                self.assertEqual(reason, self.own.held_reason("Pack"))

    def test_set_held_refusals(self):
        self._seed("Pack")
        for reason in ("unverified", "safe_publish_unavailable", "bogus", None):
            with self.subTest(reason=reason):
                self.assertFalse(self.own.set_held("Pack", reason))
                self.assertIsNone(self.own.held_reason("Pack"))
        self._seed("Publishing", phase="publishing")
        self._seed("Published", phase="published")
        for name in ("Publishing", "Published", "Unknown"):
            with self.subTest(name=name):
                self.assertFalse(self.own.set_held(name, "collision"))

    def test_set_held_logs_once(self):
        name = "Bad\nName"
        self._seed(name)
        self.assertTrue(self.own.set_held(name, "collision"))
        self.assertTrue(self.own.set_held(name, "collision"))
        infos = [m for m in self._messages("info") if sanitize_log_value(name) in m]
        debugs = [m for m in self._messages("debug") if sanitize_log_value(name) in m]
        self.assertEqual(1, len(infos), infos)
        self.assertEqual(infos, debugs)
        self.assertNotIn(self.tmp, infos[0])
        self.assertNotIn("\n", infos[0])

    def test_clear_held(self):
        self._seed("Pack", held_reason="collision")
        self.assertTrue(self.own.clear_held("Pack"))
        self.assertIsNone(self.own.held_reason("Pack"))
        self.assertFalse(self.own.clear_held("Pack"))
        self.assertFalse(self.own.clear_held("Unknown"))

    def test_phase_and_held_reason_queries(self):
        self._seed("Pack", held_reason="source_gone")
        self.assertEqual("transferring", self.own.phase("Pack"))
        self.assertEqual("source_gone", self.own.held_reason("Pack"))
        self.assertIsNone(self.own.phase("Unknown"))
        self.assertIsNone(self.own.held_reason("Unknown"))

    def test_mark_unverified_publishing(self):
        self._seed("Pack")
        self._begin("Pack")
        self.assertTrue(self.own.mark_unverified("Pack"))
        record = self.persist.ownership_get("Pack")
        self.assertEqual("unverified", record["phase"])
        self.assertEqual("unverified", record["held_reason"])
        self.assertEqual({}, record["files"])
        self.assertEqual({}, record["pending_files"])
        self.assertFalse(self.own.is_complete("Pack"))
        self.assertEqual(REASON_NO_RECORD, self.own.record_reason("Pack"))
        warnings = [m for m in self._messages("warning") if "'Pack'" in m]
        self.assertEqual(1, len(warnings), warnings)
        self.assertNotIn(self.tmp, warnings[0])

    def test_record_reason_other_phases(self):
        self._seed("Transferring")
        self._seed("Publishing", phase="publishing")
        self._seed("Published", phase="published")
        for name in ("Transferring", "Publishing", "Published"):
            with self.subTest(name=name):
                self.assertIsNone(self.own.record_reason(name))
        self.assertEqual(REASON_NO_RECORD, self.own.record_reason("Unknown"))

    def test_mark_unverified_transferring_and_published(self):
        self._seed("Pack")
        self.assertTrue(self.own.mark_unverified("Pack"))
        self.assertEqual("unverified", self.own.phase("Pack"))
        self._seed("Done", phase="published")
        self.assertFalse(self.own.mark_unverified("Done"))
        self.assertEqual("published", self.own.phase("Done"))
        self.assertFalse(self.own.mark_unverified("Unknown"))

    def test_dismiss_notice(self):
        path = self._write("Pack/e1.mkv")
        self._seed("Pack")
        self.assertTrue(self.own.mark_unverified("Pack"))
        self.assertTrue(self.own.dismiss_notice("Pack"))
        self.assertFalse(self.own.has_record("Pack"))
        self.assertTrue(os.path.isfile(path))

    def test_dismiss_notice_refusals(self):
        self._seed("Transferring")
        self._seed("Publishing", phase="publishing")
        self._seed("Published", phase="published")
        for name in ("Transferring", "Publishing", "Published", "Unknown"):
            with self.subTest(name=name):
                self.assertFalse(self.own.dismiss_notice(name))
        for name in ("Transferring", "Publishing", "Published"):
            self.assertTrue(self.own.has_record(name))

    def test_staged_view(self):
        transferring = self._seed("Transferring", is_dir=False, held_reason="collision")
        publishing = self._seed("Publishing", phase="publishing")
        unverified = self._seed("Unverified", phase="unverified")
        self._seed("Published", phase="published")
        seed_owned(self.persist, "Legacy")
        view = self.own.staged_view()
        self.assertEqual({"Transferring", "Publishing", "Unverified"}, set(view))
        self.assertEqual(transfer_ownership.StagedRecord(transferring, False, "transferring", "collision"),
                         view["Transferring"])
        self.assertEqual(transfer_ownership.StagedRecord(publishing, True, "publishing", None),
                         view["Publishing"])
        self.assertEqual(transfer_ownership.StagedRecord(unverified, True, "unverified", "unverified"),
                         view["Unverified"])

    def test_finish_staged_delete(self):
        record_id = self._seed("Pack")
        shutil.rmtree(staged_path(self.tmp, record_id))
        self.assertTrue(self.own.finish_staged_delete("Pack", record_id))
        self.assertFalse(self.own.has_record("Pack"))

    def test_finish_staged_delete_folder_still_there(self):
        record_id = self._seed("Pack")
        self.assertFalse(self.own.finish_staged_delete("Pack", record_id))
        self.assertTrue(self.own.has_record("Pack"))
        warnings = [m for m in self._messages("warning") if "'Pack'" in m]
        self.assertEqual(1, len(warnings), warnings)
        self.assertNotIn(self.tmp, warnings[0])

    def test_finish_staged_delete_other_id_or_phase(self):
        record_id = self._seed("Pack")
        shutil.rmtree(staged_path(self.tmp, record_id))
        self.assertFalse(self.own.finish_staged_delete("Pack", uuid.uuid4().hex))
        self.assertTrue(self.own.has_record("Pack"))
        publishing = self._seed("Publishing", phase="publishing")
        shutil.rmtree(staged_path(self.tmp, publishing))
        self.assertFalse(self.own.finish_staged_delete("Publishing", publishing))
        self.assertTrue(self.own.has_record("Publishing"))

    def test_safe_publish_status(self):
        self.assertEqual("unknown", self.own.safe_publish_status)
        self.assertFalse(self.own.safe_publish_available)
        self.own.set_safe_publish_available(True)
        self.assertEqual("available", self.own.safe_publish_status)
        self.assertTrue(self.own.safe_publish_available)
        self.assertEqual([], self._messages("error"))
        self.own.set_safe_publish_available(False)
        self.assertEqual("unavailable", self.own.safe_publish_status)
        self.assertFalse(self.own.safe_publish_available)
        self.assertEqual(1, len(self._messages("error")))
        self.own.set_safe_publish_available(False)
        self.assertEqual(1, len(self._messages("error")))
        infos_before = len(self._messages("info"))
        self.own.set_safe_publish_available(True)
        self.assertEqual(infos_before + 1, len(self._messages("info")))
        self.own.set_safe_publish_available(True)
        self.assertEqual(infos_before + 1, len(self._messages("info")))

    def test_safe_publish_unknown_to_unavailable_logs_error(self):
        self.own.set_safe_publish_available(False)
        self.assertEqual(1, len(self._messages("error")))


class TestCollisionMarkers(BaseStagingTestCase):
    """Pre-start collision markers: in memory, refreshed from disk, capped (D-41)."""

    def test_note_and_list(self):
        self.own.note_collision("Movie.mkv", False)
        self.own.note_collision("Pack", True)
        self.assertEqual({"Movie.mkv": False, "Pack": True}, self.own.collision_markers())

    def test_refresh_drops_cleared_destination(self):
        self._write("Movie.mkv")
        self.own.note_collision("Movie.mkv", False)
        self.own.note_collision("Gone.mkv", False)
        self.own.refresh_collision_markers()
        self.assertEqual({"Movie.mkv": False}, self.own.collision_markers())

    def test_refresh_drops_name_with_record(self):
        self._write("Movie.mkv")
        self.own.note_collision("Movie.mkv", False)
        self._seed("Movie.mkv", is_dir=False, phase="published")
        self.own.refresh_collision_markers()
        self.assertEqual({}, self.own.collision_markers())

    def test_markers_not_persisted(self):
        self.own.note_collision("MarkerName.mkv", False)
        self.assertNotIn("MarkerName", self.persist.to_str())

    def test_markers_capped(self):
        with patch.object(transfer_ownership, "_COLLISION_MARKER_MAX", 2, create=True):
            self.own.note_collision("A", False)
            self.own.note_collision("B", False)
            self.own.note_collision("C", True)
        self.assertEqual({"B": False, "C": True}, self.own.collision_markers())

    def test_log_once(self):
        self.own.log_once("Pack", "skip", "line one")
        self.own.log_once("Pack", "skip", "line one")
        self.own.log_once("Pack", "skip", "line two")
        self.assertEqual(["line one", "line two"], self._messages("info"))
        self.assertEqual(["line one"], self._messages("debug"))

    def test_log_once_level(self):
        self.own.log_once("Pack", "skip", "warned", level="warning")
        self.assertEqual(["warned"], self._messages("warning"))


class TestStrictSave(BaseStagingTestCase):
    """persist_now(strict=True) uses only the strict callback and fails closed without one (D-39)."""

    def _build(self, ordinary=True, strict=True):
        self.ordinary = MagicMock() if ordinary else None
        self.strict = MagicMock() if strict else None
        kwargs = {}
        if ordinary:
            kwargs["persist_callback"] = self.ordinary
        if strict:
            kwargs["strict_persist_callback"] = self.strict
        return TransferOwnership(self.context, self.persist, self.logger, **kwargs)

    def test_each_form_uses_its_callback(self):
        own = self._build()
        self.assertTrue(own.persist_now())
        self.ordinary.assert_called_once_with()
        self.strict.assert_not_called()
        self.assertTrue(own.persist_now(strict=True))
        self.strict.assert_called_once_with()
        self.ordinary.assert_called_once_with()

    def test_strict_failure_has_no_fallback(self):
        own = self._build()
        self.strict.side_effect = OSError("disk full")
        self.assertFalse(own.persist_now(strict=True))
        self.ordinary.assert_not_called()
        warnings = self._messages("warning")
        self.assertEqual(1, len(warnings), warnings)
        self.assertIn("OSError", warnings[0])

    def test_without_strict_callback(self):
        own = self._build(strict=False)
        self.assertFalse(own.persist_now(strict=True))
        self.ordinary.assert_not_called()
        self.assertEqual(1, len(self._messages("warning")))
        self.assertFalse(own.persist_now(strict=True))
        self.ordinary.assert_not_called()
        self.assertEqual(1, len(self._messages("warning")))
        self.assertEqual(1, len(self._messages("debug")))
        self.assertTrue(own.persist_now())
        self.ordinary.assert_called_once_with()

    def test_without_any_callback(self):
        own = self._build(ordinary=False, strict=False)
        self.assertFalse(own.persist_now())
        self.assertFalse(own.persist_now(strict=True))
