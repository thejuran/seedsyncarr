# Phase 131: Prune Only Transferred Files - Pattern Map

**Mapped:** 2026-11-29
**Files analyzed:** 19 (2 new source, 9 modified source, 2 new test modules, 6 modified test modules / docs groups)
**Analogs found:** 19 / 19 (every file has an in-repo analog; nothing needs an external pattern)

All paths are relative to the repo root; Python sources live under `src/python/`.

> **Note on D-17..D-19 (decided after RESEARCH.md):** RESEARCH.md's Pattern 3 manifest is a plain list of relative paths. D-19 requires a **recorded identity** for each file: size plus mtime captured at transfer completion, plus inode/device where available. D-18 requires revoking a completed record when a successful local scan shows the local copy gone. D-17 makes the skip log name the specific blocking file. The assignments below fold these in. Where RESEARCH.md and D-17..D-19 disagree, D-17..D-19 win.

## File Classification

| New/Modified File | Role | Data Flow | Closest Analog | Match Quality |
|-------------------|------|-----------|----------------|---------------|
| `src/python/controller/transfer_ownership.py` (NEW) | service (collaborator) | CRUD + file-I/O (disk probe/walk/lstat) | `src/python/controller/root_reservation.py` (leaf-lock registry) + `src/python/controller/auto_delete_manager.py` (collaborator ctor, BFS, skip logging) | role-match (composite) |
| `src/python/controller/controller_persist.py` (MOD) | model (persist schema) | file-I/O (JSON round-trip) | itself: `imported_children` / `absent_since` blocks | exact |
| `src/python/controller/command_processor.py` (MOD) | controller (command handler) | request-response | itself: `_handle_queue` reservation block, `_handle_delete` | exact |
| `src/python/controller/model_pipeline.py` (MOD) | service (pipeline) | batch / transform (under model lock) | itself: `_commit_downloaded_membership`, `_prune_downloaded_files`, `feed_model_builder` | exact |
| `src/python/controller/auto_delete_manager.py` (MOD, optional) | service | transform (BFS) | itself: `run_bfs_and_coverage` | exact |
| `src/python/controller/controller.py` (MOD) | controller (coordinator) | event-driven (Timer, webhook) | itself: Timer evidence gate L1405-1420, webhook schedule loop L1035-1037, ctor wiring L298-336 | exact |
| `src/python/controller/extract/dispatch.py` (MOD) | service (worker thread) | file-I/O | itself: `_Task`, `__move_tree`, listener notify L236-242 | exact |
| `src/python/controller/extract/extract_process.py` (MOD) | service (process bridge) | pub-sub (mp queue) | itself: `ExtractCompletedResult`, `__ExtractListener` L17-39 | exact |
| `src/python/controller/__init__.py` (MOD, optional) | config (exports) | n/a | itself, L1-14 | exact |
| `src/python/seedsyncarr.py` (likely unchanged) | config (bootstrap) | file-I/O | `_persist_controller_now` L279-287, `_load_controller_persist` L580-602 | reference only |
| `src/python/tests/unittests/test_controller/test_transfer_ownership.py` (NEW) | test (unit) | n/a | `tests/unittests/test_controller/test_root_reservation.py` | exact |
| `src/python/tests/unittests/test_controller/test_prune_ownership.py` (NEW) | test (scenario, Controller.process) | n/a | `tests/unittests/test_controller/test_import_credit.py` | exact |
| `src/python/tests/unittests/test_controller/test_controller_persist.py` (MOD) | test | n/a | itself L283-319 (`absent_since` tests) | exact |
| `src/python/tests/unittests/test_controller/test_auto_delete.py` (MOD: `BaseAutoDeleteTestCase`) | test fixture | n/a | itself L12-40 | exact |
| `test_auto_delete_rearm.py`, `test_import_credit.py`, `test_transfer_state_safety.py`, `test_controller_unit.py`, `test_controller.py` (MOD) | test migration | n/a | `BaseAutoDeleteTestCase.setUp` seeding loop | exact |
| `tests/unittests/test_controller/test_extract/test_dispatch.py` (+ `test_dispatch_staging.py`, `test_extract_process.py`) (MOD) | test | n/a | `test_dispatch.py` L19, L152 | exact |
| `CHANGELOG.md` (MOD) | docs | n/a | commit `30220569` (`## [Unreleased]` draft precedent) | exact |
| `README.md` L86, L218-226; `docs/CONFIGURATION.md` L169; `SECURITY.md` (MOD) | docs | n/a | existing sentences at those lines | exact |
| `src/python/controller/controller.py` L31-32 comment (MOD) | comment fix | n/a | n/a ("300 s" becomes "60 s") | trivial |

---

## Pattern Assignments

### `src/python/controller/transfer_ownership.py` (NEW, service, CRUD + file-I/O)

**Analogs:** `controller/root_reservation.py` (leaf lock, module docstring with lock-order contract), `controller/auto_delete_manager.py` (collaborator constructor and logging), `system/scanner.py` (stat usage).

**Module docstring + leaf-lock pattern** (`root_reservation.py` L1-36, L67-98). Copy the style: a module docstring that states the lock order, then a class with a private `threading.Lock` that is a **leaf** (never held while calling out):
```python
"""
...
Lock order: reservation -> Controller.__model_lock -> __auto_delete_lock.
The registry's own lock is a leaf (never held while calling out). ...
"""
import threading
from typing import Dict, Optional

class RootReservations:
    def __init__(self):
        self.__lock = threading.Lock()
        self.__held: Dict[str, RootReservation] = {}

    def acquire(self, name: str, holder: str) -> Optional[RootReservation]:
        with self.__lock:
            if name in self.__held:
                return None
            ...
```
For TransferOwnership the new leaf sits **after** `__auto_delete_lock` in the order: reservation -> model_lock -> auto_delete_lock -> ownership lock. **Never call `persist_callback` while holding it** (RESEARCH Pitfall 5: the callback takes `__persist_lock`, then `to_str`, then the ownership lock).

**Collaborator constructor** (`auto_delete_manager.py` L47-65). Single-underscore attributes, and use the caller's logger directly so test assertions on `self.controller.logger.info` still see the lines:
```python
def __init__(self, context, persist, file_op_manager, logger):
    # Single-underscore storage only — never self.__x inside a collaborator,
    # which would mangle to _AutoDeleteManager__x and break any identity
    # check against _Controller__x (RESEARCH.md Pitfall 3 / D-03).
    self._context = context
    self._persist = persist
    ...
    self.logger = logger
```
> Note: TransferOwnership itself owns no lock that the Controller shares, so `self.__lock` (double-underscore, as in `RootReservations`) is fine for the private lock. The single-underscore rule applies to **injected** shared objects (`_persist`, `_context`).

**Skip-log formatting with a capped path list** (`auto_delete_manager.py` L171-189). Reuse it for D-17's "names the specific untransferred file" and the D-19 identity-mismatch reason (first 5 sanitized paths plus `(+N more)`):
```python
dup_list = sorted(path for paths in dupes.values() for path in paths)
shown = [sanitize_log_value(path) for path in dup_list[:5]]
suffix = ""
if len(dup_list) > 5:
    suffix = " (+{} more)".format(len(dup_list) - 5)
self.logger.warning(
    "Auto-delete skipped for '{}': ... ({}{}); ... Local copy left in place for "
    "manual removal".format(sanitize_log_value(file_name), len(dupes), ", ".join(shown), suffix))
```
Dedup (D-11): INFO the first time per (root, reason), DEBUG on repeats, INFO again when the reason changes. There is no existing dedup helper, so this is new code. The bounded-dict eviction idiom comes from `controller_persist.py` L88-96 (`popitem(last=False)` on an `OrderedDict`).

**BFS walk with node limit** (`auto_delete_manager.py` L109-149). Copy it for the model-side "every file owned" check and for the completion manifest. Use `child.is_dir` as the leaf test (comment at L137-141 explains why) and `/`-joined relative paths:
```python
frontier = collections.deque((c, c.name) for c in file.get_children())
nodes_visited = 0
while frontier:
    nodes_visited += 1
    if nodes_visited > _AUTO_DELETE_BFS_NODE_LIMIT:
        ...  # terminal
    child, rel_path = frontier.popleft()
    grandchildren = child.get_children()
    if not child.is_dir:
        ...
    frontier.extend((g, rel_path + "/" + g.name) for g in grandchildren)
```
Import `_AUTO_DELETE_BFS_NODE_LIMIT` from `.auto_delete_manager`. Don't define a second limit.

**Disk identity capture/compare (D-19)** (`system/scanner.py` L93-98, L118-124). The repo reads stat via `os.stat(path)` / `entry.stat().st_mtime`. For identity, use `os.lstat` (don't follow symlinks; a symlink counts as unowned) and record `{"size": st.st_size, "mtime_ns": st.st_mtime_ns, "ino": st.st_ino, "dev": st.st_dev}`. Treat `ino`/`dev` of 0 as "unavailable" and skip that comparison. Wrap every stat or walk in `try/except OSError`, and treat a failure as **not owned / non-empty** (fail safe, logged), matching RESEARCH "Empty-destination probe". Where to capture: the record is completed in the ModelPipeline commit pass under the model lock (Pattern 3), so do the `os.lstat` capture there, bounded by the node limit. Alternatively, defer capture to a TransferOwnership method that runs outside the model lock on the same cycle. Planner's choice, but the capture must happen once at verified completion, not at prune time.

**Path containment.** Manifest strings are only compared, never joined into a delete path (RESEARCH Anti-Patterns). For the disk walk, `os.walk(os.path.join(local_path, root), followlinks=False)`. Refuse root names containing `/`, `\0`, or equal to `..`/`.` (RESEARCH Code Examples note).

---

### `src/python/controller/controller_persist.py` (MOD, model, file-I/O)

**Analog:** the file itself.

**Key constant** (L17-23). Add `__KEY_OWNERSHIP = "ownership"` next to the others:
```python
__KEY_IMPORTED_CHILDREN = "imported_children"
__KEY_ABSENT_SINCE = "absent_since"
```

**Collection init with a comment block** (L59-71). Same commented-attribute style for `self.ownership` (an `OrderedDict`) and `self.legacy_upgrade = False`, plus the new leaf lock (RESEARCH Pattern 1).

**Cap-and-evict on insert** (L88-96). D-15 changes the level from `debug` to **`warning`** and requires naming the evicted root via `sanitize_log_value`:
```python
if len(self.imported_children) >= self._max_tracked_files:
    evicted_root, _ = self.imported_children.popitem(last=False)
    self._logger.debug(
        "Evicted imported_children root '{}' (limit: {})".format(
            evicted_root, self._max_tracked_files))
```
`common` already exports `sanitize_log_value`. Add it to the L6 import: `from common import overrides, Constants, Persist, PersistError, BoundedOrderedSet`.

**Eviction stats** (L117-133). Add `'ownership_evictions'` and `'ownership_root_count'` keys to the returned dict (counter field on the instance, since OrderedDict has no `total_evictions`).

**Optional-key, type-checked load** (L219-230). This is the template for loading `ownership`. A non-dict raises `PersistError`, and malformed entries are skipped (fail-safe = unowned):
```python
# absent_since is optional for backwards compatibility with old persist files
absent_since_dct = dct.get(ControllerPersist.__KEY_ABSENT_SINCE, {})
if not isinstance(absent_since_dct, dict):
    raise PersistError(
        "Error parsing ControllerPersist: 'absent_since' must be a dict, "
        "got {}".format(type(absent_since_dct).__name__))
for file_name, timestamp in absent_since_dct.items():
    if not isinstance(file_name, str) or not isinstance(timestamp, (int, float)):
        # Skip malformed entries silently -- tolerant of schema drift
        continue
    persist.absent_since[file_name] = float(timestamp)
```
For ownership, use `dct.get(KEY, None)`, then `persist.legacy_upgrade = ownership_dct is None` (D-08 detection, RESEARCH Pattern 1 example), then validate each record's fields (`id` str, `claimed_at` number, `complete` bool, `files` dict of rel path to identity dict per D-19, `extracted` same shape, `absent_since` number or null). Reject any manifest path that is absolute or contains a `..` segment (V5).

**Serialize** (L245-254). Snapshot under the ownership lock:
```python
dct[ControllerPersist.__KEY_ABSENT_SINCE] = dict(self.absent_since)
return json.dumps(dct, indent=Constants.JSON_PRETTY_PRINT_INDENT)
```

**Upgrade-marker semantics:** `from_file_with_limit` (L256-270) returns a blank `cls(...)` for a missing file, so `legacy_upgrade` stays False (fresh install, no notice). The corrupt-file path in `seedsyncarr.py` L590-600 also gives a blank persist, so there's no notice there either (RESEARCH Open Q2).

---

### `src/python/controller/command_processor.py` (MOD, controller, request-response)

**Analog:** the file itself.

**Injection** (L46-70). Add an `ownership` param, store it as `self.__ownership` (this class already uses double-underscore for injected managers; keep that local style), and add one line to the Args docstring:
```python
def __init__(self, lftp_manager, file_op_manager, persist, logger,
             root_reservations, completion_gate):
    ...
    self.__completion_gate = completion_gate
    self.logger = logger.getChild("CommandProcessor")
```
Update the class docstring's "Construction" paragraph (L40-43) to list the ownership collaborator.

**Claim site: inside the reservation, after the completion gate, before `lftp.queue`** (L177-218). The claim goes between the verdict block (ends L200) and `self.__lftp_manager.queue(...)` (L206), inside `if not self._is_submitted_unobserved(file):`. Roll back a **fresh** claim in the `except LftpError` branch:
```python
with reservation:
    verdict = self.__completion_gate.verdict(file.name, file.remote_size)
    ...
    try:
        if not self._is_submitted_unobserved(file):
            # >>> ownership.claim(file.name, file.is_dir) here (fresh / resume / none)
            # >>> persist_callback() for a fresh claim, BEFORE queue (D-01)
            self.__lftp_manager.queue(file.name, file.is_dir)
            self.__completion_gate.invalidate(file.name, "transfer submitted")
        if not is_auto:
            self.__persist.stopped_file_names.discard(file.name)
            self.__persist.downloaded_file_names.discard(file.name)
            self.__persist.imported_file_names.discard(file.name)
            self.__persist.imported_children.pop(file.name, None)
        return True, None, None
    except LftpError as e:
        # >>> roll back a fresh claim here
        return False, "Lftp error: {}".format(str(e)), 500
```
Pitfall 4 / D-16: a **fresh** claim (AUTO or USER) must also clear `imported_file_names` and `imported_children` for the root, the same four lines as the USER branch (L210-215), and signal the controller thread to discard pending notices and cancel the Timer (see controller.py `__process_commands` below).

**Durability call.** CommandProcessor has no `persist_callback` today. Either inject it or have `TransferOwnership.claim` call it. Error handling copies `controller.py` L1021-1029:
```python
if persist_changed and self.__persist_callback is not None:
    try:
        self.__persist_callback()
    except Exception as e:
        self.logger.warning(
            "Immediate persist after import credit failed: {}".format(type(e).__name__))
```

**Retire on Delete Local** (L281-304). After `self.__file_op_manager.delete_local(file, reservation=reservation)` (L292), add `ownership.retire(file.name, "deleted locally")`. The `downloaded_file_names.add` at L300 stays, but must **not** create ownership (D-06).

**AUTO-skip log style** (L150-155). Use the same INFO line shape for "transfer into existing content; not eligible for pruning":
```python
self.logger.info(
    "Skipping auto-queue of '{}': guarded at execution time".format(
        sanitize_log_value(file.name)))
```

---

### `src/python/controller/model_pipeline.py` (MOD, service, batch/transform under model lock)

**Analog:** the file itself.

**Injection** (L33-67). Add `ownership=None` as a trailing keyword (same as `completion_gate=None` at L43), stored as `self._ownership` (single underscore, L56-66 convention).

**Completion + manifest hook** (L399-407). Insert the call right after `_commit_downloaded_membership()`, inside the model lock:
```python
with self._model_lock:
    model_diff = ModelDiffUtil.diff_models(self._model, new_model)
    self.apply_model_diff(model_diff)
    self.prune_extracted_files()
    self._prune_downloaded_files(latest_remote_scan)
    self._commit_downloaded_membership()
    # >>> self._mark_owned_transfers_complete()   (Pattern 3 + D-19 identity capture)
    # >>> self._retire_absent_ownership(...)       (D-14 / D-18)
```
**Level-triggered commit loop shape to copy** (L329-353), including the idempotent iteration and the INFO line:
```python
for name in self._model.get_file_names():
    ...
    file = self._model.get_file(name)
    if file.state in (ModelFile.State.DOWNLOADED, ModelFile.State.EXTRACTED):
        self.logger.info(
            "Committing completed download '{}' to downloaded list".format(sanitize_log_value(name)))
```
**Anti-pattern guard:** `_commit_downloaded_membership` and `detect_and_track_download` (L205-228) must **not** write ownership (D-06). Add a test.

**Absence retirement (D-14) mirrors `_prune_downloaded_files`** (L272-305): the same "successful remote scan only" guard, `time.time()`, and `_LIFECYCLE_ABSENCE_THRESHOLD_SECONDS`:
```python
if latest_remote_scan is None or latest_remote_scan.failed:
    return
now = time.time()
model_file_names = self._model.get_file_names()
for file_name in list(self._persist.downloaded_file_names):
    if file_name in model_file_names:
        first_absent = absent_since.pop(file_name, None)
        ...
    else:
        absent_since.setdefault(file_name, now)
```
For ownership, use `record["absent_since"]` instead of `persist.absent_since`.

**D-18 (new, extends D-14):** "local copy observed gone" on a **successful local scan** for a `complete` owned root (the root is in the model with `local_size is None`, or has left the model while the local scan succeeded) means retire. `build_and_apply_model` today receives only `latest_remote_scan` (L377, called at L112). The planner must thread `latest_local_scan` through `update_model()` into `build_and_apply_model` (signature change, update the `Controller._build_and_apply_model` shim at `controller.py` L636). D-14 says an unmounted or empty folder must not count as gone. A local scan that **succeeded but is empty** is ambiguous, so be conservative: D-18 only revokes delete permission, which is the fail-safe direction, so revoking is acceptable. Note it in the plan.

**Do not retire on `_notify_lifecycle_reset(..., "root removed from model")`** (L365-367). RESEARCH Pattern 8 explains why.

**Extraction outputs** (`feed_model_builder` L196-199). Extend this loop:
```python
if extracted_results:
    for result in extracted_results:
        self._persist.extracted_file_names.add(result.name)
        # >>> if ownership complete for result.name and extract path == local path:
        # >>>     ownership.add_extracted(result.name, result.outputs)  (+ D-19 identity via lstat)
    self._model_builder.set_extracted_files(self._persist.extracted_file_names)
```
Use `getattr(result, "outputs", ())` so old pickled results and MagicMock-based tests still work.

---

### `src/python/controller/controller.py` (MOD, coordinator, event-driven)

**Analog:** the file itself.

**Comment fix** (L30-36). Change "At the default 300 s delay this waits ~2 h" to "At the default 60 s delay this waits ~24 min" (24 re-arms x 60 s). Comment only.

**Import + construction (D-05 pattern)** (L10-27 imports; L292-336 wiring). Add `from .transfer_ownership import TransferOwnership` next to the others, construct it in `__init__` **before** `CommandProcessor` (L298), and inject the same instance into `CommandProcessor`, `AutoDeleteManager` (L312) and `ModelPipeline` (L324). Copy the comment shape:
```python
# Auto-delete BFS+coverage collaborator — receives already-constructed instances
# (D-05: no manager constructed here; injected objects are the same instances
# Controller holds so mock.patch targets remain bound in controller.controller).
self.__auto_delete_mgr = AutoDeleteManager(
    context=self.__context,
    persist=self.__persist,
    file_op_manager=self.__file_op_manager,
    logger=self.logger,
)
```
TransferOwnership needs `context.config.lftp.local_path` (the extract path config is used for the D-03 realpath check).

**Upgrade notice (D-08/D-09)**. Insert right after `self.__persist.set_base_logger(self.logger)` (L178-179):
```python
self.logger = context.logger.getChild("Controller")
# Set logger for persist to enable eviction logging
self.__persist.set_base_logger(self.logger)
# >>> if self.__persist.legacy_upgrade: self.logger.warning(<D-09 text verbatim>); self.__persist.legacy_upgrade = False
```

**Webhook acceptance gate** (L835-860, L955-975). The `downloaded_file_names` evidence check at L839 and the `downloaded_file_names.add(root_name)` at L970 **stay** for import recording (D-06: they keep their non-prune jobs). They must not create ownership.

**Schedule-time pre-check** (L1031-1037, replace):
```python
if accepted_roots and self.__context.config.autodelete.enabled:
    for root_name in accepted_roots:
        self.__schedule_auto_delete(root_name)
```
With: `if not ownership.has_record(root_name): ownership.log_skip(root_name, "no SeedSyncarr ownership record"); continue` (RESEARCH Code Examples). The arm-on-commit loop (L1004-1019) also feeds `accepted_roots`, so it is covered by the same pre-check.

**Fire-time gate replacement** (L1405-1420). Replace this block:
```python
if file_name not in self.__persist.downloaded_file_names:
    self.logger.warning(
        "Auto-delete refused for '{}': not downloaded by SeedSyncarr".format(
            sanitize_log_value(file_name)))
    self.__clear_auto_delete_rearms(file_name)
    return
```
With `reason = ownership.ineligibility_reason(file)`, then `ownership.log_skip(...)`, `self.__clear_auto_delete_rearms(file_name)`, `return` (terminal, no re-arm, **do not** pop `imported_children`). The terminal-skip shape to copy is L1395-1403 (model-missing branch). D-19 identity mismatches and D-17 metadata files feed into the "unowned content" reason here.

**Dry-run move** (L1362-1368). Move the `if self.__context.config.autodelete.dry_run:` block from before the reservation to **after** the ownership gate (RESEARCH Pitfall 6), still inside `with self.__model_lock` or right after it, keeping `self.__clear_auto_delete_rearms(file_name)`. Existing `test_execute_dry_run_does_not_delete` must still pass.

**Retire after dispatch** (L1501-1513). After the `delete_local` handoff, add `ownership.retire(file_name, "pruned")`:
```python
handed_off = True
self.__file_op_manager.delete_local(file, reservation=reservation)
self.logger.info("Auto-deleted local file '{}'".format(sanitize_log_value(file_name)))
```

**Fresh-claim side effects on the controller thread** (`__process_commands` L1541-1565). Extend the existing USER-QUEUE block so a fresh claim from **any** origin triggers the same reset (Pitfall 4):
```python
if command.action == Controller.Command.Action.QUEUE and \
        (getattr(command, "origin", None) is None or command.origin.name != 'AUTO'):
    self._discard_pending_notices(command.filename, "user requeue")
    self._cancel_auto_delete(command.filename, "user requeue")
```
Drive it from `ownership.pop_fresh_claims()` (or a return flag) using cause `"new transfer claimed"`. `_cancel_auto_delete` (L1178-1199) and `_discard_pending_notices` (L1209-1237) are safe here (no model lock held).

---

### `src/python/controller/auto_delete_manager.py` (MOD, optional)

**Analog:** itself, `run_bfs_and_coverage` L67-219. If the ownership coverage check stays in TransferOwnership, this file only needs `_AUTO_DELETE_BFS_NODE_LIMIT` exported (already module-level). If the planner folds the check in here, add a new reason code. Ownership skips are **terminal** but must not go through `_AUTO_DELETE_TERMINAL_SKIPS` (controller.py L49), because that path pops `imported_children` (RESEARCH Anti-Patterns). Keep ownership skips out of this method's return codes.

---

### `src/python/controller/extract/dispatch.py` (MOD, worker thread, file-I/O)

**Analog:** itself.

- `ExtractListener.extract_completed` (L20-27). Add `outputs: Optional[List[str]] = None` as a keyword.
- `_Task` (L72-79). Add `self.outputs = []`.
- `__move_tree` (L303-328). Every branch that publishes a **file** at `dst` (`os.replace(src, dst)` / `os.rename(src, dst)`) appends `dst`. A directory moved whole by `os.rename` needs an `os.walk(dst, followlinks=False)` to enumerate its files. Thread the task (or an accumulator list) into `__publish_staged_output` (L252-278) and `__move_tree` as an argument; both are private.
- Notify (L236-242):
```python
for listener in listeners_snapshot:
    if completed:
        listener.extract_completed(task.root_name, task.root_is_dir)
```
Becomes `listener.extract_completed(task.root_name, task.root_is_dir, outputs=task.outputs)`. Paths are **absolute** here; ModelPipeline makes them root-relative and drops anything outside `<local_path>/<root>/`.

### `src/python/controller/extract/extract_process.py` (MOD, pub-sub)

**Analog:** itself L17-39:
```python
class ExtractCompletedResult:
    def __init__(self, timestamp: datetime, name: str, is_dir: bool):
        self.timestamp = timestamp
        self.name = name
        self.is_dir = is_dir
...
def extract_completed(self, name: str, is_dir: bool):
    self.logger.info("Extraction completed for {}".format(name))
    completed_result = ExtractCompletedResult(timestamp=datetime.datetime.now(), name=name, is_dir=is_dir)
    self.completed_queue.put(completed_result)
```
Add `outputs=None` to both (store `list(outputs or ())`). The object is pickled across the multiprocessing queue, so keep it plain data.

---

### `src/python/tests/unittests/test_controller/test_transfer_ownership.py` (NEW, unit test)

**Analog:** `tests/unittests/test_controller/test_root_reservation.py` L1-30: a plain `unittest.TestCase`, the collaborator constructed directly in `setUp`, and contract-style test names:
```python
import threading
import unittest
from controller.root_reservation import RootReservations

class TestRootReservations(unittest.TestCase):
    """Contract tests for the per-root operation reservation registry."""
    def setUp(self):
        self.reservations = RootReservations()
```
Use pytest's `tmp_path` (or `tempfile.TemporaryDirectory`) for the empty-destination probe (`name`, `name.lftp`, `name.lftp-pget-status`, dangling symlink, symlinked dir), the D-19 identity tests (replace a file with the same name and size but a different mtime/inode, which must be refused), and the D-17 tests (`.DS_Store` / `@eaDir` inside an owned folder blocks, and the log names it).

### `src/python/tests/unittests/test_controller/test_prune_ownership.py` (NEW, scenario test)

**Analog:** `tests/unittests/test_controller/test_import_credit.py`. Copy these parts:
- the module docstring that states the incident and the contract (L1-26)
- the model-tree builders `_child`, `_dir`, `_committed_pack` (L49-68, L150-160)
- `BaseImportCreditTestCase` (L161-214): a real `WebhookManager`, a re-built Controller, `_make_controller_started()`, and the `_put`, `_webhook`, `_messages(level)`, `_fire`, `_reset_logs` helpers:
```python
class BaseImportCreditTestCase(BaseAutoDeleteTestCase):
    def setUp(self):
        super().setUp()
        self.wm = WebhookManager(self.mock_context)
        self.controller = Controller(context=self.mock_context, persist=self.persist, webhook_manager=self.wm)
        self._make_controller_started()
    def _messages(self, level):
        method = getattr(self.controller.logger, level)
        return [str(c.args[0]) for c in method.call_args_list if c.args]
    def _fire(self, root=ROOT):
        self.controller._Controller__execute_auto_delete(root)
```
Base harness: `tests/unittests/test_controller/base.py` L10-80 (patches `controller.controller.ModelBuilder/LftpManager/ScanManager/FileOperationManager/MultiprocessingLogger/MemoryMonitor/CompletionGate/ArrQueueClient`). TransferOwnership is **not** patched (it must be real for these tests), so constructing it must not touch the filesystem at init. The disk walk must be overridable (RESEARCH Pattern 4 step 4), or point `local_path` at a `tmp_path`.

Cover every CONTEXT.md regression bullet plus D-17 (metadata file blocks, named in log), D-18 (local copy gone + remote present means retire, and a later same-name copy is not pruned), and D-19 (same name and size, different mtime/inode, means skip).

### `src/python/tests/unittests/test_controller/test_controller_persist.py` (MOD)

**Analog:** itself L283-319 (the `absent_since` round-trip / in-to_str / backward-compat / malformed-skipped quartet). Write the same four for `ownership`, plus `legacy_upgrade` True/False cases and an eviction WARNING (assert on a MagicMock logger via `set_base_logger`).

### `BaseAutoDeleteTestCase` + ~5 dependent modules (MOD, test migration)

**Analog:** `test_auto_delete.py` L26-33. Today it seeds `downloaded`:
```python
for name in ("test_file.mkv", "Pack.S01", "single_file.mkv", ...):
    self.persist.downloaded_file_names.add(name)
```
Keep this loop and also seed owned+complete records through one shared test helper. For MagicMock dir files, the manifest must list their children. With D-19, file identity must also match, or the disk-walk check must be stubbed out. Budget a dedicated plan task (RESEARCH Pitfall 1).

### Extract tests (MOD)

`test_dispatch.py` L19 (test listener signature) and L152 (`assert_called_once_with("aaa", False)`) become keyword-aware (`outputs=[...]` or `ANY`). `test_extract_process.py` hangs on macOS, so rely on PR CI.

### `CHANGELOG.md` (MOD, docs)

**Analog:** commit `30220569` added a `## [Unreleased]` block above the latest release with a one-paragraph "draft notes for X" lead-in. The current file starts at `## [1.8.1] - 2026-11-22` (L7) with `### Fixed` / `### Security` / `### Changed` subsections and requirement IDs in parentheses (e.g. `(ARR-01)`). Add `## [Unreleased]` with draft 1.8.2 notes that carry the D-09 text verbatim, tagged `(PRUNE-05)`.

### Docs: `README.md` L86 and L225-226, `docs/CONFIGURATION.md` L169, `SECURITY.md` L43

Existing sentences to edit:
- README L86: "When enabled, it applies only to releases SeedSyncarr itself downloaded". Define this as "transferred by SeedSyncarr under its own ownership record, with every file in the folder accounted for".
- README L225-226: "A forged import can only lead to a deletion when pruning is enabled and the name matches a release SeedSyncarr downloaded". Update so that a name match alone is never enough (an ownership record plus a matching identity are both required).
- CONFIGURATION.md L169 `enabled` row: same eligibility wording.
- SECURITY.md: add a pruning-eligibility bullet near L43 in the same bold-lead bullet style, plus the residual-risk sentence (RESEARCH Open Q4; owner ruling "does not claim zero risk").

---

## Shared Patterns

### Log sanitization (CWE-117, D-13)
**Source:** `from common import sanitize_log_value`, used throughout (e.g. `command_processor.py` L3, L150-155; `auto_delete_manager.py` L121-123, L174).
**Apply to:** every new log line containing a root name, child path, manifest path, or evicted root. Paths from the disk walk count too (they come from scanner/webhook-controlled names).

### Collaborator construction (D-05) and attribute naming (Pitfall 3)
**Source:** `controller.py` L292-336; `auto_delete_manager.py` L52-54; `model_pipeline.py` L45-66.
**Apply to:** TransferOwnership (constructed once in `Controller.__init__`, injected everywhere). Injected shared objects are stored single-underscore in `AutoDeleteManager`/`ModelPipeline`/TransferOwnership. `CommandProcessor` keeps its existing double-underscore style.

### Lock ordering
**Source:** `root_reservation.py` L31-36; `controller.py` L1303-1319 docstring.
**Order:** reservation -> `__model_lock` -> `__auto_delete_lock` -> ownership leaf lock. `persist_callback` (`seedsyncarr.py` L279-287, takes `__persist_lock`) must be called with **no** controller lock and no ownership lock held (`controller.py` L1021-1029 shows it called outside every lock).

### Immediate durable write
**Source:** `controller.py` L1021-1029 (call `persist_callback`, catch `Exception`, WARNING with `type(e).__name__` only, never the message: security rule, no internal details).
**Apply to:** fresh claim (before `lftp.queue`), retirement (optional), D-18 revocation (optional; the periodic save covers it, fail-safe).

### Fail-safe terminal skip
**Source:** `controller.py` L1395-1403 / L1413-1420 (`__clear_auto_delete_rearms` + `return`), and `try/finally` reservation release L1374-1513.
**Apply to:** every ownership ineligibility at fire time. Any `OSError` in a probe, walk, or lstat counts as ineligible.

### Persist schema evolution
**Source:** `controller_persist.py` L185-230 (`dct.get(key, default)`, `isinstance` checks, `PersistError` for a wrong container type, silent skip for malformed entries) and the backward-compat tests at `test_controller_persist.py` L214, L256, L300.
**Apply to:** the `ownership` key and its records.

## No Analog Found

| File / concern | Role | Data Flow | Reason |
|----------------|------|-----------|--------|
| Skip-log dedup (INFO once, DEBUG repeat, INFO on change) inside `transfer_ownership.py` | utility | in-memory | No existing per-key log-dedup helper. Build a small bounded `OrderedDict` per RESEARCH Pattern 5, using the eviction idiom from `controller_persist.py` L88-96 |
| D-19 file identity (size + mtime_ns + ino/dev) | utility | file-I/O | Only `system/scanner.py` L97/L124 reads stat, and only for display. There's no identity-compare code. Use `os.lstat`, fail safe on `OSError` |
| D-18 local-scan-driven revocation | service | batch | Existing absence logic (`model_pipeline.py` L272-305) only looks at the remote scan. The local scan result must be threaded into `build_and_apply_model` (signature change) |

## Conventions

Derived with `gsd-tools verify conventions --derive --scope src/python/controller`:

| Axis | Dominant | Share | Entropy | Status |
|------|----------|-------|---------|--------|
| File-name casing | snake_case | 75% | 0.667 | named contract |
| Identifier casing (classes) | PascalCase | 82% | 0.530 | named contract |
| Export style | n/a (Python) | n/a | n/a | insufficient data; Python uses explicit `X as X` re-exports in `controller/__init__.py` |
| Import style | relative `from .x import` within `controller/` (61%) vs absolute `from common import` | 61% | 0.967 | contested hotspot |
| Wildcard imports | explicit only | 100% | 0 | named contract |

**Contested hotspots (author's choice).** Python import relativity is split by intent. Sibling modules inside the `controller` package use relative imports (`from .auto_delete_manager import ...`, `controller.py` L10-28), and cross-package modules (`common`, `model`, `lftp`) use absolute imports. Match the local file's style: `transfer_ownership.py` should use `from .auto_delete_manager import _AUTO_DELETE_BFS_NODE_LIMIT` and `from common import sanitize_log_value, Constants`. The repo-level CJS<->SDK dual resolver split (`bin/lib/**` CJS vs `sdk/src/**` ESM) is the prototype of this kind of intentional split, where each half is internally consistent and contested only in aggregate. It does not occur in this Python tree.

## Metadata

**Analog search scope:** `src/python/controller/` (incl. `extract/`), `src/python/system/scanner.py`, `src/python/seedsyncarr.py`, `src/python/tests/unittests/test_controller/`, `CHANGELOG.md` + git history, `README.md`, `SECURITY.md`, `docs/CONFIGURATION.md`
**Files scanned:** 17
**Pattern extraction date:** 2026-11-29
