from enum import Enum
import fnmatch
import os
import re
from lib.logger import setup_logger
from lib.translations import LocalizedText

from refacdir import user_search_funcs

# Set up logger for filename operations
logger = setup_logger('filename_ops')

class StringFunction(Enum):
    REP = "rep"
    DIGITS = "digits"
    HEX = "hex"
    ALNUM = "alnum"

    def __call__(self, *args):
        if self == StringFunction.REP:
            return self.rep(*args)
        elif self == StringFunction.DIGITS:
            return self.digits(*args)
        elif self == StringFunction.HEX:
            return self.hex(*args)
        elif self == StringFunction.ALNUM:
            return self.alnum(*args)

    @staticmethod
    def rep(s="", n=1):
        return s * n

    @staticmethod
    def digits(n=1):
        return "[0-9]" * n

    @staticmethod
    def hex(n=1, lower=False, extra_chars=""):
        chars = "0-9a-f" if lower else "0-9A-F"
        return f"[{chars}{extra_chars}]" * n

    @staticmethod
    def alnum(n=1, lower=False, extra_chars=""):
        if lower == True:
            chars = "0-9a-z"
        elif lower == False:
            chars = "0-9A-Z"
        elif lower is None:
            chars = "0-9A-Za-z"
        return f"[{chars}{extra_chars}]" * n


# Inline, no-declaration-required syntax for the StringFunction primitives, e.g.
# "{{digits:4}}" or "{{hex:64}}" or "{{alnum:8:true:_}}" — args map positionally
# onto the underlying function's signature (StringFunction.digits/hex/alnum).
# This exists so a config never has to pre-declare a named filename_mapping_functions
# entry (four_digits, five_digits, six_digits, ...) for every value it needs; the
# value is just written directly in the pattern. Plain names with no ":" (e.g.
# "four_digits") are unaffected and keep resolving via NAMED_FUNCTIONS as before.
_INLINE_STRING_FUNCTION_RE = re.compile(r'^([A-Za-z]+):(.+)$')


def _coerce_inline_arg(token: str):
    stripped = token.strip()
    if stripped.isdigit():
        return int(stripped)
    lowered = stripped.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    if lowered in ("mixed", "any"):
        return None
    return stripped


def _try_inline_string_function(group: str):
    """
    Parse an inline StringFunction call directly from a ``{{...}}`` template
    group (e.g. "digits:4"). Returns the generated glob fragment, or ``None``
    if ``group`` isn't this syntax (falls through to the named-function lookup).
    """
    match = _INLINE_STRING_FUNCTION_RE.match(group.strip())
    if not match:
        return None
    type_token, rest = match.groups()
    try:
        string_function = StringFunction[type_token.strip().upper()]
    except KeyError:
        return None
    args = [_coerce_inline_arg(part) for part in rest.split(":")]
    return string_function(*args)


class StringFunctionCall:
    def __init__(self, name, _function, *args):
        self.name = name
        self._function = _function
        self._args = args[0]
    
    def __call__(self):
        return self._function(*self._args)

    def __str__(self):
        return f"{self.name}({', '.join(map(str, self._args))})"

    def __eq__(self, other: object) -> bool:
        return isinstance(other, StringFunctionCall) and \
               other._function == self._function and \
               other._args == self._args

    def __hash__(self) -> int:
        return hash(str(self))


# OS/browser "duplicate download" naming: "report.pdf" -> "report (1).pdf" -> "report (2).pdf" ...
_PARENTHETICAL_INDEX_RE = re.compile(r'^(?P<stem>.+) \((?P<index>\d+)\)(?P<ext>\.[^./\\]+)?$')


def _strip_parenthetical_index(filepath):
    """Strip a trailing " (N)" duplicate-download index, e.g. "report (2).pdf" -> "report.pdf"."""
    norm = filepath.replace("\\", "/")
    if "/" in norm:
        dirpart, basename = norm.rsplit("/", 1)
        dirpart += "/"
    else:
        dirpart, basename = "", norm
    match = _PARENTHETICAL_INDEX_RE.match(basename)
    if not match:
        return filepath
    return dirpart + match.group("stem") + (match.group("ext") or "")


class FilenameMappingDefinition:
    NAMED_FUNCTIONS = {}
    GENERATED_PATTERNS = {}

    def __init__(self, pattern, function_calls=[]):
        if not pattern or pattern == "":
            raise Exception(LocalizedText("Pattern not provided to FilenameMappingDefinition"))
        self.pattern = pattern
        self.function_calls = function_calls

    def compile(self):
        if "{{" in self.pattern:
            temp = str(self.pattern)
            while "{{" in temp:
                count = 0
                for group in re.findall("{{(.*?)}}", temp):
                    if isinstance(group, tuple):
                        group = group[0]
                    subpattern = self.generate_subpattern(group, count)
                    if callable(subpattern):
                        return subpattern # This should be a function to search for files with more complex logic
                        # TODO replace this with some string identifier in the pattern to avoid regex in this case
                    else:
                        temp = temp.replace(f"{{{{{group}}}}}", subpattern)
                    count += 1
            return temp
        else:
            if len(self.function_calls) > 0:
                logger.warning(f"Functions defined for {self.pattern} but placement not defined.")
            return self.pattern

    def generate_subpattern(self, func_name="", index=0):
        inline_result = _try_inline_string_function(func_name)
        if inline_result is not None:
            return inline_result
        if func_name in FilenameMappingDefinition.NAMED_FUNCTIONS:
            function_call = FilenameMappingDefinition.NAMED_FUNCTIONS[func_name]
        elif len(self.function_calls) > int(index):
            function_call = self.function_calls[int(index)]
        else:
            if not func_name or func_name.strip() == "":
                raise Exception(LocalizedText("Not enough arguments provided to generate subpattern"))
            # Not defined in the config: the user's own file, then the built-ins.
            func = user_search_funcs.find(func_name) or user_search_funcs.builtin(func_name)
            if func is None:
                if user_search_funcs.load_error():
                    message = LocalizedText(
                        "Function {0} not found in config filename_mapping_functions, in {1}, "
                        "or among the built-in search functions (the user file failed to load: {2})",
                        func_name,
                        user_search_funcs.user_file_path(),
                        user_search_funcs.load_error(),
                    )
                else:
                    message = LocalizedText(
                        "Function {0} not found in config filename_mapping_functions, in {1}, "
                        "or among the built-in search functions",
                        func_name,
                        user_search_funcs.user_file_path(),
                    )
                raise Exception(message)
            return func
        return FilenameMappingDefinition.call_from_cache(function_call)

    @staticmethod
    def call_from_cache(function_call):
        if function_call in FilenameMappingDefinition.GENERATED_PATTERNS:
            return FilenameMappingDefinition.GENERATED_PATTERNS[function_call]
        else:
            res = function_call()
            FilenameMappingDefinition.GENERATED_PATTERNS[function_call] = res
            return res

    @staticmethod
    def add_named_function(function_call):
        FilenameMappingDefinition.NAMED_FUNCTIONS[function_call.name] = function_call

    @staticmethod
    def add_named_functions(funcs_list):
        if type(funcs_list) == list:
            for func in funcs_list:
                function_call = StringFunctionCall(
                    func["name"],
                    StringFunction[func["type"]],
                    func["args"],
                )
                FilenameMappingDefinition.add_named_function(function_call=function_call)

    @staticmethod
    def reset_registration_state():
        """Clear named functions and compiled-pattern memoization (e.g. before a fresh batch run)."""
        FilenameMappingDefinition.NAMED_FUNCTIONS.clear()
        FilenameMappingDefinition.GENERATED_PATTERNS.clear()

    @staticmethod
    def compiled(pattern, funcs=[]):
        definition = FilenameMappingDefinition(pattern, funcs)
        return definition.compile()

    @staticmethod
    def _normalize_pattern_list(patterns):
        if patterns is None:
            return []
        if isinstance(patterns, str):
            return [patterns]
        if isinstance(patterns, list):
            return patterns
        raise Exception(LocalizedText("Invalid pattern list type {0} ({1})", type(patterns), patterns))

    @staticmethod
    def _compile_pattern(pattern, funcs):
        if callable(pattern):
            return pattern
        return FilenameMappingDefinition.compiled(pattern, funcs)

    @staticmethod
    def _matches_glob_pattern(filepath, pattern, prefix_match=True):
        """Match a path using glob rules.

        When ``prefix_match`` is True (include patterns), mirror ``FileRenamer.get_glob_pattern``
        by also accepting a trailing ``*``. Excludes use exact glob matching only.
        """
        norm = filepath.replace("\\", "/")
        basename = os.path.basename(norm)
        candidates = (basename, norm)
        patterns = [pattern]
        if prefix_match and pattern and not pattern.endswith("*"):
            patterns.append(pattern + "*")
        for path in candidates:
            for pat in patterns:
                if fnmatch.fnmatchcase(path, pat):
                    return True
        return False

    @staticmethod
    def _describe_pattern(compiled):
        """
        Human-readable form of a compiled pattern/matcher, for logging (e.g. the
        "With mapping patterns: ..." batch-run summary). A plain glob string is
        already readable as-is; a wrapper matcher (chaining, excludes, ...) carries
        its own ``pattern_description`` describing what it wraps, so that shows
        instead of the default ``<function ... at 0x...>`` repr. A bare custom
        matcher function (no wrapper) falls back to its qualified name.
        """
        if not callable(compiled):
            return compiled
        description = getattr(compiled, "pattern_description", None)
        if description is not None:
            return description
        return getattr(compiled, "__qualname__", repr(compiled))

    @staticmethod
    def _wrap_with_parenthetical_chaining(include_compiled, chain_parenthetical_indices):
        """
        If enabled, also match a file when its OS/browser duplicate-download index
        is stripped and the result matches — e.g. a pattern matching "report.pdf"
        then also matches "report (1).pdf", "report (2).pdf", etc.
        """
        if not chain_parenthetical_indices:
            return include_compiled

        if callable(include_compiled):
            def base_match(path):
                return include_compiled(path)
        else:
            include_str = include_compiled

            def base_match(path):
                return FilenameMappingDefinition._matches_glob_pattern(path, include_str)

        def matcher(path):
            if base_match(path):
                return True
            stripped = _strip_parenthetical_index(path)
            return stripped != path and base_match(stripped)

        # A parenthetical-indexed duplicate ("report (1).pdf") won't match a glob
        # built from the base pattern ("report.pdf*"), so this matcher must see
        # every candidate file — no glob_pattern to narrow find_matches's scan with.
        matcher.glob_pattern = None
        matcher.pattern_description = (
            f"chain_parenthetical_indices({FilenameMappingDefinition._describe_pattern(include_compiled)})"
        )
        return matcher

    @staticmethod
    def _wrap_with_exclude_patterns(include_compiled, exclude_patterns, funcs):
        excludes = FilenameMappingDefinition._normalize_pattern_list(exclude_patterns)
        if not excludes:
            return include_compiled

        exclude_compiled = [
            FilenameMappingDefinition._compile_pattern(ex, funcs) for ex in excludes
        ]

        if callable(include_compiled):
            def include_match(path):
                return include_compiled(path)
            # Forward whatever the wrapped-in matcher already knows: a plain glob
            # string if it's just carrying an unwrapped include pattern (e.g. from
            # a skipped parenthetical-chaining wrap), or None if it's a genuinely
            # arbitrary matcher (custom search func, or chaining) with no glob to
            # narrow a scan with.
            glob_pattern = getattr(include_compiled, "glob_pattern", None)
        else:
            include_str = include_compiled

            def include_match(path):
                return FilenameMappingDefinition._matches_glob_pattern(path, include_str)
            glob_pattern = include_str

        def is_excluded(path):
            for ex in exclude_compiled:
                if callable(ex):
                    if ex(path):
                        return True
                elif FilenameMappingDefinition._matches_glob_pattern(path, ex, prefix_match=False):
                    return True
            return False

        def matcher(path):
            # Exclude patterns are cheap glob checks in the common case; run them
            # first so the (possibly expensive, e.g. is_id) include check is
            # skipped entirely for files that are already excluded.
            if is_excluded(path):
                return False
            return include_match(path)

        # Excluding some files doesn't widen the set of *names* that can match —
        # the include side is still bound by glob_pattern, so find_matches can use
        # it for the OS-level scan and let this matcher do the final include/exclude test.
        matcher.glob_pattern = glob_pattern
        excludes_desc = ", ".join(FilenameMappingDefinition._describe_pattern(ex) for ex in exclude_compiled)
        matcher.pattern_description = (
            f"{FilenameMappingDefinition._describe_pattern(include_compiled)} excluding [{excludes_desc}]"
        )
        return matcher

    @staticmethod
    def _normalize_search_pattern_entry(entry, default_chain_parenthetical_indices):
        """
        A ``search_patterns`` list entry is normally a plain pattern (str or callable),
        which uses the mapping's ``chain_parenthetical_indices`` default. It may also be
        a dict — ``{"pattern": ..., "chain_parenthetical_indices": ...}`` — to override
        that default for just this one pattern within a multi-pattern mapping.
        """
        if isinstance(entry, dict):
            if "pattern" not in entry:
                raise Exception(LocalizedText("search_patterns dict entry missing required 'pattern' key: {0}", entry))
            return (
                entry["pattern"],
                entry.get("chain_parenthetical_indices", default_chain_parenthetical_indices),
            )
        return entry, default_chain_parenthetical_indices

    @staticmethod
    def _derive_rename_tag(pattern):
        """
        Auto-derive a rename_tag from a single search pattern when a mapping
        omits rename_tag: strip any "*" and append "_", e.g. "maxresdefault"
        -> "maxresdefault_", "0[0-9][0-9]_*" -> "0[0-9][0-9]_". A trailing
        ".*" (used to anchor a literal to a whole basename, e.g. "imgproxy.*")
        is stripped as a unit rather than leaving a stray "." behind, so it
        still derives "imgproxy_".

        Only a plain literal string pattern has a literal to derive from — a
        custom matcher function (passed directly, or via a "{{...}}" template
        reference) does not, so those require an explicit rename_tag.
        """
        if not isinstance(pattern, str) or "{{" in pattern:
            raise Exception(
                LocalizedText(
                    "rename_tag is required when a search pattern is not a plain "
                    "literal string (got {0!r}); auto-derivation only works "
                    "for literal patterns.",
                    pattern,
                )
            )
        tag_source = pattern[:-2] if pattern.endswith(".*") else pattern
        return tag_source.replace("*", "") + "_"

    @staticmethod
    def construct_mappings(mappings_list, tag_optional=False):
        """
        Build the {compiled_pattern: rename_tag} dict used by RENAMER and
        DIRECTORY_FLATTENER actions, from a list of mapping-rule dicts.

        Each rule dict:
          - ``search_patterns`` (required): a glob-style pattern, a single
            custom matcher function reference (see below), or a list of
            either/dict-entries. Glob rules follow FileRenamer's semantics —
            a pattern like "foo" matches any filename starting with "foo" (a
            trailing "*" is implied).
          - ``rename_tag``: the string prefix/target the renamer function
            uses (e.g. combined with a timestamp for rename_by_ctime, or
            used as the move-to directory for move_files). May be omitted
            (or left blank) when every one of this mapping's search_patterns
            is a plain literal string — the tag is then auto-derived per
            pattern as that pattern with any "*" removed, plus a trailing
            "_" (e.g. "maxresdefault" -> "maxresdefault_"). This only works
            for a literal string; a custom matcher function or a "{{...}}"
            templated pattern has no literal text to derive a tag from, so
            those raise if rename_tag is omitted. With the function
            rename_by_name_hash the tag is always optional: if given, it is
            put in front of the new name, and none is derived.
          - ``exclude_patterns`` (optional): same pattern syntax as
            search_patterns; files matching any exclude pattern are never
            selected — checked BEFORE the (possibly expensive) include
            pattern, so an excluded file never triggers a costly custom
            matcher.
          - ``chain_parenthetical_indices`` (optional, default False): when
            true, a pattern matching "report.pdf" also matches OS/browser
            duplicate-download copies of it — "report (1).pdf",
            "report (2).pdf", etc. — with no separate pattern needed. When
            ``search_patterns`` is a list, this can be overridden per-entry
            with a dict entry ``{"pattern": "...", "chain_parenthetical_indices": true}``
            instead of a plain string/callable.
          - ``funcs`` (optional, advanced/rare): positional function-call
            args for an UNNAMED "{{}}" placeholder in the pattern, resolved
            by position rather than by name.

        Pattern templating — a pattern string may contain "{{...}}"
        placeholders:
          - A NAMED reference to an entry declared in the config's top-level
            ``filename_mapping_functions`` list (each entry:
            ``{"name": ..., "type": one of REP/DIGITS/HEX/ALNUM, "args": [...]}``),
            e.g. "{{four_digits}}".
          - An INLINE call needing no prior declaration —
            "{{type:arg1:arg2:...}}" where type is rep/digits/hex/alnum
            (case-insensitive) and args map positionally onto that
            primitive's signature:
              - "{{digits:4}}" -> four digits, e.g. matches "1234"
              - "{{hex:64}}" -> 64 uppercase hex chars (add ":true" for lowercase)
              - "{{alnum:8:true:_}}" -> 8 lowercase alphanumeric chars plus "_"
            Args are parsed as int when numeric, bool for "true"/"false",
            None for "mixed"/"any" (alnum's mixed-case option), else a
            literal string.
          - A reference to a Python function by name, when not found as a
            named function above: first the user's own
            ``custom_file_name_search_funcs.py`` in their configs folder, then
            the built-ins "{{is_id_filename}}", "{{is_id}}",
            "{{is_short_integer_filename}}", "{{is_short_alpha_filename}}",
            "{{is_long_path}}" (full path over the Windows limit),
            "{{any_file}}", "{{random_selection}}". These are matcher FUNCTIONS, not string
            templates: use one as the entire search_patterns value (or one
            list entry), not embedded inside a larger pattern string.

        Raises if a pattern's type is anything other than str, callable, or a
        list of str/callable/dict-entries.
        """
        mappings = {}
        for mapping in mappings_list:
            search_pattern = mapping["search_patterns"]
            funcs = mapping["funcs"] if "funcs" in mapping else []
            rename_tag = mapping.get("rename_tag") or ""
            exclude_patterns = mapping.get("exclude_patterns")
            default_chain = mapping.get("chain_parenthetical_indices", False)

            def add_key(pattern, chain_parenthetical_indices):
                compiled = FilenameMappingDefinition._compile_pattern(pattern, funcs)
                compiled = FilenameMappingDefinition._wrap_with_parenthetical_chaining(
                    compiled, chain_parenthetical_indices
                )
                key = FilenameMappingDefinition._wrap_with_exclude_patterns(
                    compiled, exclude_patterns, funcs
                )
                if rename_tag or tag_optional:
                    mappings[key] = rename_tag
                else:
                    mappings[key] = FilenameMappingDefinition._derive_rename_tag(pattern)

            if isinstance(search_pattern, str) or callable(search_pattern):
                add_key(search_pattern, default_chain)
            elif isinstance(search_pattern, list):
                for entry in search_pattern:
                    pattern, chain = FilenameMappingDefinition._normalize_search_pattern_entry(
                        entry, default_chain
                    )
                    add_key(pattern, chain)
            else:
                raise Exception(LocalizedText("Invalid search pattern type {0}", type(search_pattern)))
        return mappings

class FiletypesDefinition:
    NAMED_DEFINITIONS = {}

    def __init__(self, name, extensions_list=[]):
        self.name = name
        self._filetypes = []

        for extension in extensions_list:
            if not isinstance(extension, str):
                raise Exception(LocalizedText("Invalid filetype definition, expected type string, got: {0}", type(extension)))
            extension = extension.strip()
            if len(extension) == 0 or extension[0]!= ".":
                raise Exception(LocalizedText("Invalid filetype definition, expected a valid extension, got {0}", extension))
            self._filetypes.append(extension)

    @staticmethod
    def add_named_definition(definition):
        FiletypesDefinition.NAMED_DEFINITIONS[definition.name] = definition

    @staticmethod
    def add_named_definitions(definitions_list):
        if type(definitions_list) == list:
            for defn in definitions_list:
                definition = FiletypesDefinition(
                    defn["name"],
                    extensions_list=defn["extensions"],
                )
                FiletypesDefinition.add_named_definition(definition=definition)

    @staticmethod
    def reset_registration_state():
        """Clear named filetype definitions (e.g. before a fresh batch run)."""
        FiletypesDefinition.NAMED_DEFINITIONS.clear()

    @staticmethod
    def compile(name_string):
        if "{{" in name_string:
            for group in re.findall("{{(.*?)}}", name_string):
                if isinstance(group, tuple):
                    group = group[0]
                return FiletypesDefinition.NAMED_DEFINITIONS[group]
            raise KeyError(name_string)
        else:
            return FiletypesDefinition.NAMED_DEFINITIONS[name_string]

    @staticmethod
    def get_definitions(definitions_obj):
        """
        Resolve a ``file_types`` field (used by BACKUP mappings and
        DIRECTORY_OBSERVER) to a list of extensions.

        Accepts:
          - A literal list of extensions, each starting with ".":
            ``[".png", ".jpg"]``
          - A named reference to an entry declared in the config's top-level
            ``filetype_definitions`` list (each entry:
            ``{"name": ..., "extensions": [...]}``), given either as
            ``"{{name}}"`` or the bare name string.

        Raises if a named reference doesn't match any declared definition, or
        if ``definitions_obj`` is neither a list nor a string.
        """
        if isinstance(definitions_obj, list):
            return FiletypesDefinition(str(definitions_obj), extensions_list=definitions_obj)._filetypes
        elif isinstance(definitions_obj, str):
            try:
                return FiletypesDefinition.compile(definitions_obj)._filetypes
            except KeyError as e:
                raise Exception(LocalizedText("Invalid filetypes definition name: {0}", e))
        else:
            raise Exception(LocalizedText("Invalid filetype definition type: {0} ({1})", type(definitions_obj), definitions_obj))
