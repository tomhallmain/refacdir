"""
Match/affected-file preview for a validated LLM-drafted action dict.

Builds the SAME object ``validate_action`` would construct — via
the shared ``construct_for_action_type`` — then reads whatever each action
type's own read-only scan mechanism already collects:

- RENAMER, DIRECTORY_FLATTENER: ``BatchRenamer.scan()``.
- DUPLICATE_REMOVER: ``find_duplicates()`` + ``build_review_payload()``.
- DIRECTORY_OBSERVER: ``observe()`` (this action type is inherently read-only
  — there's no distinct "preview" vs. "real run" for it).
- NAMED_SUBDIR_COLLECTOR: ``preview()`` (wraps its existing ``_collect_work``
  scan).
- ARCHIVE_EXTRACTOR: ``preview()`` (wraps its ``_plan`` scan; reads archive
  directories only, never extracts).
- BACKUP: ``setup()`` + ``BackupMapping.preview_changes()``.
- TRASH_REMOVER: ``preview()`` (the same removal plan ``run()`` uses, plus a
  read-only system trash summary when ``empty_system_trash`` is set).

Nothing here executes or mutates, regardless of the draft's own
``test``/``skip_confirm`` value — every path below only calls a read-only
scan/observe/find_duplicates method, never ``run()``/``backup()``/``execute()``.
Callers should still run a draft through ``refacdir.llm.safety.apply_safety_defaults``
before this (or before saving it anywhere) — that's a separate, independent
safety net, not something this module depends on.
"""

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional

from refacdir.batch import ActionType
from refacdir.llm.validation import construct_for_action_type, require_supported
from refacdir.trash_remover import format_size
from refacdir.utils.translations import _, as_localized_text


@dataclass
class PreviewResult:
    """Best-effort match/affected-file preview for one action dict."""
    action_type: ActionType
    available: bool
    summary: str = ""
    reason: str = ""
    details: Dict[str, Any] = field(default_factory=dict)


def _preview_batch_renamer(action_type: ActionType, renamer) -> PreviewResult:
    scanned_by_location = renamer.scan()
    details = {}
    total = 0
    for location, per_pattern in scanned_by_location.items():
        rules = []
        for pattern, files in per_pattern.items():
            rules.append({"rename_tag": renamer.mappings.get(pattern, ""), "matched_files": files})
            total += len(files)
        details[str(location)] = rules
    summary = _("{0} file(s) matched across {1} location(s).").format(
        total, len(scanned_by_location)
    )
    return PreviewResult(action_type=action_type, available=True, summary=summary, details=details)


def _preview_backup(
    action_type: ActionType, backup_manager, progress: Optional[Callable[[str], None]] = None
) -> PreviewResult:
    details = {}
    total_add_or_update = 0
    total_remove_stale = 0
    total_remove_source = 0
    for mapping in backup_manager.backup_mappings:
        if not mapping.will_run:
            continue
        report = None
        if progress is not None:
            def report(_fraction, message, name=mapping.name):
                progress(f"{name}: {message}")
        mapping.setup(
            overwrite=backup_manager.overwrite, warn_duplicates=backup_manager.warn_duplicates, progress=report
        )
        changes = mapping.preview_changes()
        details[mapping.name] = changes
        total_add_or_update += len(changes["to_add_or_update"])
        total_remove_stale += len(changes["to_remove_stale"])
        total_remove_source += len(changes["to_remove_from_source"])
    summary = _("{0} file(s) would be added/updated.").format(total_add_or_update)
    if total_remove_stale:
        summary += " " + _("{0} file(s) would be removed from the target.").format(total_remove_stale)
    if total_remove_source:
        summary += " " + _("{0} file(s) would be removed from the source.").format(total_remove_source)
    return PreviewResult(action_type=action_type, available=True, summary=summary, details=details)


def _preview_duplicate_remover(action_type: ActionType, duplicate_remover) -> PreviewResult:
    duplicate_remover.find_duplicates()
    payload = duplicate_remover.build_review_payload()
    total = payload["total_duplicate_files"]
    summary = _("{0} duplicate file(s) would be removed across {1} group(s).").format(
        total, len(payload["groups"])
    )
    return PreviewResult(action_type=action_type, available=True, summary=summary, details=payload)


def _preview_directory_observer(action_type: ActionType, observer) -> PreviewResult:
    observer.observe()
    details = {directory: dict(dir_data.dict) for directory, dir_data in observer.dir_data.items()}
    summary = _(
        "{0} of {1} total file(s) matched tracked types across {2} dir(s)."
    ).format(observer.total_file_count_types, observer.total_file_count, len(details))
    return PreviewResult(action_type=action_type, available=True, summary=summary, details=details)


def _preview_named_subdir_collector(action_type: ActionType, collector) -> PreviewResult:
    work = collector.preview()
    total = len(work["work_items"])
    summary = _("{0} file(s) would be collected into {1} named subdir(s).").format(
        total, len(collector.subdir_names)
    )
    return PreviewResult(action_type=action_type, available=True, summary=summary, details=work)


def _preview_archive_extractor(action_type: ActionType, extractor) -> PreviewResult:
    plan = extractor.preview()
    summary = _("{0} file(s) would be extracted from {1} archive(s) into {2}.").format(
        len(plan["planned"]), len(plan["archives"]), extractor.target_dir
    )
    if plan["unreadable"]:
        summary += " " + _("{0} archive(s) could not be read.").format(len(plan["unreadable"]))
    return PreviewResult(action_type=action_type, available=True, summary=summary, details=plan)


def _preview_trash_remover(action_type: ActionType, remover) -> PreviewResult:
    plan = remover.preview()
    summary = _("{0} entries ({1}) would be removed from {2} directory(s).").format(
        plan["entry_count"], format_size(plan["total_size"]), len(plan["directories"])
    )
    if plan["missing"]:
        summary += " " + _("{0} directory(s) not found.").format(len(plan["missing"]))
    if "system_trash" in plan:
        summary += " " + _("The system trash would be emptied: {0}").format(plan["system_trash"]["description"])
    return PreviewResult(action_type=action_type, available=True, summary=summary, details=plan)


_PREVIEW_DISPATCH = {
    ActionType.DUPLICATE_REMOVER: _preview_duplicate_remover,
    ActionType.DIRECTORY_OBSERVER: _preview_directory_observer,
    ActionType.NAMED_SUBDIR_COLLECTOR: _preview_named_subdir_collector,
    ActionType.ARCHIVE_EXTRACTOR: _preview_archive_extractor,
    ActionType.TRASH_REMOVER: _preview_trash_remover,
}


def preview_action(
    action_type: ActionType, action_dict: dict, progress: Optional[Callable[[str], None]] = None
) -> PreviewResult:
    """
    Best-effort match/affected-file preview for ``action_dict``.

    Raises ``ValueError`` immediately for an unsupported ``action_type`` —
    same boundary as ``validation.validate_action``. Any other failure
    (construction error, or a location pointing at a directory that doesn't
    exist yet — a valid, allowed state for a draft) is reported via
    ``PreviewResult(available=False, reason=...)``, never raised — a caller
    can always call this on a validated draft and get
    something displayable back.

    ``progress`` is called with a status text while a BACKUP preview hashes
    source and target, which takes long for a large mapping.
    """
    require_supported(action_type)
    try:
        constructed = construct_for_action_type(action_type, action_dict)
    except Exception as exc:
        return PreviewResult(action_type=action_type, available=False, reason=as_localized_text(exc))

    try:
        if action_type == ActionType.RENAMER:
            renamer, _renamer_function = constructed
            return _preview_batch_renamer(action_type, renamer)
        if action_type == ActionType.DIRECTORY_FLATTENER:
            return _preview_batch_renamer(action_type, constructed.batch_renamer)
        if action_type == ActionType.BACKUP:
            return _preview_backup(action_type, constructed, progress)
        return _PREVIEW_DISPATCH[action_type](action_type, constructed)
    except Exception as exc:
        return PreviewResult(action_type=action_type, available=False, reason=as_localized_text(exc))
