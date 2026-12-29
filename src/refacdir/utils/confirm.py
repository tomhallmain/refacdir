"""Ask the person before an action changes files.

With ``app_actions`` the front end asks: a dialog in the GUI, a decline in the
headless build. Without them (the CLI) the question goes to stdin, and is
declined when stdin is not an interactive terminal -- a GUI started without a
console has nothing to read from.
"""

import re
import sys
from typing import Optional

from lib.logger import setup_logger
from lib.translations import _

logger = setup_logger("confirm")

# The "(y/n)" that ends a prompt, in whichever letters the locale uses. zh and
# ja catalogs may end it with a full-width colon.
_CHOICES_PATTERN = re.compile(r"\((\w)/\w\)\s*[:\uff1a]?\s*$")


def confirm_action(
    app_actions,
    title: str,
    message: str,
    details: Optional[str] = None,
    acknowledgement: Optional[str] = None,
) -> bool:
    """Return True if the person agreed.

    *details* is longer supporting text (mappings, locations). *acknowledgement*
    is a statement the person must also accept explicitly: a checkbox that
    enables Yes in the dialog, a second question on the CLI.
    """
    if app_actions is not None:
        return bool(
            app_actions.confirm(title, message, details=details, acknowledgement=acknowledgement)
        )
    if not _stdin_is_interactive():
        logger.warning(f"Declined '{title}': no interactive stdin to ask on")
        return False
    print(title)
    if details:
        print(details)
    if not _ask(message):
        return False
    if acknowledgement is not None and not _ask(acknowledgement):
        return False
    return True


def _stdin_is_interactive() -> bool:
    try:
        return sys.stdin is not None and sys.stdin.isatty()
    except (ValueError, OSError):  # closed or detached stream
        return False


def _ask(question: str) -> bool:
    return ask_yes_no(_("{0} (y/n): ").format(question))


def ask_yes_no(prompt: str) -> bool:
    """Ask on stdin and return True for yes.

    *prompt* is translated and ends in its choices, e.g. "(j/n): ". The first
    of them means yes, so the accepted letter is the one shown; "y" is accepted
    in every locale.
    """
    accepted = {"y"}
    choices = _CHOICES_PATTERN.search(prompt)
    if choices:
        accepted.add(choices.group(1).lower())
    return input(prompt).strip().lower() in accepted
