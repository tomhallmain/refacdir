import os

from refacdir.file_renamer import FileRenamer
from refacdir.filename_ops import FilenameMappingDefinition
from lib.utils import Utils
from refacdir.utils.confirm import confirm_action
from lib.translations import LocalizedText, _
from lib.logger import setup_logger

# Set up logger for batch renamer
logger = setup_logger('batch_renamer')

class Location:
    def __init__(self, root, exclude_dirs=[]):
        if not isinstance(root, str):
            raise TypeError(LocalizedText("directory root must be a string, got {0} ({1})", type(root), root))
        self.root = Utils.fix_path(root)
        self.exclude_dirs = list(map(lambda p: Utils.fix_path(p), exclude_dirs))

    @staticmethod
    def construct(location_obj):
        """
        Build a Location from either a bare path string or a dict.

        YAML shapes accepted for a "location" entry (used by every action
        type's ``locations``/``source_dir``/``target_dir``/``root`` fields):
          - A plain string: the root directory path.
          - A dict: ``{"root": "<path>", "exclude_dirs": ["<relative subdir>", ...]}``
            — ``exclude_dirs`` is optional, paths relative to ``root``.

        Paths may contain the literal placeholder ``{{USER_HOME}}``, expanded
        to the current user's home directory. Path separators are normalized
        for the current OS regardless of which slash style was typed.
        """
        if isinstance(location_obj, dict):
            return Location(**location_obj)
        else:
            return Location(location_obj)

    def __str__(self):
        if len(self.exclude_dirs) == 0:
            return f"{self.root}"
        else:
            return f"{self.root} (excluding dirs: {self.exclude_dirs})"


class DirectoryFlattener:
    """
    Take all files in recursive directories and flatten them into the base directory.
    """
    def __init__(self, name, location, search_patterns=[], test=True, skip_confirm=False, app_actions=None):
        logger.info(f"Initializing directory flattener: {name}")
        self.name = name
        self.location = Location.construct(location)
        if search_patterns is None or len(search_patterns) == 0:
            mappings_list = [{"search_patterns": [lambda f: True], "rename_tag": self.location.root}]
        else:
            mappings_list = [{"search_patterns": search_patterns, "rename_tag": self.location.root}]
        mappings = FilenameMappingDefinition.construct_mappings(mappings_list)
        self.batch_renamer = BatchRenamer(name, mappings, [self.location], test=test,
                                          skip_confirm=skip_confirm, recursive=True, make_dirs=False,
                                          find_unused_filenames=True, app_actions=app_actions)

    def run(self):
        logger.info(f"Running directory flattener: {self.name}")
        self.flatten()

    def flatten(self):
        logger.info(f"Flattening directory: {self.location.root}")
        self.batch_renamer.move_files()


class BatchRenamer:
    DESCRIPTIONS = {
        "batch_move_files": "move files to target specified in mappings from",
        "batch_rename_by_ctime": "rename files by ctime at",
        "batch_rename_by_mtime": "rename files by mtime at",
        "batch_rename_by_name_hash": "rename files by name hash at",
    }

    def __init__(self, name, mappings, locations, test=True, skip_confirm=False, recursive=True,
                 preserve_alpha=False, make_dirs=False, find_unused_filenames=False, app_actions=None,
                 skip_missing_locations=False):
        logger.info(f"Initializing batch renamer: {name} with {len(mappings)} mappings and {len(locations)} locations")
        self.name = name
        self.mappings = mappings
        self.locations = locations
        self.test = test
        self.skip_confirm = skip_confirm
        self.recursive = recursive
        self.preserve_alpha = preserve_alpha
        self.make_dirs = make_dirs
        self.find_unused_filenames = find_unused_filenames
        self.app_actions = app_actions
        # When True, execute() skips location roots that are not directories
        # (with a warning) and runs on the rest; it still fails if none exist.
        self.skip_missing_locations = skip_missing_locations

    @staticmethod
    def _location_root(location):
        if isinstance(location, Location):
            return location.root
        if isinstance(location, dict):
            return location["root"]
        return location

    def _drop_missing_locations(self):
        """Remove locations whose root is not a directory, warning for each.
        Raises if every location is missing."""
        present = []
        for location in self.locations:
            root = BatchRenamer._location_root(location)
            if isinstance(root, str) and Utils.isdir_with_retry(root):
                present.append(location)
            else:
                logger.warning(_("{0} - Directory not found, skipping location: {1}").format(self.name, root))
        if not present:
            error_msg = LocalizedText(
                "None of the locations for {0} were found: {1}",
                self.name, Utils.stringify_list(self.locations, do_print=False),
            )
            logger.error(error_msg)
            raise Exception(error_msg)
        self.locations = present

    def _get_renamer(self, location):
        if isinstance(location, Location):
            file_renamer = FileRenamer(root=location.root, test=self.test, preserve_alpha=self.preserve_alpha,
                                       exclude_dirs=location.exclude_dirs, find_unused_filenames=self.find_unused_filenames)
        elif isinstance(location, str):
            file_renamer = FileRenamer(root=location, test=self.test, preserve_alpha=self.preserve_alpha,
                                       find_unused_filenames=self.find_unused_filenames)
        elif isinstance(location, dict):
            root = location["root"]
            exclude_dirs = location["exclude_dirs"]
            file_renamer = FileRenamer(root=root, test=self.test, preserve_alpha=self.preserve_alpha, exclude_dirs=exclude_dirs,
                                       find_unused_filenames=self.find_unused_filenames)
        else:
            error_msg = LocalizedText("Invalid location provided: {0}", location)
            logger.error(error_msg)
            raise Exception(error_msg)
        return file_renamer

    def move_files(self):
        self.execute(_func="batch_move_files")

    def rename_by_ctime(self):
        self.execute(_func="batch_rename_by_ctime")

    def rename_by_mtime(self):
        self.execute(_func="batch_rename_by_mtime")

    def rename_by_name_hash(self):
        self.execute(_func="batch_rename_by_name_hash")

    @staticmethod
    def rename_tag_is_optional(func):
        """True if a config's ``function`` makes complete names without a rename_tag."""
        return func in ("rename_by_name_hash", "batch_rename_by_name_hash")

    def scan(self) -> dict:
        """
        Scan every location's mappings without touching any files. Returns
        ``{location: {compiled_pattern: [matched_filenames]}}``, one entry
        per location, matching ``FileRenamer.scan_mappings``'s per-location
        shape.

        Safe to call regardless of ``self.test`` — used both by
        ``execute()``'s single-scan optimization (a real run's scan and its
        actual operation share this one pass, rather than scanning twice)
        and by ``refacdir/llm/preview.py``'s match/affected-file preview for
        LLM-drafted RENAMER and DIRECTORY_FLATTENER actions.
        """
        scanned_by_location = {}
        for location in self.locations:
            file_renamer = self._get_renamer(location)
            scanned_by_location[location] = file_renamer.scan_mappings(self.mappings, recursive=self.recursive)
        return scanned_by_location

    @staticmethod
    def _dedupe_cross_pattern_matches(scanned_by_location):
        """
        ``scan()`` takes one snapshot of every pattern's matches, per location,
        before any rename in this batch runs — that snapshot is then handed to
        the real operation so it never re-scans (see execute()'s comment
        above). If two patterns in the same mapping both matched the same
        file (e.g. a broad catch-all alongside a more specific literal), the
        first pattern processed would rename that file away, then the next
        pattern would try to act on a name that no longer exists.

        This is a pure in-memory pass over the already-collected match lists
        (no extra filesystem calls, so it stays cheap even at very large file
        counts): each matched file is kept under only the first pattern (in
        mapping/dict order — the same order patterns are later processed in)
        that claimed it, and dropped from every later pattern's list.
        """
        for scanned in scanned_by_location.values():
            seen = set()
            for pattern, filenames in scanned.items():
                deduped = []
                for filename in filenames:
                    if filename in seen:
                        logger.warning(
                            _("{0} matches more than one search pattern in this mapping; keeping it under the first pattern only.").format(filename)
                        )
                        continue
                    seen.add(filename)
                    deduped.append(filename)
                scanned[pattern] = deduped

    @staticmethod
    def resolve_function(func):
        """The FileRenamer method name for a config's ``function``, which may
        leave out the ``batch_`` prefix. Raises if there is none."""
        for name in (func, f"batch_{func}"):
            if isinstance(name, str) and name in BatchRenamer.DESCRIPTIONS:
                return name
        error_msg = LocalizedText(
            "Invalid function provided: {0}. Must be one of: {1}",
            func, ", ".join(name.removeprefix("batch_") for name in BatchRenamer.DESCRIPTIONS),
        )
        logger.error(error_msg)
        raise Exception(error_msg)

    def execute(self, _func, _desc="rename files at"):
        _func = BatchRenamer.resolve_function(_func)
        _desc = BatchRenamer.DESCRIPTIONS[_func]

        if self.skip_missing_locations:
            self._drop_missing_locations()

        # For real (non-test) runs, scan each location's mappings exactly once up
        # front. The same {pattern: [filenames]} results decide whether there's
        # anything to do below, and are then handed to the real operation further
        # down, so the operation never re-scans files this pass already found.
        scanned_by_location = None
        if not self.test:
            scanned_by_location = self.scan()
            BatchRenamer._dedupe_cross_pattern_matches(scanned_by_location)
            any_found = any(
                filenames
                for scanned in scanned_by_location.values()
                for filenames in scanned.values()
            )

        if self.test:
            logger.info("|=============== " + _("TESTING BATCH RENAME PROCESS: {0} (no change to be made)").format(self.name) + " ===============|")
        elif not any_found:
            logger.warning(_("{0} - No files found at {1} ({2})").format(
                self.name, Utils.stringify_list(self.locations, do_print=False), _func
            ))
            return
        else:
            logger.info("|=============== " + _("BATCH RENAME PROCESS STARTED: {0}").format(self.name) + " ===============|")

        logger.info(f"About to {_desc} locations: {Utils.stringify_list(self.locations, do_print=False)}")
        logger.info(f"With mapping patterns: {Utils.stringify_dict(self.mappings, do_print=False)}")

        if not self.test and not self.skip_confirm:
            found = sum(
                len(filenames)
                for scanned in scanned_by_location.values()
                for filenames in scanned.values()
            )
            locations = "\n".join(
                str(BatchRenamer._location_root(location)) for location in self.locations
            )
            if not confirm_action(
                self.app_actions,
                _("Confirm renaming"),
                _('Run "{0}" on {1} file(s) found?').format(self.name, found),
                details=_("Locations:") + "\n" + locations,
            ):
                logger.info(_("Operation cancelled by user"))
                return

        for location in self.locations:
            logger.info(f"Processing location: {location}")
            file_renamer = self._get_renamer(location)
            operation = getattr(file_renamer, _func)
            scanned = scanned_by_location[location] if scanned_by_location is not None else None
            operation(self.mappings, recursive=self.recursive, make_dirs=self.make_dirs, scanned=scanned)

        logger.info("|=============== " + _("BATCH RENAME PROCESS COMPLETE: {0}").format(self.name) + " ===============|\n\n")
