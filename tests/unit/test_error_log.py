"""What a log may say of an error: types, codes and frames, never a message (it can quote a recipe)."""
from __future__ import annotations

from postgrest.exceptions import APIError

from recipeparser.adapters.error_log import error_name, error_name_and_frames
from tests.unit.delivery_fakes import api_error

SECRET = "-".join(["saffron", "secret"])  # whole in no source line, which frames quote


def _caused(error: BaseException, cause: BaseException) -> BaseException:
    error.__cause__ = cause
    return error


def test_an_error_is_its_type_and_a_database_error_its_code_too() -> None:
    assert error_name(RuntimeError(SECRET)) == "RuntimeError"
    assert error_name(api_error("23514", SECRET, SECRET)) == "APIError (23514)"


def test_every_cause_is_named_and_none_is_quoted() -> None:
    error = _caused(RuntimeError(SECRET), _caused(ValueError(SECRET), api_error("23514", SECRET, SECRET)))
    assert error_name(error) == "RuntimeError, caused by ValueError, caused by APIError (23514)"


def test_a_cycle_of_causes_ends() -> None:
    first, second = RuntimeError("a"), ValueError("b")
    _caused(first, second)
    _caused(second, first)
    assert error_name(first) == "RuntimeError, caused by ValueError"


def test_the_frames_follow_the_name_without_the_message() -> None:
    try:
        raise RuntimeError(SECRET)
    except RuntimeError as exc:
        text = error_name_and_frames(exc)
    assert text.startswith("RuntimeError\n  File ")
    assert "test_the_frames_follow_the_name_without_the_message" in text
    assert SECRET not in text


def test_a_failure_while_recording_a_failure_names_both() -> None:
    try:
        try:
            raise RuntimeError(SECRET)
        except RuntimeError:
            raise api_error("08006", SECRET, SECRET)  # the record of it fails too
    except APIError as exc:
        name = error_name(exc)
    assert name == "APIError (08006), raised while handling RuntimeError"
    assert SECRET not in name


def test_a_context_hidden_by_from_none_is_not_named() -> None:
    try:
        try:
            raise RuntimeError(SECRET)
        except RuntimeError:
            raise ValueError("x") from None
    except ValueError as exc:
        assert error_name(exc) == "ValueError"


def test_a_cause_is_named_before_any_context_and_a_cycle_of_contexts_ends() -> None:
    error, cause, context = RuntimeError("a"), ValueError("b"), KeyError("c")
    error.__context__ = context
    _caused(error, cause)
    assert error_name(error) == "RuntimeError, caused by ValueError"
    first, second = RuntimeError("a"), ValueError("b")
    first.__context__, second.__context__ = second, first
    assert error_name(first) == "RuntimeError, raised while handling ValueError"
