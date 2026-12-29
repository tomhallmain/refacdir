"""
"Dry construct" validation harness for LLM-drafted action dicts.

Runs a candidate dict through the SAME ``BatchJob.construct_*`` method a real
batch run would use, so validation stays correct automatically as the schema
evolves — no separate hand-rolled schema to maintain (see
refacdir/llm/config_schema.py's module docstring for why that matters).
"""

from dataclasses import dataclass, field
from typing import List

from refacdir.batch import ActionType, BatchArgs, BatchJob
from refacdir.batch_renamer import BatchRenamer
from refacdir.llm.config_schema import SUPPORTED_ACTION_CONSTRUCTORS
from lib.translations import LocalizedText, as_localized_text, localized_str
from lib.utils import MissingDirectoryError


def require_supported(action_type: ActionType) -> None:
    if action_type not in SUPPORTED_ACTION_CONSTRUCTORS:
        raise ValueError(
            f"No construction support for {action_type.name}; it has no "
            "entry in SUPPORTED_ACTION_CONSTRUCTORS."
        )


def _renamer_missing_rename_tag_errors(action_dict: dict) -> List[str]:
    """
    RENAMER-specific pre-check, run before the dry-construct below.

    ``FilenameMappingDefinition.construct_mappings`` now accepts a blank
    ``rename_tag`` on a mapping rule and auto-derives one per literal search
    pattern instead — a convenience for static presets/manual editing in the
    GUI (see refacdir/renamer_rule_generation.py's "Notorious Default/Generic
    Filenames" preset). An LLM draft should stay fully explicit rather than
    lean on that auto-derivation, so this enforces ``rename_tag`` as required
    for every mapping rule here, independent of what construct_mappings itself
    now permits. A function that needs no tag is exempt.
    """
    if BatchRenamer.rename_tag_is_optional(action_dict.get("function")):
        return []
    errors = []
    for rule in action_dict.get("mappings", []) or []:
        if isinstance(rule, dict) and not rule.get("rename_tag"):
            errors.append(LocalizedText("Missing required key: 'rename_tag' (in mapping rule: {0})", rule))
    return errors


def _renamer_function_errors(action_dict: dict) -> List[str]:
    """RENAMER-specific pre-check: ``construct_batch_renamer`` hands
    ``function`` on unchecked, and a run looks it up only when it starts."""
    if "function" not in action_dict:
        return []  # construct_batch_renamer reports the missing key.
    try:
        BatchRenamer.resolve_function(action_dict["function"])
    except Exception as exc:
        return [as_localized_text(exc)]
    return []


@dataclass
class ValidationResult:
    """Result of dry-constructing one candidate action dict.

    ``errors`` and ``warnings`` are English (``LocalizedText`` where the
    message has a translation): they feed the retry prompt. Show them to the
    user through ``localized_error_summary`` / ``localized_str``.
    """
    action_type: ActionType
    valid: bool
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def error_summary(self) -> str:
        """Errors joined into one string, ready to feed back into a retry prompt."""
        return "\n".join(self.errors)

    def localized_error_summary(self) -> str:
        """Errors joined into one string, translated for display."""
        return "\n".join(localized_str(error) for error in self.errors)


def _build_validation_batch_job() -> BatchJob:
    """
    A minimal BatchJob for dry-constructing action dicts.

    Uses a non-empty placeholder ``configs`` dict so BatchArgs doesn't trigger
    its real disk scan of the configs/ directory (an empty/None configs dict
    would); the placeholder is marked will_run=False and is never read by any
    construct_* method, which only ever receive the action dict passed to
    validate_action directly.
    """
    args = BatchArgs(configs={"__llm_validation_placeholder__.yaml": False})
    return BatchJob(args)


def construct_for_action_type(action_type: ActionType, action_dict: dict):
    """
    Dry-construct ``action_dict`` via the real ``BatchJob.construct_*`` method
    for ``action_type`` and return whatever object it returns (e.g. a
    ``(BatchRenamer, function_name)`` tuple for RENAMER, a ``BackupManager``
    for BACKUP, etc.) — or let the original exception propagate.

    Low-level building block shared by ``validate_action`` (below, which
    turns a construction failure into a structured ``ValidationResult``) and
    ``refacdir/llm/preview.py`` (which needs the actual constructed
    object — not just a valid/invalid verdict — to build a match/affected-file
    preview via each action type's own read-only scan mechanism).

    ``action_dict`` is the shape ``construct_*`` itself expects — e.g. for
    RENAMER, ONE renamer group (name/function/mappings/locations), not the
    outer ``{"type": "RENAMER", "mappings": [...]}`` action wrapper containing
    potentially several groups (one action per conversation).

    Raises ``ValueError`` for action types with no constructor yet (currently
    just ``ActionType.IMAGE_CATEGORIZER``) — same boundary as
    ``config_schema.get_schema_description``.
    """
    require_supported(action_type)
    method_name = SUPPORTED_ACTION_CONSTRUCTORS[action_type]
    batch_job = _build_validation_batch_job()
    constructor = getattr(batch_job, method_name)
    return constructor(action_dict)


def validate_action(action_type: ActionType, action_dict: dict) -> ValidationResult:
    """
    Dry-construct ``action_dict`` via ``construct_for_action_type`` and report
    the result.

    ``MissingDirectoryError`` is reported as a warning: the draft's shape is
    correct, the real world just doesn't have that directory yet. Any other
    exception (missing required key, wrong type, invalid enum value, etc.),
    including a ``ValueError`` from a constructor, is a structural error — the
    draft itself needs to change, so it's returned for a retry prompt rather
    than silently accepted.

    Raises ``ValueError`` only for action types with no constructor yet — see
    ``construct_for_action_type``.
    """
    require_supported(action_type)
    if action_type == ActionType.RENAMER:
        renamer_errors = _renamer_missing_rename_tag_errors(action_dict) + _renamer_function_errors(action_dict)
        if renamer_errors:
            return ValidationResult(action_type=action_type, valid=False, errors=renamer_errors)

    try:
        construct_for_action_type(action_type, action_dict)
    except MissingDirectoryError as exc:
        return ValidationResult(action_type=action_type, valid=True, warnings=[as_localized_text(exc)])
    except KeyError as exc:
        return ValidationResult(
            action_type=action_type,
            valid=False,
            errors=[LocalizedText("Missing required key: {0}", exc)],
        )
    except Exception as exc:
        return ValidationResult(action_type=action_type, valid=False, errors=[as_localized_text(exc)])

    return ValidationResult(action_type=action_type, valid=True)
