"""
scripts/suggestion_rules.py -- the rules of the operator passes that suggest something (suggestion_pass.py): the
states a suggestion goes through, and what applying or undoing one does. No database and no model.
"""
from __future__ import annotations

from typing import Literal, NamedTuple, Optional

#: ``begun`` comes before a write, and the next run settles it; the others are settled.
STATES = ("begun", "done", "skipped", "gone")


class Answer(NamedTuple):
    """A suggestion's row as the database has it: a suggestion, or what the cook answered where the same table
    keeps the answers. Where another table does, ``state`` is always "suggested"."""
    other_id: str
    state: str


class Live(NamedTuple):
    """What the database says of one suggestion now."""
    both_there: bool  # the recipe and the one suggested for it, both the account's own
    answer: Optional[Answer]
    #: Whether the recipe still holds the line the suggestion is about; always so where it is about no line.
    #: Only ``decide`` asks: the row of a line edited since can still be undone.
    line_there: bool = True


Action = Literal["write", "done", "skipped", "gone"]  # "write", or the state to record without writing


def decide(other_id: str, live: Live, *, begun: bool) -> Action:
    """What applying one plan line does. ``begun``: an earlier run was stopped at this suggestion."""
    if not live.both_there:
        return "gone"
    if begun and live.answer == (other_id, "suggested"):
        # That run's own row: written, not yet recorded. Done even if its line is gone since, or the undo,
        # which takes back what is done, would leave it.
        return "done"
    if not live.line_there:
        return "gone"
    return "write" if live.answer is None else "skipped"


def decide_undo(other_id: str, live: Live, *, begun: bool) -> Action:
    """What undoing one applied line does. Only a suggestion that nobody has answered is taken back."""
    if not live.both_there:
        return "gone"
    if live.answer == (other_id, "suggested"):
        return "write"
    if begun and live.answer is None:
        return "done"  # an earlier run of this undo deleted it, and did not record it
    return "skipped"
