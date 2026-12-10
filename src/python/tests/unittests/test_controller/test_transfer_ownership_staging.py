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
from controller.transfer_ownership import ClaimResult, REASON_INCOMPLETE, REASON_NO_RECORD, TransferOwnership

from tests.unittests.test_controller.ownership_support import seed_legacy_owned
from tests.unittests.test_controller.staging_support import seed_staged, staged_path
from tests.unittests.test_controller.test_transfer_ownership import (
    _DescriptorLog, BaseTransferOwnershipTestCase, CAUSE_ABANDONED, CAUSE_LOCAL_GONE, IDENT_FIELDS, THRESHOLD,
)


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

    def _make_staging_root(self):
        """The staging root as SeedSyncarr makes it before a claim: a directory with mode 0700."""
        os.mkdir(self.root, 0o700)
        os.chmod(self.root, 0o700)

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

    def _unmount(self):
        """The downloads folder set aside and an empty folder in its place (a locked or unmounted share)."""
        self.away = self.tmp + "-away"
        os.rename(self.tmp, self.away)
        os.mkdir(self.tmp)
        return self.away

    def _remount(self):
        """The real downloads folder back; fails when anything was created in the stand-in."""
        os.rmdir(self.tmp)
        os.rename(self.away, self.tmp)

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
        self._make_staging_root()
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
        self._make_staging_root()
        decoy, wrapper = self._swap_after(lambda rid: self.root)
        with patch("controller.staged_publish.open_record_dir", side_effect=wrapper):
            self.assertIsNone(self.own.ensure_staging_dir("Pack"))
        self.assertEqual([], os.listdir(os.path.join(decoy, record_id)))
        self._assert_one_warning("Pack", "swapped")

    def test_ensure_refuses_record_dir_swapped_for_symlink_after_verification(self):
        record_id = self._seed_bare("Pack")
        self._make_staging_root()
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
        self.assertFalse(self.own.staging_is_vacant("Pack"))
        self._make_staging_root()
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

    def _assert_vacancy(self, expected, name="Pack"):
        self.assertEqual(expected, self.own.staging_vacancy(name))
        self.assertEqual(expected in ("absent", "empty"), self.own.staging_is_vacant(name))

    def test_staging_vacancy_states(self):
        record_id = self._seed("Pack")
        record_dir = staged_path(self.tmp, record_id)
        self._assert_vacancy("occupied")
        shutil.rmtree(staged_path(self.tmp, record_id, "Pack"))
        self._assert_vacancy("empty")
        os.mkdir(os.path.join(record_dir, "sub"))
        self._assert_vacancy("occupied")
        os.rmdir(os.path.join(record_dir, "sub"))
        with open(os.path.join(record_dir, "file"), "wb"):
            pass
        self._assert_vacancy("occupied")
        os.remove(os.path.join(record_dir, "file"))
        os.rmdir(record_dir)
        self._assert_vacancy("absent")
        self._assert_vacancy("unknown", name="Unknown")
        os.rmdir(self.root)
        self._assert_vacancy("unknown")
        decoy = self._decoy()
        os.mkdir(os.path.join(decoy, record_id), 0o700)
        os.symlink(decoy, self.root)
        self._assert_vacancy("unknown")

    def _root_missing_checked(self):
        """staging_root_missing(), with the descriptors it opened and closed and the downloads listing."""
        listing = sorted(os.listdir(self.tmp)) if os.path.isdir(self.tmp) else None
        log = _DescriptorLog()
        with patch("controller.transfer_ownership.os.open", side_effect=log.open), \
                patch("controller.transfer_ownership.os.close", side_effect=log.close):
            result = self.own.staging_root_missing()
        self.assertEqual(sorted(log.opened), sorted(log.closed))
        if listing is not None:
            self.assertEqual(listing, sorted(os.listdir(self.tmp)))
        return result

    def test_staging_root_missing_states(self):
        self._seed_bare("Pack")
        self.assertTrue(self._root_missing_checked())
        os.mkdir(self.root, 0o700)
        os.chmod(self.root, 0o700)
        self.assertFalse(self._root_missing_checked())
        os.rmdir(self.root)
        os.symlink(self._decoy(), self.root)
        self.assertFalse(self._root_missing_checked())
        os.remove(self.root)
        with open(self.root, "wb"):
            pass
        self.assertFalse(self._root_missing_checked())
        os.remove(self.root)
        self.assertTrue(self._root_missing_checked())
        for value in (os.path.join(self.parent, "missing"), None):
            with self.subTest(local_path=value):
                self.context.config.lftp.local_path = value
                self.assertFalse(self._root_missing_checked())
                if value is not None:
                    self.assertFalse(os.path.lexists(value))

    def test_staging_is_vacant_refuses_root_symlink(self):
        record_id = self._seed_bare("Pack")
        decoy = self._decoy()
        os.mkdir(os.path.join(decoy, record_id), 0o700)
        os.symlink(decoy, self.root)
        self.assertFalse(self.own.staging_is_vacant("Pack"))

    def test_remove_vacant_staging_dir(self):
        self._seed_bare("Pack")
        self._make_staging_root()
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

    def test_source_gone_log_line_says_before_it_could_be_checked(self):
        self._seed("Pack")
        self.assertTrue(self.own.set_held("Pack", "source_gone"))
        lines = [m for m in self._messages("info") if "'Pack'" in m]
        self.assertEqual(1, len(lines), lines)
        self.assertIn("before it could be checked", lines[0])
        self.assertNotIn("before it finished", lines[0])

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
        seed_legacy_owned(self.persist, "Legacy")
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


class TestPendingMatchesDestination(BaseStagingTestCase):
    """pending_matches_destination: the exact identity match a pending publication is completed on (D-23, D-51)."""

    def _over_destination(self, name="Pack", is_dir=True):
        """A publishing record whose pending identities are those of the files now at the destination."""
        if is_dir:
            paths = {"e1.mkv": self._write(name + "/e1.mkv"),
                     "sub/e2.mkv": self._write(name + "/sub/e2.mkv", b"y" * 4)}
        else:
            paths = {name: self._write(name)}
        pending = {rel: {field: self._ident(path)[field] for field in IDENT_FIELDS} for rel, path in paths.items()}
        self._seed(name, is_dir)
        self._begin(name, pending)
        return paths

    def _set_pending(self, name, rel, **changes):
        record = self.persist.ownership_get(name)
        record["pending_files"][rel].update(changes)
        self.persist.ownership_put(name, record)

    def test_pending_matches_exact(self):
        self._over_destination("Pack", True)
        self._over_destination("a.mkv", False)
        self.assertTrue(self.own.pending_matches_destination("Pack"))
        self.assertTrue(self.own.pending_matches_destination("a.mkv"))
        self.assertEqual([], self._messages("warning"))

    def test_pending_matches_single_field_mismatch(self):
        for field in ("size", "mtime_ns", "ino"):
            with self.subTest(field=field):
                name = "Pack-" + field
                self._over_destination(name, True)
                value = self.persist.ownership_get(name)["pending_files"]["e1.mkv"][field]
                self._set_pending(name, "e1.mkv", **{field: value + 1})
                self.assertFalse(self.own.pending_matches_destination(name))

    def test_pending_matches_device_compared_only_within_the_run(self):
        self._over_destination()
        dev = self.persist.ownership_get("Pack")["pending_files"]["sub/e2.mkv"]["dev"]
        self._set_pending("Pack", "sub/e2.mkv", dev=dev + 1)
        self.assertFalse(self.own.pending_matches_destination("Pack"))
        self._set_pending("Pack", "sub/e2.mkv", run="0" * 32)
        self.assertTrue(self.own.pending_matches_destination("Pack"))

    def test_pending_matches_missing_file(self):
        self._over_destination()
        os.remove(self._path("Pack/sub/e2.mkv"))
        self.assertFalse(self.own.pending_matches_destination("Pack"))

    def test_pending_matches_link_at_root(self):
        self._over_destination()
        aside = os.path.join(self.parent, "aside")
        os.rename(self._path("Pack"), aside)
        os.symlink(aside, self._path("Pack"))
        self.assertFalse(self.own.pending_matches_destination("Pack"))

    def test_pending_matches_link_below(self):
        self._over_destination()
        aside = os.path.join(self.parent, "aside-sub")
        os.rename(self._path("Pack/sub"), aside)
        os.symlink(aside, self._path("Pack/sub"))
        self.assertFalse(self.own.pending_matches_destination("Pack"))

    def test_pending_matches_link_as_file(self):
        self._over_destination()
        aside = os.path.join(self.parent, "aside-e1.mkv")
        os.rename(self._path("Pack/e1.mkv"), aside)
        os.symlink(aside, self._path("Pack/e1.mkv"))
        self.assertFalse(self.own.pending_matches_destination("Pack"))

    def test_pending_matches_wrong_root_type(self):
        with self.subTest("folder record, file at the destination"):
            self._over_destination("Pack", True)
            shutil.rmtree(self._path("Pack"))
            self._write("Pack")
            self.assertFalse(self.own.pending_matches_destination("Pack"))
        with self.subTest("file record, folder at the destination"):
            self._over_destination("a.mkv", False)
            os.remove(self._path("a.mkv"))
            os.mkdir(self._path("a.mkv"))
            self.assertFalse(self.own.pending_matches_destination("a.mkv"))

    def test_pending_matches_requires_publishing(self):
        self._seed("T", True)
        self._write("T/e1.mkv")
        self.assertFalse(self.own.pending_matches_destination("T"))
        self._seed("U", True, phase="unverified")
        self.assertFalse(self.own.pending_matches_destination("U"))
        seed_legacy_owned(self.persist, "L.mkv", False)
        self.assertFalse(self.own.pending_matches_destination("L.mkv"))
        self.assertFalse(self.own.pending_matches_destination("Unknown"))

    def test_pending_matches_os_error(self):
        self._over_destination()
        target = self._path("Pack")
        real = os.lstat

        def lstat(path, *args, **kwargs):
            if path == target:
                raise PermissionError(13, "Permission denied", path)
            return real(path, *args, **kwargs)
        with patch.object(os, "lstat", lstat):
            self.assertFalse(self.own.pending_matches_destination("Pack"))

    def test_pending_matches_mismatch_logs_one_warning_without_path(self):
        self._over_destination()
        os.remove(self._path("Pack/sub/e2.mkv"))
        self.assertFalse(self.own.pending_matches_destination("Pack"))
        self._assert_one_warning("Pack", "missing")


class TestReconcileStagedRecords(BaseStagingTestCase):
    """reconcile with staging phases (RESEARCH Pitfalls 1 and 2; D-51; PRUNE-07)."""

    def _vacant(self, name="Pack", is_dir=True, **kwargs):
        """A transferring record whose record folder exists and is empty."""
        record_id = self._seed(name, is_dir, **kwargs)
        release = staged_path(self.tmp, record_id, name)
        if is_dir:
            shutil.rmtree(release)
        else:
            os.remove(release)
        return record_id

    def test_reconcile_keeps_staged_partial_over_many_idle_checks(self):
        record_id = self._seed("Pack", files={"e1.mkv.lftp": b"p" * 4})
        for k in range(5):
            self.assertEqual([], self._reconcile({"Pack": None}, 1000.0 + k))
        self.assertEqual(record_id, self.own.record_id("Pack"))
        self.assertEqual("transferring", self.own.phase("Pack"))

    def test_reconcile_keeps_staged_record_when_remote_and_local_absent(self):
        record_id = self._seed("Pack")
        for now in (1000.0, 1000.0 + THRESHOLD + 1, 1000.0 + 3 * THRESHOLD):
            self.assertEqual([], self._reconcile({}, now))
        self.assertEqual(record_id, self.own.record_id("Pack"))

    def test_reconcile_keeps_held_records(self):
        ids = {}
        for reason in HELD_REASONS:
            ids[reason] = self._seed(reason, True, held_reason=reason)
        for k in range(5):
            self.assertEqual([], self._reconcile({}, 1000.0 + k * THRESHOLD))
        for reason, record_id in ids.items():
            self.assertEqual(record_id, self.own.record_id(reason))
            self.assertEqual(reason, self.own.held_reason(reason))

    def test_reconcile_vacant_staging_retired_after_two_idle_checks(self):
        record_id = self._vacant()
        self.assertEqual([], self._reconcile({}, 1000.0))
        self.assertTrue(self.own.has_record("Pack"))
        self.assertEqual([("Pack", CAUSE_ABANDONED)], self._reconcile({}, 1001.0))
        self.assertFalse(self.own.has_record("Pack"))
        self.assertFalse(os.path.lexists(staged_path(self.tmp, record_id)))
        self.assertTrue(os.path.isdir(self.root))

    def test_reconcile_vacant_staging_with_destination_becomes_unverified(self):
        self._vacant()
        path = self._write("Pack/e1.mkv")
        self.assertEqual([], self._reconcile({"Pack": 10}, 1000.0))
        result = self._reconcile({"Pack": 10}, 1001.0)
        self.assertEqual(["Pack"], [name for name, _ in result])
        record = self.persist.ownership_get("Pack")
        self.assertEqual("unverified", record["phase"])
        self.assertEqual({}, record["files"])
        self.assertTrue(os.path.isfile(path))

    def test_reconcile_vacant_not_retired_while_in_flight(self):
        for label, overrides in (("in flight", {"in_flight": {"Pack"}}),
                                 ("no lftp status", {"in_flight": None}),
                                 ("local scan failed", {"local_scan_ok": False})):
            with self.subTest(label):
                record_id = self._vacant()
                for k in range(3):
                    self.assertEqual([], self._reconcile({}, 1000.0 + k, **overrides))
                self.assertEqual(record_id, self.own.record_id("Pack"))
                self.assertEqual("transferring", self.own.phase("Pack"))
                self.own.retire("Pack", "test")

    def test_reconcile_vacant_not_counted_while_reservation_held(self):
        self._vacant()
        self._write("Pack/e1.mkv")
        for k in range(5):
            self.assertEqual([], self._reconcile({"Pack": 10}, 1000.0 + k, busy={"Pack"}))
        self.assertEqual("transferring", self.own.phase("Pack"))
        self.assertEqual([], self._reconcile({"Pack": 10}, 2000.0))
        self.assertEqual(["Pack"], [name for name, _ in self._reconcile({"Pack": 10}, 2001.0)])
        self.assertEqual("unverified", self.own.phase("Pack"))

    def test_reconcile_empty_leftover_in_staging_keeps_record(self):
        record_id = self._vacant()
        with open(staged_path(self.tmp, record_id, "e1.mkv.lftp"), "wb"):
            pass
        for k in range(3):
            self.assertEqual([], self._reconcile({}, 1000.0 + k))
        self.assertEqual(record_id, self.own.record_id("Pack"))

    def test_reconcile_staged_folder_without_files_retired_after_two_idle_checks(self):
        """A release folder that holds no file at all can never be published (begin_publication
        refuses an empty identity map); the idle rule ends its claim as it does for a vacant folder."""
        record_id = self._seed("Pack", files={})
        os.makedirs(staged_path(self.tmp, record_id, "Pack", "a", "b"))
        self.assertEqual([], self._reconcile({}, 1000.0))
        self.assertEqual([("Pack", CAUSE_ABANDONED)], self._reconcile({}, 1001.0))
        self.assertFalse(self.own.has_record("Pack"))
        self.assertTrue(os.path.isdir(staged_path(self.tmp, record_id, "Pack", "a", "b")))

    def test_reconcile_staged_folder_with_any_file_kept(self):
        for label, rel in (("empty file", "e1.mkv"), ("empty leftover", "a/e1.mkv.lftp")):
            with self.subTest(label):
                name = "Pack-" + label.replace(" ", "-")
                record_id = self._seed(name, files={rel: b""})
                for k in range(3):
                    self.assertEqual([], self._reconcile({}, 1000.0 + k))
                self.assertEqual(record_id, self.own.record_id(name))

    def test_reconcile_staged_folder_without_files_linked_is_kept(self):
        record_id = self._seed("Pack", files={})
        os.symlink(self._decoy(), staged_path(self.tmp, record_id, "Pack", "sub"))
        for k in range(3):
            self.assertEqual([], self._reconcile({}, 1000.0 + k))
        self.assertEqual(record_id, self.own.record_id("Pack"))

    # A missing staging root is not "nothing staged" (CR-01, STAGE-03)

    def test_reconcile_missing_staging_root_keeps_transferring_and_held(self):
        plain = self._seed("Plain")
        held = self._seed("Held", held_reason="collision")
        self._unmount()
        now = 1000.0
        for nonempty in (False, True):
            for _ in range(5):
                now += 1
                self.assertEqual([], self._reconcile({}, now, local_listing_nonempty=nonempty))
        self.assertEqual(plain, self.own.record_id("Plain"))
        self.assertEqual(held, self.own.record_id("Held"))
        self.assertEqual(("transferring", None), (self.own.phase("Plain"), self.own.held_reason("Plain")))
        self.assertEqual(("transferring", "collision"), (self.own.phase("Held"), self.own.held_reason("Held")))
        self.assertEqual([], os.listdir(self.tmp))
        for name in ("Plain", "Held"):
            warnings = [m for m in self._messages("warning") if "'{}'".format(name) in m]
            self.assertEqual(1, len(warnings), warnings)
            self.assertNotIn(self.parent, warnings[0])
        self._remount()
        self.assertTrue(os.path.isdir(staged_path(self.tmp, plain, "Plain")))

    def test_reconcile_missing_staging_root_with_destination_not_marked_unverified(self):
        record_id = self._seed("Pack")
        self._unmount()
        path = self._write("Pack/e1.mkv")
        for k in range(5):
            self.assertEqual([], self._reconcile({"Pack": 10}, 1000.0 + k))
        self.assertEqual(record_id, self.own.record_id("Pack"))
        self.assertEqual("transferring", self.own.phase("Pack"))
        self.assertEqual({}, self.persist.ownership_get("Pack")["files"])
        self.assertEqual(["Pack"], os.listdir(self.tmp))
        self.assertTrue(os.path.isfile(path))

    def _absent_record_folder(self):
        record_id = self._seed("Pack")
        shutil.rmtree(staged_path(self.tmp, record_id))
        self.assertTrue(os.path.isdir(self.root))
        return record_id

    def test_reconcile_absent_record_folder_kept_while_listing_empty(self):
        record_id = self._absent_record_folder()
        for k in range(5):
            self.assertEqual([], self._reconcile({}, 1000.0 + k, local_listing_nonempty=False))
        self.assertEqual(record_id, self.own.record_id("Pack"))
        self.assertEqual("transferring", self.own.phase("Pack"))

    def test_reconcile_absent_record_folder_retired_once_listing_nonempty(self):
        record_id = self._absent_record_folder()
        for k in range(5):
            self.assertEqual([], self._reconcile({}, 1000.0 + k, local_listing_nonempty=False))
        self.assertEqual(record_id, self.own.record_id("Pack"))
        self.assertEqual([], self._reconcile({}, 2000.0, local_listing_nonempty=True))
        self.assertTrue(self.own.has_record("Pack"))
        self.assertEqual([("Pack", CAUSE_ABANDONED)], self._reconcile({}, 2001.0, local_listing_nonempty=True))
        self.assertFalse(self.own.has_record("Pack"))
        self.assertTrue(os.path.isdir(self.root))

    def test_reconcile_empty_record_folder_retired_on_empty_listing(self):
        """D-20: a present, empty record folder exists only where SeedSyncarr made it."""
        record_id = self._vacant()
        self.assertEqual([], self._reconcile({}, 1000.0, local_listing_nonempty=False))
        self.assertEqual([("Pack", CAUSE_ABANDONED)],
                         self._reconcile({}, 1001.0, local_listing_nonempty=False))
        self.assertFalse(self.own.has_record("Pack"))
        self.assertFalse(os.path.lexists(staged_path(self.tmp, record_id)))

    def test_reconcile_unverified_kept_while_copy_present(self):
        record_id = self._seed("Pack", phase="unverified")
        self._write("Pack/e1.mkv")
        for k in range(10):
            self.assertEqual([], self._reconcile({"Pack": 10}, 1000.0 + k * THRESHOLD))
        self.assertEqual(record_id, self.own.record_id("Pack"))
        self.assertEqual("unverified", self.own.phase("Pack"))

    def test_reconcile_unverified_retired_when_copy_gone(self):
        with self.subTest("copy gone, local scan ok"):
            self._seed("Pack", phase="unverified")
            mocks = {name: MagicMock() for name in ("rmdir", "remove", "unlink")}
            rmtree = MagicMock()
            with patch.object(os, "rmdir", mocks["rmdir"]), patch.object(os, "remove", mocks["remove"]), \
                    patch.object(os, "unlink", mocks["unlink"]), patch.object(shutil, "rmtree", rmtree):
                self.assertEqual([], self._reconcile({}, 1000.0))
                self.assertTrue(self.own.has_record("Pack"))
                self.assertEqual(["Pack"], [name for name, _ in self._reconcile({}, 1001.0)])
            self.assertFalse(self.own.has_record("Pack"))
            for mock in list(mocks.values()) + [rmtree]:
                mock.assert_not_called()
        with self.subTest("local scan failed"):
            self._seed("Pack", phase="unverified")
            for k in range(3):
                self.assertEqual([], self._reconcile({}, 2000.0 + k, local_scan_ok=False))
            self.assertTrue(self.own.has_record("Pack"))
            self.own.retire("Pack", "test")
        with self.subTest("destination unreadable"):
            self._seed("Pack", phase="unverified")
            target = self._path("Pack")
            real = os.lstat

            def lstat(path, *args, **kwargs):
                if path == target:
                    raise PermissionError(13, "Permission denied", path)
                return real(path, *args, **kwargs)
            with patch.object(os, "lstat", lstat):
                for k in range(3):
                    self.assertEqual([], self._reconcile({}, 3000.0 + k))
            self.assertTrue(self.own.has_record("Pack"))

    def test_reconcile_published_record_follows_existing_rules(self):
        self._seed("Pub.mkv", False, phase="published")
        seed_legacy_owned(self.persist, "Leg.mkv", False)
        result = self._reconcile({"Pub.mkv": None, "Leg.mkv": None, "Other": 5}, 1000.0)
        self.assertEqual({("Pub.mkv", CAUSE_LOCAL_GONE), ("Leg.mkv", CAUSE_LOCAL_GONE)}, set(result))

    def test_reconcile_fresh_published_not_retired_as_local_gone(self):
        self._seed("Pub.mkv", False, phase="published")
        present = {"Pub.mkv": None, "Other": 5}
        for k in range(5):
            self.assertEqual([], self._reconcile(present, 1000.0 + k, fresh_published={"Pub.mkv"}))
        self.assertEqual("published", self.own.phase("Pub.mkv"))
        self.assertEqual([("Pub.mkv", CAUSE_LOCAL_GONE)], self._reconcile(present, 2000.0))

    def test_reconcile_fresh_published_absent_from_model_not_counted(self):
        self._seed("Pub.mkv", False, phase="published")
        for now in (1000.0, 1000.0 + THRESHOLD + 1, 1000.0 + 3 * THRESHOLD):
            self.assertEqual([], self._reconcile({"Other": 5}, now, fresh_published={"Pub.mkv"}))
        self.assertTrue(self.own.has_record("Pub.mkv"))
        self.assertIsNone(self._absent_since("Pub.mkv"))

    def test_reconcile_fresh_published_exemption_ends(self):
        self._seed("Pub.mkv", False, phase="published")
        self.assertEqual([], self._reconcile({"Pub.mkv": 10, "Other": 5}, 1000.0))
        self.assertTrue(self.own.has_record("Pub.mkv"))
        self.assertEqual([("Pub.mkv", CAUSE_LOCAL_GONE)], self._reconcile({"Pub.mkv": None, "Other": 5}, 1001.0))

    def test_reconcile_fresh_published_ignores_other_phases(self):
        record_id = self._seed("T", files={"e1.mkv.lftp": b"p" * 4})
        self.assertEqual(ClaimResult.FRESH, self.own.claim("L", True))
        fresh = {"T", "L"}
        present = {"T": None, "L": None, "Other": 5}
        self.assertEqual([], self._reconcile(present, 1000.0, fresh_published=fresh))
        self.assertEqual([("L", CAUSE_ABANDONED)], self._reconcile(present, 1001.0, fresh_published=fresh))
        self.assertEqual(record_id, self.own.record_id("T"))


class TestRevertLostPublication(BaseStagingTestCase):
    """revert_lost_publication: a completed record whose release is still in staging (D-39)."""

    def _published(self, name="Pack", is_dir=True):
        record_id = uuid.uuid4().hex
        self.persist.ownership_put(name, {
            "id": record_id, "claimed_at": 5.0, "is_dir": is_dir, "complete": True,
            "files": {"e1.mkv": dict(_identity(1), run="r" * 32)},
            "extracted": {"e1.txt": dict(_identity(2), run="r" * 32)},
            "absent_since": None, "phase": "published", "pending_files": {}, "held_reason": None,
        })
        return record_id

    def test_recover_revert_lost_publication_to_transferring(self):
        for held in (None, "collision"):
            with self.subTest(held=held):
                name = "Pack-{}".format(held)
                record_id = self._published(name)
                self.assertTrue(self.own.revert_lost_publication(name, held))
                record = self.persist.ownership_get(name)
                self.assertEqual("transferring", record["phase"])
                self.assertFalse(record["complete"])
                self.assertEqual({}, record["files"])
                self.assertEqual({}, record["extracted"])
                self.assertEqual({}, record["pending_files"])
                self.assertEqual(held, record["held_reason"])
                self.assertEqual(record_id, record["id"])
                self.assertTrue(record["is_dir"])
                self.assertEqual(5.0, record["claimed_at"])
                self.assertEqual(REASON_INCOMPLETE, self.own.content_reason(name))

    def test_recover_revert_lost_publication_refuses_other_phases(self):
        self._seed("T")
        self._seed("P")
        self._begin("P")
        self._seed("U", phase="unverified")
        seed_legacy_owned(self.persist, "L.mkv", False)
        for name in ("T", "P", "U", "L.mkv"):
            with self.subTest(name=name):
                before = self.persist.ownership_get(name)
                self.assertFalse(self.own.revert_lost_publication(name, None))
                self.assertEqual(before, self.persist.ownership_get(name))
        self.assertFalse(self.own.revert_lost_publication("Unknown", None))
        self.assertFalse(self.own.has_record("Unknown"))

    def test_recover_revert_lost_publication_refuses_other_reasons(self):
        self._published()
        before = self.persist.ownership_get("Pack")
        for reason in ("source_gone", "publish_failed", "staged_invalid", "unverified", "x"):
            with self.subTest(reason=reason):
                self.assertFalse(self.own.revert_lost_publication("Pack", reason))
                self.assertEqual(before, self.persist.ownership_get("Pack"))

    def test_recover_revert_lost_publication_no_save_no_file_operation(self):
        self._published()
        self._write("Pack/e1.mkv")
        before = sorted(os.walk(self.parent))
        self.assertTrue(self.own.revert_lost_publication("Pack", "collision"))
        self.assertEqual(before, sorted(os.walk(self.parent)))
        self.persist_callback.assert_not_called()


_REAL_OPEN_DOWNLOADS_DIR = staged_publish.open_downloads_dir
_REAL_OPEN_STAGING_ROOT = staged_publish.open_staging_root
_REAL_FSYNC_DIR_FD = staged_publish.fsync_dir_fd


class TestStagingUnavailable(BaseStagingTestCase):
    """D-55: the staging root is never created while records are in phase transferring or publishing."""

    def _reset(self):
        """A fresh downloads folder, state and ownership object (a new fixture inside one test)."""
        if os.path.lexists(self.tmp):
            shutil.rmtree(self.tmp)
        if os.path.lexists(self.tmp + "-away"):
            shutil.rmtree(self.tmp + "-away")
        os.mkdir(self.tmp)
        self.persist = ControllerPersist(max_tracked_files=100)
        self.logger = MagicMock()
        self.own = TransferOwnership(self.context, self.persist, self.logger,
                                     persist_callback=self.persist_callback)

    def _make_root(self, mode=0o700):
        os.mkdir(self.root)
        os.chmod(self.root, mode)

    def _root_warnings(self):
        warnings = self._messages("warning")
        for message in warnings:
            self.assertNotIn(self.tmp, message)
            self.assertNotIn(self.parent, message)
        return warnings

    def _swap_once_wrapper(self, real):
        """A wrapper around real that swaps the downloads folder for an empty stand-in on its first call."""
        state = {"swapped": False}

        def wrapper(*args, **kwargs):
            if not state["swapped"]:
                state["swapped"] = True
                self._unmount()
            return real(*args, **kwargs)
        return wrapper

    def _two_records(self):
        """A transferring record with staged data and a publishing record, under a real root."""
        rid_t = self._seed("Pack", files={"e1.mkv": b"t" * 7})
        rid_p = self._seed("Pub", phase="publishing", files={"e2.mkv": b"p" * 5})
        records = {name: dict(self.persist.ownership_get(name)) for name in ("Pack", "Pub")}
        with open(staged_path(self.tmp, rid_t, "Pack", "e1.mkv"), "rb") as f:
            data = f.read()
        return rid_t, rid_p, records, data

    def _assert_records(self, records):
        for name, record in records.items():
            self.assertEqual(record, self.persist.ownership_get(name), name)

    def _assert_staged_data(self, record_id, data):
        with open(staged_path(self.tmp, record_id, "Pack", "e1.mkv"), "rb") as f:
            self.assertEqual(data, f.read())

    def test_has_staged_records_states(self):
        self.assertIs(False, self.own.has_staged_records())
        self._seed("Done", phase="published")
        self.assertIs(False, self.own.has_staged_records())
        self._seed("Notice", phase="unverified")
        self.assertIs(False, self.own.has_staged_records())
        self._seed("T", phase="transferring")
        shutil.rmtree(self.tmp)
        self.assertIs(True, self.own.has_staged_records())
        self.own.retire("T", "test")
        self.assertIs(False, self.own.has_staged_records())
        os.mkdir(self.tmp)
        self._seed("P", phase="publishing")
        shutil.rmtree(self.tmp)
        self.assertIs(True, self.own.has_staged_records())
        os.mkdir(self.tmp)

    def test_staging_unavailable_states(self):
        cases = (
            ("transferring, root missing", "transferring", "missing", True),
            ("publishing, root missing", "publishing", "missing", True),
            ("no record, root missing", None, "missing", False),
            ("complete only, root missing", "published", "missing", False),
            ("unverified only, root missing", "unverified", "missing", False),
            ("transferring, root present", "transferring", "present", False),
            ("no record, root present", None, "present", False),
            ("transferring, downloads folder absent", "transferring", "no_downloads", False),
            ("transferring, root is a symlink", "transferring", "symlink", False),
            ("transferring, root is a file", "transferring", "file", False),
        )
        for label, phase, root, expected in cases:
            with self.subTest(label):
                self._reset()
                if phase is not None:
                    self._seed("Pack", phase=phase)
                if os.path.lexists(self.root):
                    shutil.rmtree(self.root)
                if root == "present":
                    self._make_root()
                elif root == "symlink":
                    os.symlink(self._decoy(), self.root)
                elif root == "file":
                    with open(self.root, "wb"):
                        pass
                elif root == "no_downloads":
                    shutil.rmtree(self.tmp)
                listing = sorted(os.listdir(self.tmp)) if os.path.isdir(self.tmp) else None
                self.assertIs(expected, self.own.staging_unavailable())
                if listing is None:
                    self.assertFalse(os.path.lexists(self.tmp))
                else:
                    self.assertEqual(listing, sorted(os.listdir(self.tmp)))

    def test_ensure_staging_root_creates_once_without_records(self):
        old = os.umask(0o022)
        self.addCleanup(os.umask, old)
        log = _DescriptorLog()
        with patch("controller.transfer_ownership.os.open", side_effect=log.open), \
                patch("controller.transfer_ownership.os.close", side_effect=log.close):
            self.assertIs(True, self.own.ensure_staging_root())
        self.assertTrue(log.opened)
        self.assertEqual(sorted(log.opened), sorted(log.closed))
        self.assertTrue(os.path.isdir(self.root))
        self.assertEqual(0o700, self._mode(self.root))
        inode = os.lstat(self.root).st_ino
        self.assertIs(True, self.own.ensure_staging_root())
        self.assertEqual(inode, os.lstat(self.root).st_ino)
        self.assertEqual([Constants.TRANSFER_STAGING_DIR_NAME], os.listdir(self.tmp))
        self.assertEqual([], self._root_warnings())
        os.rmdir(self.root)
        decoy = self._decoy()
        os.symlink(decoy, self.root)
        self.assertIs(False, self.own.ensure_staging_root())
        self.assertTrue(os.path.islink(self.root))
        self.assertEqual([], os.listdir(decoy))
        warnings = self._root_warnings()
        self.assertEqual(1, len(warnings), warnings)
        self.assertIn("symlink", warnings[0])
        os.remove(self.root)
        shutil.rmtree(self.tmp)
        self.assertIs(False, self.own.ensure_staging_root())
        self.assertFalse(os.path.lexists(self.tmp))

    def test_ensure_staging_root_never_creates_while_records_exist(self):
        for phase in ("transferring", "publishing"):
            with self.subTest(phase=phase):
                self._reset()
                self._seed("Pack", phase=phase)
                shutil.rmtree(self.root)
                listing = sorted(os.listdir(self.tmp))
                self.assertIs(False, self.own.ensure_staging_root())
                self.assertEqual(listing, sorted(os.listdir(self.tmp)))
                warnings = self._root_warnings()
                self.assertEqual(1, len(warnings), warnings)
                self.assertIn("missing", warnings[0])
                self._make_root()
                sync = MagicMock()
                with patch.object(staged_publish, "fsync_dir_fd", sync):
                    self.assertIs(True, self.own.ensure_staging_root())
                sync.assert_not_called()

    def test_ensure_staging_root_tightens_an_app_owned_root_beside_records(self):
        record_id = self._seed("Pack")
        os.chmod(self.root, 0o755)
        listing = sorted(os.listdir(self.tmp))
        self.assertIs(True, self.own.ensure_staging_root())
        self.assertEqual(0o700, self._mode(self.root))
        self.assertEqual(listing, sorted(os.listdir(self.tmp)))
        self.assertEqual([], self._root_warnings())
        self.assertTrue(os.path.isdir(staged_path(self.tmp, record_id)))
        with self.subTest("symlink at the root's name"):
            self._reset()
            self._seed("Pack")
            shutil.rmtree(self.root)
            decoy = self._decoy()
            os.mkdir(os.path.join(decoy, "inside"))
            os.chmod(os.path.join(decoy, "inside"), 0o755)
            os.chmod(decoy, 0o755)
            os.symlink(decoy, self.root)
            self.assertIs(False, self.own.ensure_staging_root())
            self.assertTrue(os.path.islink(self.root))
            self.assertEqual(decoy, os.readlink(self.root))
            self.assertEqual(["inside"], os.listdir(decoy))
            self.assertEqual(0o755, self._mode(decoy))
        with self.subTest("root of another owner"):
            self._reset()
            self._seed("Pack")
            os.chmod(self.root, 0o755)
            with patch("controller.staged_publish.os.geteuid", return_value=os.geteuid() + 1):
                self.assertIs(False, self.own.ensure_staging_root())
            self.assertEqual(0o755, self._mode(self.root))

    def test_ensure_staging_root_syncs_new_root_then_downloads_folder(self):
        synced = []

        def sync(fd):
            synced.append(os.fstat(fd).st_ino)
            return _REAL_FSYNC_DIR_FD(fd)
        with patch.object(staged_publish, "fsync_dir_fd", sync):
            self.assertIs(True, self.own.ensure_staging_root())
        self.assertEqual([os.lstat(self.root).st_ino, os.lstat(self.tmp).st_ino], synced)

    def test_ensure_staging_root_sync_failure_refuses(self):
        for failing_call in (1, 2):
            with self.subTest(failing_call=failing_call):
                self._reset()
                calls = {"n": 0}

                def sync(fd):
                    calls["n"] += 1
                    if calls["n"] == failing_call:
                        raise OSError(5, "I/O error")
                    return _REAL_FSYNC_DIR_FD(fd)
                with patch.object(staged_publish, "fsync_dir_fd", sync):
                    self.assertIs(False, self.own.ensure_staging_root())
                warnings = self._root_warnings()
                self.assertEqual(1, len(warnings), warnings)
                self.assertIn("OSError", warnings[0])
                if os.path.lexists(self.root):
                    self.assertEqual([], os.listdir(self.root))

    def test_swap_before_ensure_staging_root_creates_nothing(self):
        rid_t, _rid_p, records, data = self._two_records()
        wrapper = self._swap_once_wrapper(_REAL_OPEN_DOWNLOADS_DIR)
        with patch.object(staged_publish, "open_downloads_dir", wrapper):
            self.assertIs(False, self.own.ensure_staging_root())
        self.assertEqual([], os.listdir(self.tmp))
        self._assert_records(records)
        self._remount()
        self._assert_staged_data(rid_t, data)

    def test_swap_after_downloads_open_creates_nothing_in_the_stand_in(self):
        rid_t, _rid_p, records, data = self._two_records()
        wrapper = self._swap_once_wrapper(_REAL_OPEN_STAGING_ROOT)
        with patch.object(staged_publish, "open_staging_root", wrapper):
            self.assertIn(self.own.ensure_staging_root(), (True, False))
        self.assertEqual([], os.listdir(self.tmp))
        self._assert_records(records)
        self._remount()
        self._assert_staged_data(rid_t, data)

    def test_delete_staged_copy_ends_the_pause_for_a_transferring_record(self):
        record_id = self._seed_bare("Pack")
        self.assertIs(True, self.own.staging_unavailable())
        self.assertTrue(self.own.finish_staged_delete("Pack", record_id))
        self.assertIs(False, self.own.staging_unavailable())
        self._reset()
        record_id = self._seed("Pub", phase="publishing")
        shutil.rmtree(self.root)
        self.assertIs(True, self.own.staging_unavailable())
        self.assertFalse(self.own.finish_staged_delete("Pub", record_id))
        self.assertIs(True, self.own.staging_unavailable())

    # The record-folder step only opens the staging root

    def test_ensure_staging_dir_never_creates_the_root(self):
        self._seed_bare("Pack")
        listing = sorted(os.listdir(self.tmp))
        self.assertIsNone(self.own.ensure_staging_dir("Pack"))
        self.assertEqual(listing, sorted(os.listdir(self.tmp)))
        self.assertFalse(os.path.lexists(self.root))
        self._assert_one_warning("Pack", "missing")

    def _two_transferring(self):
        rid = self._seed("Pack", files={"e1.mkv": b"t" * 7})
        self._seed("Second", files={"e2.mkv": b"s" * 3})
        records = {name: dict(self.persist.ownership_get(name)) for name in ("Pack", "Second")}
        with open(staged_path(self.tmp, rid, "Pack", "e1.mkv"), "rb") as f:
            data = f.read()
        return rid, records, data

    def test_swap_before_ensure_staging_dir_creates_nothing(self):
        rid, records, data = self._two_transferring()
        wrapper = self._swap_once_wrapper(_REAL_OPEN_DOWNLOADS_DIR)
        with patch.object(staged_publish, "open_downloads_dir", wrapper):
            self.assertIsNone(self.own.ensure_staging_dir("Pack"))
        self.assertEqual([], os.listdir(self.tmp))
        self._assert_records(records)
        for k in range(5):
            self.assertEqual([], self._reconcile({}, 1000.0 + k, local_listing_nonempty=False))
        for k in range(5):
            self.assertEqual([], self._reconcile({}, 2000.0 + k, local_listing_nonempty=True))
        self.assertEqual([], os.listdir(self.tmp))
        for name, record in records.items():
            self.assertEqual(record["id"], self.own.record_id(name))
            self.assertEqual("transferring", self.own.phase(name))
        self._remount()
        self._assert_staged_data(rid, data)

    def test_swap_after_root_open_creates_nothing_in_the_stand_in(self):
        rid, records, data = self._two_transferring()
        wrapper = self._swap_once_wrapper(_REAL_OPEN_RECORD_DIR)
        with patch.object(staged_publish, "open_record_dir", wrapper):
            self.assertIsNone(self.own.ensure_staging_dir("Pack"))
        self.assertEqual([], os.listdir(self.tmp))
        self._assert_records(records)
        self._remount()
        self._assert_staged_data(rid, data)


def _idents(**sizes):
    """An identity map as capture_staged_tree returns it: "<key>.mkv" -> identity, distinct inodes."""
    return {
        "{}.mkv".format(key): {"size": size, "mtime_ns": 1_700_000_000_000_000_000 + index,
                               "ino": 2000 + index, "dev": 7}
        for index, (key, size) in enumerate(sorted(sizes.items()), start=1)
    }


def _with(files, rel, **changes):
    """A deep copy of files with one identity's fields changed."""
    result = {path: dict(identity) for path, identity in files.items()}
    result[rel].update(changes)
    return result


def _dev_shifted(files):
    """A deep copy of files with every device number increased by one."""
    return {path: dict(identity, dev=identity["dev"] + 1) for path, identity in files.items()}


class TestVerificationMarker(BaseStagingTestCase):
    """The saved post-transfer check kept with a staged record (D-58, D-23)."""

    def _recorded(self, name="Pack"):
        self._seed(name)
        files = _idents(a=10, b=20)
        self.assertTrue(self.own.record_verification(name, files))
        return files

    def _restarted(self):
        """A second ownership object over the reloaded state file (a new run id)."""
        persist2 = ControllerPersist.from_str(self.persist.to_str())
        own2 = TransferOwnership(self.context, persist2, self.logger, persist_callback=MagicMock())
        self.assertNotEqual(self.own._run_id, own2._run_id)
        return own2

    def test_record_then_match(self):
        files = self._recorded()
        self.assertTrue(self.own.has_verification("Pack"))
        self.assertTrue(self.own.verification_matches("Pack", files))
        self.assertFalse(self.own.record_verification("Pack", files))
        self.assertTrue(self.own.verification_matches("Pack", files))

    def test_match_is_exact(self):
        files = self._recorded()
        added = dict(files)
        added["c.mkv"] = {"size": 30, "mtime_ns": 1, "ino": 3000, "dev": 7}
        removed = {path: identity for path, identity in files.items() if path != "b.mkv"}
        renamed = {("c.mkv" if path == "b.mkv" else path): identity for path, identity in files.items()}
        cases = {
            "size": _with(files, "a.mkv", size=11),
            "mtime_ns": _with(files, "a.mkv", mtime_ns=files["a.mkv"]["mtime_ns"] + 1),
            "ino": _with(files, "a.mkv", ino=9999),
            "dev": _with(files, "a.mkv", dev=8),
            "added": added,
            "removed": removed,
            "renamed": renamed,
        }
        for case, other in cases.items():
            with self.subTest(case=case):
                self.assertFalse(self.own.verification_matches("Pack", other))
        self.assertTrue(self.own.verification_matches("Pack", files))

    def test_no_marker_never_matches(self):
        self._seed("Pack")
        self.assertFalse(self.own.has_verification("Pack"))
        self.assertFalse(self.own.verification_matches("Pack", _idents(a=10, b=20)))
        self.assertFalse(self.own.verification_matches("Pack", {}))
        self.assertFalse(self.own.verification_matches("Unknown", _idents(a=10)))

    def test_malformed_maps_are_refused(self):
        self._seed("Pack")
        good = _idents(a=10, b=20)
        missing = _with(good, "a.mkv")
        del missing["a.mkv"]["ino"]
        cases = {
            "empty": {},
            "missing_field": missing,
            "extra_field": _with(good, "a.mkv", run="r"),
            "bool_field": _with(good, "a.mkv", size=True),
            "inode_zero": _with(good, "a.mkv", ino=0),
            "unclean_path": {"../x": dict(good["a.mkv"]), "b.mkv": dict(good["b.mkv"])},
            "not_a_dict": [("a.mkv", good["a.mkv"])],
        }
        for case, files in cases.items():
            with self.subTest(case=case):
                self.assertFalse(self.own.record_verification("Pack", files))
                self.assertFalse(self.own.has_verification("Pack"))
                self.assertTrue(self.own.record_verification("Pack", good))
                self.assertFalse(self.own.verification_matches("Pack", files))
                self.assertTrue(self.own.clear_verification("Pack"))
        with self.subTest(case="too_many"):
            with patch.object(ControllerPersist, "OWNERSHIP_MAX_FILES_PER_ROOT", 2):
                too_many = _idents(a=10, b=20, c=30)
                self.assertFalse(self.own.record_verification("Pack", too_many))
                self.assertFalse(self.own.has_verification("Pack"))
                self.assertTrue(self.own.record_verification("Pack", good))
                self.assertFalse(self.own.verification_matches("Pack", too_many))

    def test_digest_does_not_depend_on_insertion_order(self):
        files = self._recorded()
        reordered = {path: dict(files[path]) for path in reversed(list(files))}
        self.assertNotEqual(list(files), list(reordered))
        self.assertTrue(self.own.verification_matches("Pack", reordered))

    def test_recording_is_refused_outside_phase_transferring(self):
        self._seed("Publishing", phase="publishing", pending_files={"e1.mkv": dict(_identity(), run="r")})
        self._seed("Published", phase="published")
        self._seed("Unverified", phase="unverified")
        files = _idents(a=10)
        for name in ("Publishing", "Published", "Unverified", "..", "a/b"):
            with self.subTest(name=name):
                before = self.persist.ownership_get(name)
                self.assertFalse(self.own.record_verification(name, files))
                self.assertFalse(self.own.has_verification(name))
                self.assertEqual(before, self.persist.ownership_get(name))

    def test_after_a_restart_the_device_number_is_not_compared(self):
        files = self._recorded()
        own2 = self._restarted()
        self.assertTrue(own2.has_verification("Pack"))
        self.assertTrue(own2.verification_matches("Pack", _dev_shifted(files)))
        self.assertTrue(own2.verification_matches("Pack", files))
        self.assertFalse(own2.verification_matches("Pack", _with(files, "b.mkv", ino=9999)))

    def test_within_one_run_the_device_number_is_compared(self):
        files = self._recorded()
        self.assertFalse(self.own.verification_matches("Pack", _dev_shifted(files)))

    def test_recording_again_after_a_restart_restamps_the_run(self):
        files = self._recorded()
        own2 = self._restarted()
        self.assertTrue(own2.record_verification("Pack", files))
        self.assertFalse(own2.verification_matches("Pack", _dev_shifted(files)))
        self.assertTrue(own2.verification_matches("Pack", files))

    def test_clear_verification(self):
        self._recorded()
        self.assertTrue(self.own.clear_verification("Pack"))
        self.assertFalse(self.own.has_verification("Pack"))
        self.assertFalse(self.own.clear_verification("Pack"))
        self.assertNotIn("verified", self.persist.ownership_get("Pack"))

    def test_marker_lifecycle_through_the_record_transitions(self):
        self._recorded("Pack")
        self._begin("Pack")
        self.assertTrue(self.own.has_verification("Pack"))
        self.assertTrue(self.own.abort_publication("Pack", "publish_failed"))
        self.assertTrue(self.own.has_verification("Pack"))
        self._begin("Pack")
        self.assertTrue(self.own.complete_publication("Pack"))
        self.assertFalse(self.own.has_verification("Pack"))
        self.assertNotIn("verified", self.persist.ownership_get("Pack"))

        self._recorded("Two")
        self.assertTrue(self.own.mark_unverified("Two"))
        self.assertFalse(self.own.has_verification("Two"))
        self.assertNotIn("verified", self.persist.ownership_get("Two"))

        self._recorded("Three")
        self._begin("Three")
        self.assertTrue(self.own.complete_publication("Three"))
        self.own.confirm_completion("Three")
        self.assertEqual(ClaimResult.FRESH, self.own.claim("Three", True))
        self.assertEqual("transferring", self.own.phase("Three"))
        self.assertFalse(self.own.has_verification("Three"))
        self.assertNotIn("verified", self.persist.ownership_get("Three"))

    def test_recording_does_not_save(self):
        files = self._recorded()
        self.own.has_verification("Pack")
        self.own.verification_matches("Pack", files)
        self.own.clear_verification("Pack")
        self.own.record_verification("Pack", files)
        self.persist_callback.assert_not_called()
