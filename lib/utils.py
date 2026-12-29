import asyncio
import datetime
import functools
import os
import re
import shutil
import sys

import yaml
import threading
from lib.logger import setup_logger

# Set up logger for utils
logger = setup_logger('utils')

if sys.platform == "win32":
    import win32file
    import pywintypes
else:
    pass # TODO

class MissingDirectoryError(Exception):
    """A directory an action's config refers to does not exist.

    Constructors raise it for an otherwise well-formed config, so that a draft
    naming a directory still to be created gets a warning, not a rejection.
    """


# Longest path Windows accepts by default: MAX_PATH (260) less the terminating null.
WINDOWS_MAX_PATH_LENGTH = 259


class Utils:
    @staticmethod
    def extract_substring(text, pattern):
        result = re.search(pattern, text)    
        if result:
            return result.group()
        return ""

    @staticmethod
    def start_thread(callable, use_asyncio=True, args=None):
        if use_asyncio:
            def asyncio_wrapper():
                result = callable()
                if result is not None:
                    if asyncio.iscoroutine(result):
                        asyncio.run(result)
                    else:
                        print(f"ERROR: Asyncio wrapper called with non-coroutine type: {type(result)} ({result})")

            target_func = asyncio_wrapper
        else:
            target_func = callable

        if args:
            thread = threading.Thread(target=target_func, args=args)
        else:
            thread = threading.Thread(target=target_func)

        thread.daemon = True  # Daemon threads exit when the main process does
        thread.start()

    @staticmethod
    def periodic(run_obj, sleep_attr="", run_attr=None):
        def scheduler(fcn):
            @functools.wraps(fcn)
            async def wrapper(*args, **kwargs):
                while True:
                    asyncio.create_task(fcn(*args, **kwargs))
                    period = int(run_obj) if isinstance(run_obj, int) else getattr(run_obj, sleep_attr)
                    await asyncio.sleep(period)
                    if run_obj and run_attr and not getattr(run_obj, run_attr):
                        logger.info(f"Ending periodic task: {run_obj.__name__}.{run_attr} = False")
                        break
            return wrapper
        return scheduler

    @staticmethod
    def fix_path(path):
        path = path.replace("{{USER_HOME}}", os.path.expanduser("~"))
        if sys.platform=="win32":
            path = path.replace("/", "\\")
        else:
            path = path.replace("\\", "/")
        return os.path.normpath(path)

    @staticmethod
    def path_length(path):
        """Length of path in UTF-16 units, which is how Windows counts it."""
        return len(path.encode("utf-16-le", "surrogatepass")) // 2

    @staticmethod
    def extended_length_path(abs_path):
        r"""An absolute, normalized Windows path with the \\?\ prefix that lifts the length limit."""
        if abs_path.startswith(("\\\\?\\", "\\\\.\\")):
            return abs_path
        if abs_path.startswith("\\\\"):
            return "\\\\?\\UNC\\" + abs_path[2:]
        return "\\\\?\\" + abs_path

    @staticmethod
    def long_path(path):
        """path in a form that file system calls accept even if it is over the
        Windows length limit. Returned unchanged when within the limit, and on
        other systems. A relative path is resolved against the cwd."""
        if sys.platform != "win32":
            return path
        abs_path = os.path.abspath(path)
        if Utils.path_length(abs_path) <= WINDOWS_MAX_PATH_LENGTH:
            return path
        return Utils.extended_length_path(abs_path)

    @staticmethod
    def string_distance(s, t):
        # create two work vectors of integer distances
        v0 = [0] * (len(t) + 1)
        v1 = [0] * (len(t) + 1)

        # initialize v0 (the previous row of distances)
        # this row is A[0][i]: edit distance from an empty s to t;
        # that distance is the number of characters to append to  s to make t.
        for i in range(len(t) + 1):
            v0[i] = i

        for i in range(len(s)):
            # calculate v1 (current row distances) from the previous row v0

            # first element of v1 is A[i + 1][0]
            # edit distance is delete (i + 1) chars from s to match empty t
            v1[0] = i + 1

            for j in range(len(t)):
                # calculating costs for A[i + 1][j + 1]
                deletion_cost = v0[j + 1] + 1
                insertion_cost = v1[j] + 1
                substitution_cost = v0[j] if s[i] == t[j] else v0[j] + 1

                v1[j + 1] = min(deletion_cost, insertion_cost, substitution_cost)
            # copy v1 (current row) to v0 (previous row) for next iteration
            v0,v1 = v1,v0
        # after the last swap, the results of v1 are now in v0
        return v0[len(t)]

    @staticmethod
    def identify_string_differences(s, t, unicode_escape=False):
        len_s = len(s)
        len_t = len(t)
        if len_s == 0:
            if len_s == 0:
                return None
            return f"EXPECTED:\n[{s}]\nACTUAL:\n[]"
        elif len_t == 0:
            return f"EXPECTED:\n[]\nACTUAL:\n[{t}]"
        out_s = ""
        out_t = ""
        max_len = max(len_s, len_t)
        has_found_one_difference = False
        has_found_difference = False
        to_close_s = False
        to_close_t = False
        for i in range(max_len):
            c_s = None
            c_t = None
            if i < len_s:
                c_s = s[i]
            if i < len_t:
                c_t = t[i]
            if c_s is not None and c_t is not None:
                if c_s == c_t:
                    if has_found_difference:
                        has_found_difference = False
                        out_s += "]"
                        out_t += "]"
                    out_s += c_s
                    out_t += c_t
                else:
                    if not has_found_difference:
                        has_found_difference = True
                        has_found_one_difference = True
                        out_s += "["
                        out_t += "["
                    if unicode_escape:
                        out_s += repr(c_s)
                        out_t += repr(c_t)
                    else:
                        out_s += c_s
                        out_t += c_t
            elif c_s is not None:
                if not has_found_difference:
                    has_found_difference = True
                    has_found_one_difference = True
                    to_close_s = True
                    out_s += "["
                if unicode_escape:
                    out_s += repr(c_s)
                else:
                    out_s += c_s
            elif c_t is not None:
                if not has_found_difference:
                    has_found_difference = True
                    has_found_one_difference = True
                    to_close_t = True
                    out_t += "["
                if unicode_escape:
                    out_t += repr(c_t)
                else:
                    out_t += c_t

        if not has_found_one_difference:
            logger.debug("No differences were found between the two strings!")
            return None

        if to_close_s:
            out_s += "]"
        if to_close_t:
            out_t += "]"

        return f"EXPECTED:\n{out_s}\nACTUAL:\n{out_t}"

    @staticmethod
    def longest_common_substring(str1, str2):
        m = [[0] * (1 + len(str2)) for _ in range(1 + len(str1))]
        longest, x_longest = 0, 0
        for x in range(1, 1 + len(str1)):
            for y in range(1, 1 + len(str2)):
                if str1[x - 1] == str2[y - 1]:
                    m[x][y] = m[x - 1][y - 1] + 1
                    if m[x][y] > longest:
                        longest = m[x][y]
                        x_longest = x
                else:
                    m[x][y] = 0
        return str1[x_longest - longest: x_longest]

    @staticmethod
    def shared_elements(list1, list2):
       return any(item in list1 for item in list2)

    @staticmethod
    def subtract_list(original, subtracted):
        return list(set(original) - set(subtracted))

    @staticmethod
    def get_list_from_string(s, sep=","):
        if s is None or s.strip() == "":
            return []
        return [x.strip() for x in s.split(sep)]

    @staticmethod
    def parse_yamlish_list(raw):
        """
        Parse ``raw`` into ``list[str]`` when the input may be YAML-flavored or inconsistent:

        A Python ``list`` is returned stripped element-wise. A string may be a YAML snippet
        (parsed when valid), multiline ``- item`` lines, comma-separated tokens, or a
        single-line fragment such as ``- a - b`` produced when a YAML list was shown in a
        one-line field.

        Non-string, non-list inputs yield ``[]``.
        """
        if raw is None:
            return []
        if isinstance(raw, list):
            return [str(x).strip() for x in raw if str(x).strip()]
        if not isinstance(raw, str):
            return []
        s = raw.strip()
        if not s:
            return []
        try:
            parsed = yaml.safe_load(s)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except Exception:
            pass
        lines_out = []
        for line in s.splitlines():
            line = line.strip()
            if not line:
                continue
            if line.startswith("- "):
                lines_out.append(line[2:].strip())
            elif line.startswith("-"):
                rest = line[1:].strip()
                if rest:
                    lines_out.append(rest)
        if lines_out:
            return [x for x in lines_out if x]
        inner = s
        if inner.startswith("- "):
            inner = inner[2:].strip()
        elif inner.startswith("-"):
            inner = inner[1:].lstrip()
        if " - " in s:
            parts = re.split(r"\s+-\s+", inner)
            parts = [p.strip() for p in parts if p.strip()]
            if parts:
                return parts
        return Utils.get_list_from_string(s)

    @staticmethod
    def get_from_dict(d, key, default_value=None):
        try:
            return d[key]
        except KeyError:
            return default_value

    @staticmethod
    def change_fileinfo_times(path, creation_datetime, modification_datetime=None):
        if modification_datetime is None:
            modification_datetime = creation_datetime
        if not isinstance(creation_datetime, datetime.datetime):
            raise Exception(f"Invalid creation time: must be datetime object, got object of type {type(creation_datetime)}")
        if not isinstance(modification_datetime, datetime.datetime):
            raise Exception(f"Invalid creation time: must be datetime object, got object of type {type(modification_datetime)}")

        # Unfortunately the os module doesn't update the creation time, only the modification time, but both are required for the call here
        os.utime(path, (creation_datetime.timestamp(), modification_datetime.timestamp()))

        # path: your file path
        # ctime: Unix timestamp

        # open file and get the handle of file
        # API: http://timgolden.me.uk/pywin32-docs/win32file__CreateFile_meth.html
        handle = win32file.CreateFile(
            path,                          # file path
            win32file.GENERIC_WRITE,       # must opened with GENERIC_WRITE access
            0,
            None,
            win32file.OPEN_EXISTING,
            0,
            0
        )

        # create a PyTime object
        # API: http://timgolden.me.uk/pywin32-docs/pywintypes__Time_meth.html
        PyTime = pywintypes.Time(creation_datetime.timestamp())

        # reset the create time of file
        # API: http://timgolden.me.uk/pywin32-docs/win32file__SetFileTime_meth.html
        win32file.SetFileTime(
            handle,
            PyTime
        )

    @staticmethod
    def move(source_path, target_path):
        stat_obj = os.stat(source_path)
        creation_datetime = datetime.datetime.fromtimestamp(stat_obj.st_ctime)
        modification_datetime = datetime.datetime.fromtimestamp(stat_obj.st_mtime)
        shutil.move(source_path, target_path)
        if sys.platform == "win32":
            Utils.change_fileinfo_times(target_path, creation_datetime, modification_datetime)
        else:
            pass # TODO

    @staticmethod
    def copy(source_path, target_path):
        stat_obj = os.stat(source_path)
        creation_datetime = datetime.datetime.fromtimestamp(stat_obj.st_ctime)
        modification_datetime = datetime.datetime.fromtimestamp(stat_obj.st_mtime)
        shutil.copy2(source_path, target_path)
        if sys.platform == "win32":
            Utils.change_fileinfo_times(target_path, creation_datetime, modification_datetime)
        else:
            pass # TODO

    @staticmethod
    def get_default_user_language():
        if sys.platform == 'win32':
            import ctypes
            import locale
            windll = ctypes.windll.kernel32
            windll.GetUserDefaultUILanguage()
            _locale = locale.windows_locale[windll.GetUserDefaultUILanguage()]
            if _locale is not None and "_" in _locale:
                return _locale[:_locale.index("_")]
        # TODO support finding default languages on other platforms
        return 'en'

    @staticmethod
    def stringify_list(l, one_line=False, do_print=True):
        s = "["
        for item in l:
            if not one_line: s += "\n    "
            s += f"{item}, "
        if len(l) > 0:
            s = s[:-2]
            if not one_line: s += "\n"
        s += "]"
        if do_print: print(s)
        return s

    @staticmethod
    def stringify_dict(d, one_line=False, do_print=True):
        s = "{"
        for key, value in d.items():
            if not one_line: s += "\n    "
            # A callable dict key (e.g. a compiled filename-mapping matcher) may
            # carry a "pattern_description" attribute describing what it wraps,
            # so that shows here instead of the default <function ... at 0x...> repr.
            key_repr = getattr(key, "pattern_description", key)
            s += f"{key_repr} : {value}, "
        if len(d) > 0:
            s = s[:-2]
            if not one_line: s += "\n"
        s += "]"
        if do_print: print(s)
        return s

    @staticmethod
    def isdir_with_retry(path, max_retries=3, retry_delay=1.0, wake_drive=True):
        """
        Check if a path is a directory, with retry logic for sleeping external drives.
        
        On Windows, external drives may be in a sleep/standby state and report paths
        as invalid before they have time to spin up. This function retries the check
        with delays to allow the drive to wake.
        
        Args:
            path: The path to check
            max_retries: Maximum number of retry attempts (default: 3)
            retry_delay: Seconds to wait between retries (default: 1.0)
            wake_drive: If True, attempt to wake the drive by accessing its root first
            
        Returns:
            bool: True if the path is a valid directory, False otherwise
        """
        import time
        external_drive_root = Utils._get_external_drive_root(path)
        drive_root = external_drive_root if wake_drive else None
        retries = max_retries if external_drive_root else 0

        for attempt in range(retries + 1):
            # On first attempt, probe external drive root to help wake sleeping drives.
            if wake_drive and drive_root and attempt == 0:
                try:
                    os.path.exists(drive_root)
                except OSError:
                    pass  # Drive may not be accessible yet
            
            if os.path.isdir(path):
                return True
            
            if attempt < retries:
                logger.debug(f"Directory check failed for '{path}', retrying in {retry_delay}s (attempt {attempt + 1}/{retries})")
                time.sleep(retry_delay)
        
        return False

    @staticmethod
    def isfile_with_retry(path, max_retries=3, retry_delay=1.0, wake_drive=True):
        """
        Check if a path is a file, with retry logic for sleeping external drives.
        
        On Windows, external drives may be in a sleep/standby state and report paths
        as invalid before they have time to spin up. This function retries the check
        with delays to allow the drive to wake.
        
        Args:
            path: The path to check
            max_retries: Maximum number of retry attempts (default: 3)
            retry_delay: Seconds to wait between retries (default: 1.0)
            wake_drive: If True, attempt to wake the drive by accessing its root first
            
        Returns:
            bool: True if the path is a valid file, False otherwise
        """
        import time
        external_drive_root = Utils._get_external_drive_root(path)
        drive_root = external_drive_root if wake_drive else None
        retries = max_retries if external_drive_root else 0

        for attempt in range(retries + 1):
            if wake_drive and drive_root and attempt == 0:
                try:
                    os.path.exists(drive_root)
                except OSError:
                    pass
            
            if os.path.isfile(path):
                return True
            
            if attempt < retries:
                logger.debug(f"File check failed for '{path}', retrying in {retry_delay}s (attempt {attempt + 1}/{retries})")
                time.sleep(retry_delay)
        
        return False

    @staticmethod
    def user_data_dir():
        """
        Per-user directory for durable application data, by platform.

        Windows:
            %LOCALAPPDATA%
        macOS:
            ~/Library/Application Support
        Other:
            $XDG_DATA_HOME, else ~/.local/share

        The *data* location, not the cache one: XDG defines the cache directory
        as non-essential (regenerable) data, which is wrong for anything that
        cannot be reproduced, such as the encryptor's key store.

        Returns the base directory only -- callers append their own namespace.
        """
        if sys.platform == "win32":
            base = os.environ.get("LOCALAPPDATA")
            if not base:
                base = os.path.join(os.path.expanduser("~"), "AppData", "Local")
            return base
        if sys.platform == "darwin":
            return os.path.join(os.path.expanduser("~"), "Library", "Application Support")
        xdg = os.environ.get("XDG_DATA_HOME")
        if xdg:
            return xdg
        return os.path.join(os.path.expanduser("~"), ".local", "share")

    @staticmethod
    def available_external_drives():
        """
        Writable mount points on a drive other than the system one.

        The inverse of :meth:`_get_external_drive_root`, which answers whether a
        given path is external; this answers which external paths exist. They
        share the platform conventions below, so the two are kept together --
        a drive letter or mount root recognised by one must be recognised by
        the other.

        Unwritable mounts are dropped: they are no use as a destination.
        """
        candidates = []
        if sys.platform == "win32":
            # Matches _get_external_drive_root's "E: and above" rule.
            for letter in "EFGHIJKLMNOPQRSTUVWXYZ":
                root = f"{letter}:\\"
                if os.path.isdir(root):
                    candidates.append(root)
        else:
            for root in ("/Volumes", "/media", "/run/media", "/mnt"):
                user = os.environ.get("USER") or ""
                bases = [os.path.join(root, user), root] if user else [root]
                for base in bases:
                    try:
                        entries = sorted(os.listdir(base))
                    except OSError:
                        continue
                    candidates.extend(
                        os.path.join(base, entry) for entry in entries
                        if os.path.isdir(os.path.join(base, entry))
                    )
                    break  # prefer the per-user directory when it exists
        return [path for path in candidates if os.access(path, os.W_OK)]

    @staticmethod
    def _get_external_drive_root(path):
        """
        Return an external/removable drive root for path, or None if not external.

        Windows:
            Treat drive letters E: and above as external/removable.
        Non-Windows:
            Best-effort check for common removable-media mount roots.
        """
        if not path:
            return None

        normalized = os.path.normpath(os.path.abspath(path))

        if sys.platform == "win32":
            drive = os.path.splitdrive(normalized)[0]  # e.g. "E:"
            if len(drive) == 2 and drive[1] == ":" and drive[0].isalpha():
                if drive[0].upper() >= "E":
                    return drive + os.sep
            return None

        # Common removable mount roots on macOS/Linux
        removable_roots = (
            "/Volumes",
            "/media",
            "/run/media",
            "/mnt",
        )
        for root in removable_roots:
            root_norm = os.path.normpath(root)
            if normalized == root_norm or normalized.startswith(root_norm + os.sep):
                return root_norm + os.sep

        return None

