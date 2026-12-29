import glob
import hashlib
import os
import re
import sys
from refacdir.filename_ops import FilenameMappingDefinition, _strip_parenthetical_index
from refacdir.search_funcs import RENAMED_STEM_LENGTH
from refacdir.utils.confirm import ask_yes_no
from lib.logger import setup_logger
from lib.translations import LocalizedText, _
from lib.utils import Utils

# Set up logger for file renamer
logger = setup_logger('file_renamer')

def find_alpha_substring(s): 
    """
    Find a substring with high information value in a filename
    TODO maybe make this better by checking if the prior char was "_" or "-" and if not including any digits prior to the alpha char
    """
    for i, val in enumerate(s):
        if val.isalpha():
            return s[i:]
    return ""

def alpha_basename_part(basename):
    """
    Nested directories will show in the "basename" value after os.path.splittext so need to only grab the alpha substring from the true file basename
    """
    if "\\" in basename:
        last_slash_index = basename.rindex("\\")
    elif "/" in basename:
        last_slash_index = basename.rindex("/")
    else:
        alpha_str = find_alpha_substring(basename)
        return "" if alpha_str == "" else "_" + alpha_str        
    file_basename = basename[last_slash_index+1:]
    alpha_str = find_alpha_substring(file_basename)
    return "" if alpha_str == "" else "_" + alpha_str

_NAME_HASH_LENGTH = 10
_COLLISION_INDEX_LENGTH = len(" (99)")
_NAME_HASH_REGEX = re.compile(r"(?:^|_)[0-9a-f]{%d}$" % _NAME_HASH_LENGTH)


def hashed_name(basename, prefix=""):
    """
    ``prefix`` + the start of the name + "_" + a hash of the whole name + extension.

    The result depends only on the name, so a file downloaded again gets the
    name its first copy got. A download index such as " (1)" is not part of the
    name. A name already in this form is returned unchanged.
    """
    stem, extension = os.path.splitext(_strip_parenthetical_index(basename))
    max_length = RENAMED_STEM_LENGTH - _COLLISION_INDEX_LENGTH
    if (stem.startswith(prefix) and _NAME_HASH_REGEX.search(stem)
            and Utils.path_length(stem) <= max_length):
        return basename

    room = max(0, max_length - _NAME_HASH_LENGTH - 1 - Utils.path_length(prefix))
    start = stem
    while Utils.path_length(start) > room:
        start = start[:-1]
    if len(start) < len(stem) and stem[len(start)].isalnum():
        # Cut inside a word: go back to the last separator unless that costs over half.
        separators = [match.start() for match in re.finditer(r"[\W_]", start)]
        if separators and separators[-1] >= room / 2:
            start = start[:separators[-1]]
    start = start.rstrip(" ._-")
    digest = hashlib.sha256(stem.encode("utf-8", "surrogatepass")).hexdigest()[:_NAME_HASH_LENGTH]
    return prefix + (start + "_" if start else "") + digest + extension


class FileRenamer:
    TIMESTAMP_REGEX = r'_(\d{17})(?=_|$)'
    
    def __init__(self, root=".", test=False, log_changes=True, preserve_alpha=True, exclude_dirs=[], find_unused_filenames=False):
        if not Utils.isdir_with_retry(root):
            raise Exception(LocalizedText("Invalid root directory {0}", root))
        self.root = root
        self.test = test
        self.log_changes = log_changes
        self.preserve_alpha = preserve_alpha
        self.find_unused_filenames = find_unused_filenames
        self.exclude_dirs = []
        self.check_exclusions = len(exclude_dirs) > 0
        for d in exclude_dirs:
            if not Utils.isdir_with_retry(os.path.join(root, d)):
                raise Exception(LocalizedText("Invalid exclude directory: {0}", d))
            self.exclude_dirs.append(os.path.normpath(d))

    def set_target_dir(self, target_dir):
        self.target_dir = target_dir

    def _is_excluded(self, filepath):
        for exclude_dir in self.exclude_dirs:
            if filepath.startswith(exclude_dir):
                return True
        return False

    def _is_ineligible_file(self, filepath):
        # Without long_path, isdir is False for a directory over the length limit.
        return os.path.isdir(Utils.long_path(filepath)) or (self.check_exclusions and self._is_excluded(filepath))

    def rename_file(self, filename, new_filename, count, target_dir, failures):
        rename_dir = target_dir if target_dir else os.path.dirname(filename)
        new_filename_full_path = os.path.join(rename_dir, new_filename)
        made_dirs = False
        if target_dir is not None and ("/" in new_filename or "\\" in new_filename):
            os.makedirs(os.path.dirname(new_filename_full_path), exist_ok=True)
            made_dirs = True
        if filename == new_filename_full_path:
            if False:
                logger.debug("File rename not necessary")
            return count
        try:
            if not self.test:
                # Only the source: a target over the length limit should fail.
                os.rename(Utils.long_path(filename), new_filename_full_path)
                from refacdir.batch_job_history import record_file_operation

                op_type = "move" if target_dir is not None else "rename"
                # filename/new_filename_full_path are relative to self.root (the
                # caller chdir's into it before this runs) — record absolute paths
                # instead, since a later reversal has no reason to be running from
                # this same cwd and a relative path would silently fail to resolve.
                record_file_operation(op_type, os.path.abspath(filename), os.path.abspath(new_filename_full_path))
            count += 1
            if self.log_changes:
                if self.test:
                    logger.info(_("TEST rename {0} to {1}").format(filename, new_filename_full_path))
                elif target_dir is not None:
                    logger.info(_("moved {0} to {1}").format(filename, target_dir))
                else:
                    logger.info(_("renamed {0} to {1}").format(filename, new_filename_full_path))
        except OSError as e:
            # By type: Windows words the message in the system language.
            if isinstance(e, FileExistsError) and not made_dirs:
                raise
            logger.error(_("Failed to rename {0} to {1}").format(filename, new_filename_full_path))
            logger.error(str(e))
            failures.append(filename)
        return count

    def get_unique_filename(self, rename_dir, new_filename):
        attempts = 1
        basename, ext = os.path.splitext(os.path.basename(new_filename))
        while True:
            if not os.path.exists(os.path.join(rename_dir, f"{basename}_{attempts}{ext}")):
                return f"{basename}_{attempts}{ext}"
            attempts += 1
            if attempts > 99999:
                raise Exception(LocalizedText("Unable to find a unique filename: {0}", new_filename))

    def rename_by_func_unique_filename(self, rename_func, filename, failures, count):
        attempts = 0
        increment = 0
        positive = False
        while True:
            attempts += 1
            positive = not positive
            if positive:
                increment += 1
            try:
                new_filename = rename_func(filename, increment=increment, positive=positive)
                count = self.rename_file(filename, new_filename, count, None, failures)
                return count
            except FileExistsError:
                if attempts > 9999:
                    raise

    def find_matches(self, pattern, recursive=False):
        """
        Single pass: find eligible files under self.root matching one mapping search
        pattern (glob string or callable matcher). Chdirs into self.root first since
        eligibility checks and any subsequent rename/move rely on cwd == root.

        This is the sole scanning entry point for a pattern — callers that need to
        both check for matches and act on them (``BatchRenamer.execute``) should call
        this once and reuse the result, rather than scanning twice.
        """
        cwd = os.getcwd()
        if cwd != self.root:
            os.chdir(self.root)

        test_func = None
        if callable(pattern):
            test_func = pattern
            glob_pattern = getattr(pattern, "glob_pattern", None)
            if glob_pattern is not None:
                # The matcher is only wrapping a plain glob (e.g. for exclude_patterns
                # filtering) — reuse that glob string so the scan stays narrow instead
                # of falling all the way back to an unfiltered whole-tree walk.
                glob_exp = FileRenamer.get_glob_pattern(glob_pattern, recursive=recursive)
            else:
                logger.info("reassigning glob expression.")
                glob_exp = FileRenamer.get_glob_pattern(recursive=recursive)
        else:
            glob_exp = FileRenamer.get_glob_pattern(pattern, recursive=recursive)
            # glob.glob's OS-level directory scan can be case-insensitive (e.g.
            # Windows/NTFS), so a plain-string pattern needs a case-sensitive
            # recheck here — otherwise an already-renamed file like "DEFAULT_x.jpg"
            # keeps matching a pattern meant for "default", and gets treated as a
            # fresh rename candidate on every subsequent run.
            test_func = lambda filename: FilenameMappingDefinition._matches_glob_pattern(filename, pattern)

        return [
            filename for filename in glob.glob(glob_exp, recursive=recursive)
            if not self._is_ineligible_file(filename) and (test_func is None or test_func(filename))
        ]

    def scan_mappings(self, mappings, recursive=False):
        """Single pass per pattern: return {pattern: [matched filenames]} under self.root."""
        return {pattern: self.find_matches(pattern, recursive=recursive) for pattern in mappings}

    def rename_by_func(self, glob_exp, rename_base, recursive=False, rename_func=lambda x: x, filenames=None):
        count = 0
        cwd = os.getcwd()
        if cwd != self.root:
            os.chdir(self.root)
        failures = []

        if filenames is None:
            filenames = self.find_matches(glob_exp, recursive=recursive)

        for filename in filenames:
            try:
                new_filename = rename_func(filename)
            except FileNotFoundError:
                # filenames may be a pre-scanned list (BatchRenamer.execute's single
                # upfront scan across every pattern in this batch): if this file
                # somehow still wasn't caught by that scan's cross-pattern dedup
                # (see BatchRenamer._dedupe_cross_pattern_matches) and another
                # pattern already renamed/moved it away, os.stat here (inside
                # rename_func) would otherwise raise and abort the whole action.
                logger.info(_("Skipping {0}: no longer present (likely already renamed earlier in this run)").format(filename))
                continue
            try:
                count = self.rename_file(filename, new_filename, count, None, failures)
            except FileExistsError:
                logger.info(_("Exact time for new filename \"{0}\" matches another file, will try to find a close value.").format(new_filename))
                count = self.rename_by_func_unique_filename(rename_func, filename, failures, count)

    def os_stat_rename_func(self, attr, rename_base):
        def rename_func(filename, increment=0, positive=True):
            basename, extension = os.path.splitext(filename)
            
            # Check if there's already a 17-digit timestamp in the filename
            # Look for pattern: _ followed by exactly 17 digits, then either _ or end of string
            timestamp_match = re.search(FileRenamer.TIMESTAMP_REGEX, basename)
            
            if timestamp_match:
                # Use existing timestamp from filename
                time_str = timestamp_match.group(1)
                # Extract everything after the timestamp (including potential alpha part)
                rest_start = timestamp_match.end()
                rest = basename[rest_start:] if rest_start < len(basename) else ""
            else:
                # Use current behavior with os.stat
                time_str = str(getattr(os.stat(Utils.long_path(filename)), attr)).replace(".", "")
                while len(time_str) < 17:
                    time_str += "0"
                rest = ""
            
            # Apply increment if needed (for collision resolution)
            if increment > 0:
                time = int(time_str)
                if positive:
                    time += increment
                else:
                    time -= increment
                time_str = str(time)
                while len(time_str) < 17:
                    time_str += "0"
            
            if self.preserve_alpha:
                # For files with existing timestamp, preserve everything after it
                if timestamp_match and rest:
                    alpha_part = rest
                else:
                    alpha_part = alpha_basename_part(basename)
                new_filename = rename_base + time_str + alpha_part + extension
            else:
                new_filename = rename_base + time_str + rest + extension

            return new_filename
        return rename_func

    def rename_by_ctime(self, glob_exp, rename_base, recursive=False, filenames=None):
        """
        Rename all files matching given glob expression to rename_base + creation time in ms
        """
        self.rename_by_func(glob_exp, rename_base, recursive=recursive, rename_func=self.os_stat_rename_func("st_ctime", rename_base), filenames=filenames)

    def rename_by_mtime(self, glob_exp, rename_base, recursive=False, filenames=None):
        """
        Rename all files matching given glob expression to rename_base + modification time in ms
        """
        self.rename_by_func(glob_exp, rename_base, recursive=recursive, rename_func=self.os_stat_rename_func("st_mtime", rename_base), filenames=filenames)

    def rename_by_name_hash(self, glob_exp, rename_base, recursive=False, filenames=None):
        """
        Rename all files matching given glob expression to a short name made by
        hashed_name. If that name is taken, " (1)", " (2)" ... is added, the form
        DuplicateRemover treats as the same name.
        """
        if os.getcwd() != self.root:
            os.chdir(self.root)
        if filenames is None:
            filenames = self.find_matches(glob_exp, recursive=recursive)

        count = 0
        failures = []
        taken = set()  # so that a test run, which renames nothing, shows the same names
        for filename in filenames:
            directory, basename = os.path.split(filename)
            new_name = hashed_name(basename, rename_base)
            if new_name == basename:
                continue
            stem, extension = os.path.splitext(new_name)
            index = 0
            while True:
                candidate = f"{stem} ({index}){extension}" if index else new_name
                target = os.path.join(directory, candidate)
                index += 1
                # Checked here because os.rename replaces an existing file on Linux and macOS.
                if os.path.normcase(target) in taken or os.path.lexists(Utils.long_path(target)):
                    continue
                try:
                    count = self.rename_file(filename, candidate, count, None, failures)
                except FileExistsError:
                    continue
                taken.add(os.path.normcase(target))
                break
        if self.log_changes:
            self.print_summary(count, "name hash", glob_exp, rename_base, recursive)
        self.print_failures(failures)

    def move_files(self, glob_exp, target_dir, recursive=False, make_dirs=False, filenames=None):
        """
        Move all files matching given glob expression to target directory
        """
        count = 0
        cwd = os.getcwd()
        if cwd != self.root:
            os.chdir(self.root)
        failures = []

        if filenames is None:
            filenames = self.find_matches(glob_exp, recursive=recursive)

        for filename in filenames:
            if self.root == target_dir and os.path.dirname(filename) == "":
                continue # Implies we are moving a file to the directory it is already in, so skip
            if not make_dirs and ("/" in filename or "\\" in filename):
                new_filename = os.path.basename(filename)
            else:
                new_filename = filename
            try:
                count = self.rename_file(filename, new_filename, count, target_dir, failures)
            except FileExistsError:
                if not self.find_unused_filenames:
                    raise
                new_filename = self.get_unique_filename(target_dir, new_filename)
                count = self.rename_file(filename, new_filename, count, target_dir, failures)

        os.chdir(cwd)
        if self.log_changes:
            self.print_summary(count, "move", glob_exp, target_dir, recursive)
        self.print_failures(failures)

    @staticmethod
    def get_glob_pattern(pattern="", recursive=False):
        if recursive:
            pattern = "**/" + pattern
        pattern += "*"
        return pattern

    def log_pre_change(self, mappings):
        if self.log_changes:
            if self.test:
                logger.info(f"\nTEST Batch rename at {self.root} with mappings: {mappings}")
            else:
                logger.info(f"\nBatch rename at {self.root} with mappings: {mappings}")

    def batch_rename_by_mtime(self, mappings={}, recursive=False, make_dirs=False, scanned=None):
        """
        Provide a dictionary of str mappings between glob expressions and rename bases.

        ``scanned``, if given, is a pre-computed {pattern: [filenames]} from a prior
        ``scan_mappings`` call — pass it through to skip re-scanning per pattern.
        """
        self.log_pre_change(mappings)
        for pattern in mappings:
            filenames = scanned[pattern] if scanned is not None else None
            self.rename_by_mtime(pattern, mappings[pattern], recursive=recursive, filenames=filenames)

    def batch_rename_by_ctime(self, mappings={}, recursive=False, make_dirs=False, scanned=None):
        """
        Provide a dictionary of str mappings between glob expressions and rename bases.

        ``scanned``, if given, is a pre-computed {pattern: [filenames]} from a prior
        ``scan_mappings`` call — pass it through to skip re-scanning per pattern.
        """
        self.log_pre_change(mappings)
        for pattern in mappings:
            filenames = scanned[pattern] if scanned is not None else None
            self.rename_by_ctime(pattern, mappings[pattern], recursive=recursive, filenames=filenames)

    def batch_rename_by_name_hash(self, mappings={}, recursive=False, make_dirs=False, scanned=None):
        """
        Provide a dictionary of str mappings between glob expressions and name prefixes.

        ``scanned``, if given, is a pre-computed {pattern: [filenames]} from a prior
        ``scan_mappings`` call — pass it through to skip re-scanning per pattern.
        """
        self.log_pre_change(mappings)
        for pattern in mappings:
            filenames = scanned[pattern] if scanned is not None else None
            self.rename_by_name_hash(pattern, mappings[pattern], recursive=recursive, filenames=filenames)

    def batch_move_files(self, mappings={}, recursive=False, make_dirs=False, scanned=None):
        """
        Provide a dictionary of str mappings between glob expressions and directory targets.

        ``scanned``, if given, is a pre-computed {pattern: [filenames]} from a prior
        ``scan_mappings`` call — pass it through to skip re-scanning per pattern.
        """
        self.log_pre_change(mappings)
        for pattern in mappings:
            filenames = scanned[pattern] if scanned is not None else None
            self.move_files(pattern, mappings[pattern], recursive=recursive, make_dirs=make_dirs, filenames=filenames)


    def print_summary(self, count, strategy, glob_exp, rename_base, recursive):
        if self.test:
            if count > 0:
                logger.info(_("TEST rename {0} files in {1} by {2}. glob_exp={3}, rename_base={4}, recursive={5}").format(str(count), self.root, strategy, glob_exp, rename_base, recursive))
            else:
                logger.info(_("No files found to rename at {0} for glob_exp={1}, rename_base={2}, recursive={3}").format(self.root, glob_exp, rename_base, recursive))
        elif count > 0:
            logger.info(_("Renamed {0} files in {1} by {2}. glob_exp={3}, rename_base={4}, recursive={5}").format(str(count), self.root, strategy, glob_exp, rename_base, recursive))
        else:
            logger.info(_("No files found to rename at {0} for glob_exp={1}, rename_base={2}, recursive={3}").format(self.root, glob_exp, rename_base, recursive))

    def print_failures(self, failures):
        if len(failures) > 0:
            logger.warning(_("Some renaming operations failed. The following files may still be present:"))
            for filename in failures:
                logger.warning(filename)


def main():
    logger.info("file_renamer [glob_exp] [dirpath] [rename_base] [recursive=f]")
    glob_exp = sys.argv[1] if len(sys.argv) > 1 else "*.*"
    
    if (glob_exp == "-h" or glob_exp == "--help") and len(sys.argv) == 2:
        sys.exit(0)
    
    glob_exp = "*.*" if glob_exp == "" or glob_exp == "*" or glob_exp == ".*" else glob_exp
    wd = sys.argv[2] if len(sys.argv) > 2 else os.getcwd()
    rename_base = sys.argv[3] if len(sys.argv) > 3 else ""
    recursive = sys.argv[4] != "f" and sys.argv[4] != "" if len(sys.argv) > 4 else False
    
    if recursive:
        logger.info("Recursive option set")

    if glob_exp == "*.*":
        confirmed = ask_yes_no(_("Rename all files in {0}? Confirm (y/n): ").format(wd))
    else:
        confirmed = ask_yes_no(_("Rename files according to glob pattern {0} in {1}? Confirm (y/n): ").format(glob_exp, wd))

    if not confirmed:
        logger.info("No action taken.")
        sys.exit(0)

    renamer = FileRenamer(wd)
    renamer.rename_by_ctime(glob_exp, rename_base, recursive)


if __name__ == "__main__":
    if True:
        sys.exit()



