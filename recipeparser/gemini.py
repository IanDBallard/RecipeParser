"""Gemini API calls.

Every call that goes through ``_call_with_retry`` carries the HTTP timeout,
rate-limit back-off, and transient-server-error retry. ``get_embeddings`` and
``verify_connectivity`` call the client directly and carry the timeout only —
an embedding has no parse step worth retrying, and the connectivity probe is
meant to return a fast verdict rather than retry a dead key five times.
"""
import hashlib
import json
import logging
import re
import time
from typing import TYPE_CHECKING, Any, Callable, Dict, Iterable, List, NamedTuple, Optional, Sequence, Type, TypeVar

import httpx
from google.genai import errors as genai_errors
from pydantic import BaseModel, Field, ValidationError

from recipeparser import usage
from recipeparser.config import (
    BACKOFF_BASE_SECS,
    BACKOFF_MAX_SECS,
    FOOD_CHECK_TIMEOUT_SECS,
    GEMINI_EMBEDDING_MODEL,
    GEMINI_FOOD_CHECK_MODEL,
    GEMINI_MODEL,
    HTTP_TIMEOUT_SECS,
    MAX_PARSE_RETRIES,
    MAX_RETRIES,
    PARSE_RETRY_DELAY_SECS,
    THINKING_LEVEL,
    TRANSIENT_RETRY_BUDGET_SECS,
    VISION_MAX_EDGE_PX,
    VISION_TIMEOUT_SECS,
)
from recipeparser.core import job_signal, quota_wait
from recipeparser.core.pans import BAKE_TYPES, HINT_KEYS, PAN_FAMILIES, PAN_SHAPES
from recipeparser.core.picture_check import FoodVerdict
from recipeparser.core.yields import PASTRY_TYPES, SIDES, THICKNESSES, TOPS, YIELD_KINDS
from recipeparser.exceptions import (
    AIServiceTimeoutError,
    DailyQuotaExhaustedError,
    ExtractionParseError,
    JobCancelledError,
    ModelCallError,
    UnsupportedGenerationParameterError,
)
from recipeparser.models import (
    CayenneRefinement,
    DirectionMention,
    DirectionMentions,
    PanAnswer,
    RecipeList,
    RecipePan,
    StructuredIngredient,
    TemperatureMention,
    TemperatureMentions,
    YieldAnswer,
)

if TYPE_CHECKING:
    from recipeparser.core.rate_limiter import GlobalRateLimiter

log = logging.getLogger(__name__)

T = TypeVar("T")

# The retry budget's clock: its own name so a test can move it without moving every
# other monotonic clock in the process.
_clock = time.monotonic


def _strip_additional_properties(obj: Any) -> Any:
    """
    Recursively remove all 'additionalProperties' keys from a JSON schema dict.
    Gemini API rejects schemas containing additionalProperties (see googleapis/python-genai#70).
    """
    if isinstance(obj, dict):
        return {
            k: _strip_additional_properties(v)
            for k, v in obj.items()
            if k != "additionalProperties"
        }
    if isinstance(obj, list):
        return [_strip_additional_properties(item) for item in obj]
    return obj


def _schema_for_gemini(schema_class: Type[BaseModel]) -> dict:
    """
    Return a JSON schema suitable for Gemini by stripping additionalProperties.
    Use with response_json_schema; the API will constrain output but we parse manually.
    """
    raw = schema_class.model_json_schema()
    return _strip_additional_properties(raw)


_CLIENT_FIELDS = frozenset({"edited", "removed"})


def schema_without_client_fields(schema: dict) -> dict:
    """Return *schema* without any ``edited`` or ``removed`` property: RecipePan.edited and
    .removed are set by a person editing a tin, never by the model, so they stay out of every
    schema the model is held to."""
    def strip(obj):
        if isinstance(obj, dict):
            return {
                k: (
                    {n: strip(v) for n, v in val.items() if n not in _CLIENT_FIELDS}
                    if k == "properties" and isinstance(val, dict)
                    else strip(val)
                )
                for k, val in obj.items()
            }
        if isinstance(obj, list):
            return [strip(i) for i in obj]
        return obj
    return strip(schema)


def _is_rate_limit_error(exc: Exception) -> bool:
    """Return True if the exception looks like a 429 / quota error."""
    msg = str(exc).lower()
    return "429" in msg or "quota" in msg or "resource_exhausted" in msg


# gRPC-style status names for a transient server-side failure, matched only
# against google.genai.errors.APIError.status — never against free-form
# exception text (see _is_transient_server_error).
_TRANSIENT_STATUS_NAMES = frozenset({"UNAVAILABLE", "DEADLINE_EXCEEDED", "INTERNAL"})


def _is_transient_server_error(exc: Exception) -> bool:
    """Return True if *exc* looks like a transient server-side failure worth
    retrying through the existing back-off ladder: HTTP 500/502/503/504, or
    the gRPC-style UNAVAILABLE/DEADLINE_EXCEEDED/INTERNAL.

    Detection is exclusively typed/structured — it never inspects the
    exception message. google-genai's ``APIError.raise_error`` (google.genai
    .errors) raises ``ClientError`` for any 4xx status and ``ServerError``
    for any 5xx status, and every ``APIError`` carries a numeric ``.code``
    and a string ``.status`` (e.g. "UNAVAILABLE"); that is what every real
    call in this module actually raises on an HTTP-level failure, so typed
    detection fully covers the defect this function exists to fix (a 504
    aborting a recording run on attempt 1).

    A message-substring fallback was deliberately rejected, not merely
    avoided: this repo's own tests/test_gemini.py has two pre-existing,
    unrelated tests that raise a plain ``Exception("503 Service
    Unavailable")`` expecting it to propagate on attempt 1 with no retry
    and no sleep. Any text-based match for "503" or "UNAVAILABLE" reclassifies
    that plain exception as retryable and burns the real (unpatched, in
    those tests) 5x back-off ladder — turning a ~4s suite into a ~130s one.
    ``tests/goldens/golden_client.py``'s ``MissingRecordingError`` (whose
    message embeds a hex sha8 path segment such as
    ``.../gemini/f.epub/8fb1500a/extract-00.json``, containing "500") is the
    same trap from the other direction. Typed-only detection rules out both
    by construction: neither is a ``genai_errors.APIError``.
    """
    if not isinstance(exc, genai_errors.APIError):
        return False
    if isinstance(exc, genai_errors.ClientError):
        return False
    if isinstance(exc, genai_errors.ServerError):
        return True
    code = getattr(exc, "code", None)
    if isinstance(code, int) and 500 <= code < 600:
        return True
    return (getattr(exc, "status", None) or "").upper() in _TRANSIENT_STATUS_NAMES


# google-genai's GenerateContentConfig.http_options.timeout is in MILLISECONDS
# (confirmed against installed google-genai==1.68.0: HttpOptions.timeout's
# docstring says "Timeout for the request in milliseconds", and
# google.genai._api_client.get_timeout_in_seconds divides it by 1000.0 before
# handing it to httpx). HTTP_TIMEOUT_SECS is expressed in seconds, so it must
# be multiplied by 1000 here — passing it unconverted would give every real
# call an unusable ~0.18s timeout.
_HTTP_TIMEOUT_MS = HTTP_TIMEOUT_SECS * 1000

# Sampling parameters Google has deprecated (Gemini 4 and 3.6+ ignore them; earlier
# Gemini 3 models should keep their defaults). _finalize_config refuses a config that sets one.
_DEPRECATED_SAMPLING_PARAMS = frozenset({"temperature", "top_p", "top_k", "thinking_budget"})


def _finalize_config(config: dict) -> dict:
    """Return a copy of ``config`` with the per-call HTTP timeout and thinking
    level applied.

    Raises:
        UnsupportedGenerationParameterError: ``config`` sets ``temperature``,
            ``top_p``, ``top_k`` or ``thinking_budget``. Google has deprecated
            them: Gemini 4 and 3.6+ ignore them, and earlier Gemini 3 models
            (the pinned ``gemini-3.1-flash-lite``) should keep their defaults.
            Every call runs at the model's default sampling, so none is
            deterministic; a caller that passes one is refused rather than
            silently stripped, so no caller can claim a sampling it never gets.

    Passed per-call (not at client construction) because ``_call_with_retry``
    only ever receives an already-constructed ``client`` — this is the one
    place in the call path that can attach them, and ``generate_content``
    validates a plain ``config`` dict into ``GenerateContentConfig``, whose
    ``http_options.timeout`` bounds the underlying HTTP request and whose
    ``thinking_config.thinking_level`` bounds reasoning tokens.

    Every call this module makes is a bounded extraction, refinement, or
    classification task with one correct answer, not open-ended reasoning, so
    THINKING_LEVEL defaults to 'minimal' — thinking tokens bill at the output rate
    and buy nothing here.
    """
    refused = sorted(_DEPRECATED_SAMPLING_PARAMS.intersection(config))
    if refused:
        raise UnsupportedGenerationParameterError(
            f"Gemini config sets deprecated sampling parameter(s) {', '.join(refused)}: "
            "every call runs at the model's default sampling; remove them from the caller."
        )
    return {
        **config,
        # Merge into any http_options the caller already set rather than
        # replacing it: an api_version pin, custom headers or a base_url
        # override would otherwise be dropped silently on the way to the SDK.
        # The timeout is a CEILING: a caller may tighten it (the shopping
        # classify call's 60 s), never lengthen it — min() applied last keeps
        # merging from becoming a way to opt out of the bound.
        "http_options": {
            **config.get("http_options", {}),
            # A falsy caller timeout (0, or an explicit None) must still become
            # a real bound: `.get(..., default)` only supplies the default when
            # the key is absent, so a caller-set 0 would reach min() as 0 (an
            # unbounded request to the SDK) and a caller-set None would reach
            # min() as None and raise TypeError against _HTTP_TIMEOUT_MS. `or`
            # catches both before min() ever sees them.
            "timeout": min(
                config.get("http_options", {}).get("timeout") or _HTTP_TIMEOUT_MS,
                _HTTP_TIMEOUT_MS,
            ),
        },
        "thinking_config": {"thinking_level": THINKING_LEVEL},
    }


def _log_usage_metadata(response: object, what: str, model: str) -> None:
    """Best-effort log of the token accounting a Gemini reply carries, and its record.

    Nothing in this module previously looked at ``usage_metadata``, so every
    cost estimate for the ingestion pipeline was a guess from prompt length
    alone. This puts the real per-call numbers — including any thinking
    tokens, when THINKING_LEVEL allows them — into the log, and into ai_usage
    under the caller's attribution (recipeparser/usage.py, AI caps D8).
    """
    usage_meta = getattr(response, "usage_metadata", None)
    usage.record(what, model, usage_meta)
    if usage_meta is None:
        return
    log.info(
        "%s usage: prompt=%s candidates=%s thoughts=%s total=%s",
        what,
        getattr(usage_meta, "prompt_token_count", None),
        getattr(usage_meta, "candidates_token_count", None),
        getattr(usage_meta, "thoughts_token_count", None),
        getattr(usage_meta, "total_token_count", None),
    )


def _call_with_retry(
    client,
    model: str,
    contents: str,
    config: dict,
    *,
    what: str = "Gemini call",
    limiter: Optional["GlobalRateLimiter"] = None,
    max_retries: int = MAX_RETRIES,
) -> object:
    """
    Wrapper around client.models.generate_content that retries on rate-limit
    errors and transient server errors with exponential back-off, and raises
    for all other errors.

    A transport-level timeout is deliberately NOT retried: it is neither a
    rate-limit signal nor a transient server error (a server-returned 504 is
    a different thing from a local timeout), so it raises immediately on the
    first attempt instead of burning the 5x exponential back-off ladder on a
    call that already waited the full HTTP_TIMEOUT_SECS.

    ``limiter``: every request after the first takes a slot from it (Fix Roadmap
    F-109: a back-off retry is a request like any other). The first attempt's slot
    is the caller's to take, or it would count twice. The limiter holds no slot
    across a wait, so taking one here cannot deadlock. None takes no slot.

    ``max_retries`` lets a caller with a person waiting (POST /embed,
    the shopping classify call) shorten the ladder, as ``get_embeddings``
    already does.
    """
    # Finalized once, outside the retry loop: a refused config (a deprecated sampling
    # parameter) is a programming error and must raise here, not be retried by
    # _with_backoff's handler.
    final_config = _finalize_config(config)

    def _once() -> object:
        response = client.models.generate_content(
            model=model,
            contents=contents,
            config=final_config,
        )
        _log_usage_metadata(response, what, model)
        return response

    return _with_backoff(_once, limiter=limiter, max_retries=max_retries)


def call_once(client, model: str, contents: str, config: dict, *, what: str) -> object:
    """One ``generate_content`` call with no retry, whose failure the caller has an answer for.

    Raises ``ModelCallError`` for an API or transport error; a cancel or a spent daily quota passes through.
    """
    try:
        return _call_with_retry(client, model=model, contents=contents, config=config, what=what, max_retries=0)
    except (genai_errors.APIError, httpx.HTTPError) as exc:
        raise ModelCallError(type(exc).__name__) from exc


# A 429 is the daily quota (not the per-minute one) when its QuotaFailure names a per-day
# quota, or when Gemini asks for longer than this before a retry (#161).
_DAILY_RETRY_SECS = 15 * 60.0
# "Please retry in 17081.5s" or, as Gemini writes it for hours, "Please retry in 4h44m41.229156774s".
_RETRY_IN = re.compile(
    r"retry in (?:(?P<h>[0-9]+)h)?(?:(?P<m>[0-9]+)m)?(?:(?P<s>[0-9]+(?:\.[0-9]+)?)s)?",
    re.IGNORECASE,
)


def _retry_delay_secs(error: Dict[str, Any], message: str) -> Optional[float]:
    """Gemini's suggested delay: RetryInfo's ``retryDelay`` ("17040s"), else "Please retry in 17040.5s"."""
    for detail in error.get("details") or []:
        if isinstance(detail, dict) and str(detail.get("@type", "")).endswith("RetryInfo"):
            delay = str(detail.get("retryDelay", "")).strip()
            if delay.endswith("s"):
                try:
                    return float(delay[:-1])
                except ValueError:
                    pass
    found = _RETRY_IN.search(message or "")
    if not found or not any(found.group(g) for g in ("h", "m", "s")):
        return None
    return int(found.group("h") or 0) * 3600 + int(found.group("m") or 0) * 60 + float(found.group("s") or 0)


def daily_quota_retry_after(exc: BaseException) -> Optional[float]:
    """Seconds until a used-up daily quota resets; 0.0 when daily but Gemini gave no delay; None otherwise.

    Daily means a 429 RESOURCE_EXHAUSTED whose QuotaFailure names a per-day quota
    ("GenerateRequestsPerDayPerProjectPerModel-FreeTier"), or whose retry delay is
    longer than any per-minute limit would ask for. Read only from the typed error's
    body, as ``_is_transient_server_error`` does, never from free text alone.
    """
    if not isinstance(exc, genai_errors.APIError) or getattr(exc, "code", None) != 429:
        return None
    body = getattr(exc, "details", None)
    body = body if isinstance(body, dict) else {}
    error = body.get("error") if isinstance(body.get("error"), dict) else body
    delay = _retry_delay_secs(error, str(error.get("message") or getattr(exc, "message", "") or ""))
    per_day = any(
        "perday" in str(violation.get("quotaId", "")).lower()
        for detail in error.get("details") or []
        if isinstance(detail, dict)
        for violation in detail.get("violations") or []
        if isinstance(violation, dict)
    )
    if per_day or (delay is not None and delay > _DAILY_RETRY_SECS):
        return delay or 0.0
    return None


def _with_backoff(
    call: Callable[[], T],
    *,
    limiter: Optional["GlobalRateLimiter"] = None,
    max_retries: int = MAX_RETRIES,
) -> T:
    """Run ``call``, retrying a rate-limit or transient server error with exponential back-off.

    The one back-off ladder, for ``generate_content`` (``_call_with_retry``) and
    ``embed_content`` (``get_embeddings``, F-132) alike. Anything else raises at once.
    ``limiter`` is as for ``_call_with_retry``: every attempt after the first takes a slot.

    A used-up daily quota is not climbed (#161): with a ``quota_wait`` policy installed
    (the CLI) the call waits until the quota resets and tries again, spending no attempt;
    without one (the server) it raises ``DailyQuotaExhaustedError`` at once.
    """
    delay = BACKOFF_BASE_SECS
    started = _clock()
    attempt = 0
    waited = False
    while True:
        attempt += 1
        # A cancelled job stops here, before spending another call (Cayenne F-426).
        job_signal.checkpoint()
        if (attempt > 1 or waited) and limiter is not None:
            limiter.wait_then_record_start()
        try:
            result = call()
        except Exception as exc:
            retry_after = daily_quota_retry_after(exc)
            if retry_after is not None:
                policy = quota_wait.current()
                if policy is None:
                    raise DailyQuotaExhaustedError(retry_after or None) from exc
                policy.wait(retry_after)  # raises DailyQuotaExhaustedError after 24 hours
                attempt -= 1
                waited = True
                continue
            rate_limited = _is_rate_limit_error(exc)
            retryable = rate_limited or _is_transient_server_error(exc)
            if retryable and attempt <= max_retries:
                spent = _clock() - started
                if not rate_limited and spent + delay > TRANSIENT_RETRY_BUDGET_SECS:
                    log.warning(
                        "Transient error hit (attempt %d/%d) after %.0fs — retry budget of %.0fs spent, "
                        "giving up: %s",
                        attempt, max_retries, spent, TRANSIENT_RETRY_BUDGET_SECS, exc,
                    )
                    raise
                log.warning(
                    "Transient error hit (attempt %d/%d) — waiting %ds before retry: %s",
                    attempt,
                    max_retries,
                    delay,
                    exc,
                )
                # Cut short by a cancel (which then raises), and a sign of life for the
                # liveness loop either side of the wait.
                if job_signal.current() is None:
                    time.sleep(delay)
                else:
                    job_signal.sleep(delay)
                delay = min(delay * 2, BACKOFF_MAX_SECS)
            else:
                raise
        else:
            if waited:
                policy = quota_wait.current()
                if policy is not None:
                    policy.succeeded()
            return result


def _finish_reason(response: object) -> str:
    """Best-effort finish reason from a genai response; empty when absent."""
    candidates = getattr(response, "candidates", None) or []
    if not candidates:
        return ""
    return str(getattr(candidates[0], "finish_reason", "") or "")


def _generate_and_parse(
    client,
    model: str,
    contents: str,
    config: dict,
    *,
    what: str,
    limiter: Optional["GlobalRateLimiter"] = None,
) -> RecipeList:
    """Call Gemini and parse the reply, retrying a reply that will not parse.

    ``_call_with_retry`` covers transport and quota failures. It cannot cover a
    200 response whose body is truncated JSON, because nothing raised — which is
    why such a reply was previously swallowed and its recipes lost. The parse
    therefore happens inside this loop, not after it.

    ``limiter`` is as for ``_call_with_retry``: a parse retry takes a slot too
    (F-109), and the first attempt's is the caller's.

    Raises:
        ExtractionParseError: every attempt returned something unparseable.
    """
    last_error = "no attempt made"
    for attempt in range(1, MAX_PARSE_RETRIES + 2):
        if attempt > 1 and limiter is not None:
            limiter.wait_then_record_start()
        response = _call_with_retry(client, model=model, contents=contents, config=config, what=what,
                                    limiter=limiter)
        text = (getattr(response, "text", "") or "").strip()
        if text:
            try:
                return RecipeList.model_validate(json.loads(text))
            except (json.JSONDecodeError, ValidationError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
        else:
            last_error = "empty response"
        log.warning(
            "%s: unparseable reply (attempt %d/%d) — finish_reason=%s, first line=%r",
            what, attempt, MAX_PARSE_RETRIES + 1, _finish_reason(response),
            text.splitlines()[0][:200] if text else "",
        )
        if attempt <= MAX_PARSE_RETRIES:
            time.sleep(PARSE_RETRY_DELAY_SECS)
    raise ExtractionParseError(
        f"{what}: {MAX_PARSE_RETRIES + 1} attempts all unparseable "
        f"(finish_reason={_finish_reason(response)}); last error: {last_error}"
    )


def verify_connectivity(client) -> bool:
    """
    Send a minimal single-token request to confirm the API key is valid and
    the Generative Language API is enabled before processing any real content.
    Returns True if the API is reachable, False otherwise.
    """
    try:
        # Timeout but deliberately NOT _call_with_retry: this is a preflight
        # probe whose value is a fast verdict before real work starts, so a
        # dead key should fail in one attempt rather than burn the five-retry
        # back-off ladder.
        response = client.models.generate_content(
            model=GEMINI_MODEL,
            contents="Reply with the single word OK.",
            config=_finalize_config({"max_output_tokens": 5}),
        )
        _log_usage_metadata(response, "Connectivity check", GEMINI_MODEL)
        log.info("Gemini connectivity check passed (response: %s).", response.text.strip())
        return True
    except Exception as e:
        log.error("Gemini connectivity check FAILED: %s", e)
        return False


def get_embeddings(
    text: str,
    client,
    *,
    limiter: Optional["GlobalRateLimiter"] = None,
    max_retries: int = MAX_RETRIES,
    timeout_secs: Optional[float] = None,
) -> List[float]:
    """Generates a 1536-dimension embedding for the given text.

    A rate-limit or transient server error is retried with the same back-off as
    every ``generate_content`` call (Fix Roadmap F-132): until then one 503
    failed an ingest's EMBED step, or a regeneration, outright. ``max_retries``
    lets a caller with a person waiting (``POST /embed``) shorten the ladder.
    ``timeout_secs`` replaces the global HTTP timeout for this call only (the
    search agent's budget, Cayenne AI search §7.7); None keeps the global one.
    """
    timeout_ms = _HTTP_TIMEOUT_MS if timeout_secs is None else max(1, int(timeout_secs * 1000))
    from google.genai import types as genai_types

    def _once() -> object:
        response = client.models.embed_content(
            model=GEMINI_EMBEDDING_MODEL,
            contents=text,
            # Bounded like every generate_content call: EmbedContentConfig
            # carries its own http_options, so the timeout goes on the typed
            # config rather than through _finalize_config's dict merge.
            # This is the EMBED stage of every run — an unbounded call here
            # hangs an ordinary import.
            config=genai_types.EmbedContentConfig(
                output_dimensionality=1536,
                http_options={"timeout": timeout_ms},
            ),
        )
        _log_usage_metadata(response, "Embedding", GEMINI_EMBEDDING_MODEL)
        return response

    try:
        response = _with_backoff(_once, limiter=limiter, max_retries=max_retries)
        return response.embeddings[0].values  # type: ignore[attr-defined]
    except Exception as e:
        log.error("Embedding generation failed: %s", e)
        raise  # Don't silently return zeros — surface the real error


def needs_table_normalisation(text: str) -> bool:
    """
    Detect multi-column baker's percentage ingredient tables that confuse the
    LLM extractor.  The apostrophe in "Baker's" is sometimes mangled into a
    Unicode replacement character (U+FFFD), so we match it loosely.
    """
    upper = text.upper()
    return bool(
        re.search(r"BAKER.S %", upper)
        or re.search(r"BAKER.S PERCENTAGE", upper)
    )


def build_table_prompt(text_chunk: str) -> str:
    """The prompt that reformats a multi-column baker's percentage table."""
    return f"""The following text is from a recipe book and contains one or more ingredient tables
where each ingredient name, its weight, its volume measure, and its baker's percentage
appear on separate lines rather than in columns.

Reformat ONLY the ingredient table sections so that each ingredient appears on a single
line in the format: "IngredientName: weight (volume) — baker's%"

Do NOT change any recipe titles, headings, method steps, notes, or any other text.
Do NOT add or remove any ingredients or values.
Preserve all [IMAGE: ...] markers exactly as they appear.

Text:
{text_chunk}"""


def normalise_baker_table(text_chunk: str, client, *, limiter: Optional["GlobalRateLimiter"] = None) -> str:
    """
    Pre-process a chunk containing multi-column baker's percentage tables by
    asking Gemini to reformat them into readable per-ingredient lines.
    Returns the reformatted text, or the original text unchanged if the call fails.
    """
    prompt = build_table_prompt(text_chunk)

    try:
        response = _call_with_retry(
            client,
            model=GEMINI_MODEL,
            contents=prompt,
            config={},
            what="Table normalisation",
            limiter=limiter,
        )
        normalised = response.text.strip()
        if normalised:
            log.info(
                "  -> Table normalisation applied (%d -> %d chars).",
                len(text_chunk),
                len(normalised),
            )
            return normalised
        log.warning("  -> Table normalisation returned empty response; using original text.")
        return text_chunk
    except (JobCancelledError, DailyQuotaExhaustedError):
        raise
    except Exception as e:
        log.warning("  -> Table normalisation failed (%s); using original text.", e)
        return text_chunk


def build_plain_text_prompt(text: str) -> str:
    """The prompt for a single recipe in plain text (Paprika import, pasted recipe)."""
    return f"""
You are a culinary data extractor. The following text is a recipe. Extract it.

Rules:
- Extract the recipe title, servings, prep time, cook time, ingredients, and directions.
- Ingredients: one item per list entry, copied exactly as the text writes it: the same numbers,
  the same units, every measure the line gives, in the same order. Never convert, round, drop or
  add a measure. The one change allowed: write unicode fractions (½, ¼, ¾) as plain text (1/2, 1/4, 3/4).
- Directions: one step per list entry.
- If a field is absent from the text, leave it null.
- stated_source is the publication or book as the text names itself; byline is the author's
  name if one is printed. Never the name of a model or a tool. Leave both null if the text
  does not say.
- total_time: the recipe's stated total or overall time, only when the text states one.
  Never add prep and cook together.
- description: the headnote or introduction printed with the recipe, in its own words, at
  most one paragraph. null when there is none.
- nutritional_info: the recipe's nutrition statement, verbatim, as one line. null when the
  text carries none.
- Do not invent or infer values not present in the text.
- photo_filename: always null (no images in plain text).

Text:
{text}
"""


def extract_recipe_from_text(
    text: str,
    client,
    *,
    limiter: Optional["GlobalRateLimiter"] = None,
) -> RecipeList:
    """
    Extract a single recipe from plain text (e.g. from a Paprika import or
    pasted recipe).  Uses a simpler, more direct prompt than extract_recipes
    which is tuned for EPUB/PDF book chunks.

    Raises:
        ExtractionParseError: every attempt's reply could not be parsed.
    """
    prompt = build_plain_text_prompt(text)
    return _generate_and_parse(
        client,
        model=GEMINI_MODEL,
        contents=prompt,
        config={
            "response_mime_type": "application/json",
            "response_json_schema": _schema_for_gemini(RecipeList),
        },
        what="Gemini plain-text extraction",
        limiter=limiter,
    )


def build_extract_prompt(text_chunk: str) -> str:
    """The prompt for a book chunk that may hold several recipes."""
    return f"""
You are a culinary data extractor. Review the following text from an EPUB recipe book.
Extract ALL distinct recipes found in the text.

Rules:
- If you see a [HERO IMAGE: filename.jpg] marker, ALWAYS use that filename as
  photo_filename — it is the confirmed finished-dish photo for this recipe.
- Otherwise, if you see [IMAGE: filename.jpg] markers, assign exactly ONE filename
  to photo_filename: the image most likely to be the hero/finished-dish photo.
  The hero image can appear in any of these positions:
    a) immediately BEFORE the recipe title or ingredient list, OR
    b) immediately AFTER the last ingredient and BEFORE the first method step.
  Both positions are common depending on the book's layout.
  IGNORE images that appear embedded WITHIN the numbered method steps — those are
  instructional process shots, not the finished dish.
  If there is only one [IMAGE:] marker in the recipe, use it unless it is clearly
  mid-method (e.g. appears after "Step 2" or "Step 3" text).
  If no hero image is identifiable, leave photo_filename null.
- Copy every ingredient line exactly as the text writes it: the same numbers, the same units,
  every measure the line gives, in the same order. Never convert, round, drop or add a measure.
  The one change allowed: write unicode fractions (½, ¼, ¾, etc.) as plain text (1/2, 1/4, 3/4, etc.).
- If a recipe uses multiple phases, stages, or days (e.g. "PHASE 1 / PHASE 2",
  "Day 1 / Day 2", "Soaker / Final Dough"), preserve ALL phases in full.
  Insert the phase label as a bold heading entry using Markdown bold syntax, e.g.:
    ingredients: ["**Phase 1**", "28g whole wheat flour", "28g pineapple juice",
                  "**Phase 2**", "56g whole wheat flour", "56g water"]
    directions:  ["**Phase 1**", "Mix flour and juice.", "**Phase 2**", "Add remaining flour."]
  The bold label must be its own separate list item, followed by that phase's
  ingredients or steps as normal list items.
  Do NOT flatten, merge, or skip any phase — the reader must follow them in order.
- If a field is entirely absent from the text, leave it null.
- stated_source is the publication or book as the text names itself; byline is the author's
  name if one is printed. Never the name of a model or a tool. Leave both null if the text
  does not say.
- total_time: the recipe's stated total or overall time, only when the text states one.
  Never add prep and cook together.
- description: the headnote or introduction printed with the recipe, in its own words, at
  most one paragraph. null when there is none.
- nutritional_info: the recipe's nutrition statement, verbatim, as one line. null when the
  text carries none.
- Do not invent or infer values that are not present in the text.

Text chunk:
{text_chunk}
"""


def extract_recipes(
    text_chunk: str,
    client,
    *,
    limiter: Optional["GlobalRateLimiter"] = None,
) -> RecipeList:
    """
    Call Gemini with the extraction prompt and return a parsed RecipeList.
    Applies retry/back-off for rate-limit errors and for a reply that will
    not parse.

    Every ingredient line is copied verbatim (verbatim-ingestion D1); the stage holds the model to it.

    Raises:
        ExtractionParseError: every attempt's reply could not be parsed.
    """
    prompt = build_extract_prompt(text_chunk)

    return _generate_and_parse(
        client,
        model=GEMINI_MODEL,
        contents=prompt,
        config={
            "response_mime_type": "application/json",
            "response_json_schema": _schema_for_gemini(RecipeList),
        },
        what="Gemini extraction",
        limiter=limiter,
    )


#: The food check's ai_usage step (Cayenne F-209).
FOOD_CHECK_STEP = "Picture food check"

#: What the food check is told. Short on purpose: it is sent with every picture an import stores.
FOOD_CHECK_PROMPT = (
    "This picture would be shown as a recipe's photo. Say what it shows, as one kind.\n"
    "Food: dish (a prepared or plated dish, a bake, a drink), ingredients (raw ingredients or "
    "produce), cooking (food being prepared or cooked).\n"
    "Not food: people, vehicle, logo, advert, text (a page, a menu, words), drawing (an "
    "illustration, even of food), blank (empty or nearly uniform), decorative (a border, a "
    "pattern, an ornament), other (any other scene or object).\n"
    "If food is plainly the subject, it is food even with hands or people in the frame."
)


def ask_is_food(client: Any, data: bytes, mime_type: str) -> FoodVerdict:
    """One vision call: the model's typed verdict on one (already downscaled) picture.

    The policy (what is kept, what a failure means) is ``core.picture_check``'s; this only asks.
    Bounded by FOOD_CHECK_TIMEOUT_SECS with one retry on a rate limit or server error, at the low
    media resolution, and recorded in ai_usage under FOOD_CHECK_STEP like every other call.
    Raises on any failure, including a reply that is not one of the kinds.
    """
    from google.genai import types as genai_types

    response = _call_with_retry(
        client,
        model=GEMINI_FOOD_CHECK_MODEL,
        contents=[genai_types.Part.from_bytes(data=data, mime_type=mime_type), FOOD_CHECK_PROMPT],
        config={
            "response_mime_type": "application/json",
            "response_json_schema": _schema_for_gemini(FoodVerdict),
            "media_resolution": "MEDIA_RESOLUTION_LOW",
            "http_options": {"timeout": FOOD_CHECK_TIMEOUT_SECS * 1000},
        },
        what=FOOD_CHECK_STEP,
        max_retries=1,
    )
    text = (getattr(response, "text", "") or "").strip()
    if not text:
        raise RuntimeError("ask_is_food(): Gemini returned an empty response")
    return FoodVerdict.model_validate(json.loads(text))


#: What the vision OCR is told, for a scanned PDF page and a photo alike.
VISION_PROMPT = (
    "You are an OCR assistant. The image is a page from a recipe document. "
    "Transcribe ALL text exactly as it appears — including the recipe title, "
    "ingredient quantities and names, and every numbered direction step. "
    "Preserve line breaks between sections. "
    "Do NOT add commentary, summaries, or any text not present in the image."
)


class VisionImage(NamedTuple):
    """One image as the vision OCR sends it: the bytes, their type, and their size in pixels."""
    data: bytes
    mime_type: str
    width: int
    height: int


def ai_timeout_sentence(what: str) -> str:
    """The job row's error_message when the AI service kept timing out (Cayenne F-426)."""
    return f"The AI service took too long to read this {what}. Try again in a few minutes."


def _is_deadline_error(exc: BaseException) -> bool:
    """A 504 / DEADLINE_EXCEEDED from the service, or this side's own transport timeout."""
    if isinstance(exc, genai_errors.APIError):
        status = (getattr(exc, "status", None) or "").upper()
        return getattr(exc, "code", None) == 504 or status == "DEADLINE_EXCEEDED"
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return True
    return "timeout" in type(exc).__name__.lower()


def _is_transient_vision_failure(exc: BaseException) -> bool:
    """A page failure the service might not repeat: a timeout, a 5xx, a 429, a dropped connection."""
    if _is_deadline_error(exc) or isinstance(exc, httpx.TransportError):
        return True
    if not isinstance(exc, Exception):
        return False
    if _is_transient_server_error(exc):
        return True
    return isinstance(exc, genai_errors.APIError) and getattr(exc, "code", None) == 429


def render_page_for_vision(page: Any) -> VisionImage:
    """Render one PyMuPDF page for the vision OCR, its long edge capped at VISION_MAX_EDGE_PX.

    A PDF page is 72 DPI in points, so the 2x render (144 DPI) is kept for legibility —
    but never past the cap: a page whose points are already pixels (a photo PyMuPDF
    opened as a document, 3000x4000) was doubled to 6000x8000 and sent as a lossless
    PNG, 144 MB decoded, which OOM-killed the API on 2026-10-18 (Cayenne F-426).
    """
    import fitz  # PyMuPDF — already a dependency; imported here to keep gemini.py PDF-agnostic

    rect = page.rect
    long_edge = max(float(rect.width), float(rect.height)) or 1.0
    scale = min(2.0, VISION_MAX_EDGE_PX / long_edge)
    pixmap = page.get_pixmap(matrix=fitz.Matrix(scale, scale))
    return VisionImage(pixmap.tobytes("png"), "image/png", pixmap.width, pixmap.height)


def extract_text_via_vision(doc, client, *, what: str = "document") -> str:
    """
    OCR fallback for scanned PDFs that contain no extractable text.

    Renders each page to a PNG via ``render_page_for_vision`` (2x, long edge capped)
    and sends it to Gemini's vision input.  Returns the concatenated plain-text
    transcript of all pages, separated by double newlines.

    Args:
        doc:    An open ``fitz.Document`` (PyMuPDF).  Must NOT be closed
                before this function returns.
        client: An initialised ``google.genai.Client`` instance.
        what:   What the cook sent, for the timeout sentence ("document", "photo").

    Returns:
        A non-empty string of extracted text. Raises ``AIServiceTimeoutError`` if
        every page failed and at least one timed out, ``RuntimeError`` if Gemini
        returned nothing useful for every page or a page failed for a reason that
        is not transient (naming the page), and ``JobCancelledError`` at once if
        the job was cancelled. A page lost to a transient failure (timeout, 5xx,
        429, dropped connection) after the retries is logged and left out.
    """
    pages = (render_page_for_vision(doc[page_num]) for page_num in range(doc.page_count))
    return extract_text_from_images(pages, client, count=doc.page_count, what=what)


def extract_text_from_images(
    images: Iterable[VisionImage],
    client: Any,
    *,
    count: int,
    what: str = "document",
) -> str:
    """Transcribe each image with one vision call and join the transcripts.

    ``images`` may be lazy: a page is rendered only when its turn comes, so a
    render failure surfaces from here as it always did. Each call carries
    VISION_TIMEOUT_SECS and the transient-error retry budget; a cancel stops the
    loop between pages and inside the retry ladder.
    """
    from google.genai import types as genai_types

    page_texts: List[str] = []
    timed_out = 0
    dropped: List[int] = []  # pages lost to a transient failure that outlived the retries
    for page_num, image in enumerate(images, start=1):
        job_signal.checkpoint()
        log.info(
            "Vision OCR page %d/%d: sending %sx%s %s, %s bytes.",
            page_num, count, image.width, image.height, image.mime_type, len(image.data),
        )
        try:
            response = _call_with_retry(
                client,
                model=GEMINI_MODEL,
                contents=[
                    genai_types.Part.from_bytes(data=image.data, mime_type=image.mime_type),
                    VISION_PROMPT,
                ],
                config={"http_options": {"timeout": VISION_TIMEOUT_SECS * 1000}},
                what=f"Vision OCR page {page_num}/{count}",
            )
            page_text = (response.text or "").strip()
            if page_text:
                page_texts.append(page_text)
                log.info("Vision OCR page %d/%d: extracted %d chars.", page_num, count, len(page_text))
            else:
                log.warning("Vision OCR page %d/%d: empty response.", page_num, count)
        except (JobCancelledError, DailyQuotaExhaustedError):
            raise
        except Exception as exc:  # fail-loud.bare-except-ok: non-transient re-raises; transient is logged and listed
            if not _is_transient_vision_failure(exc):
                # A failure that would fail the same way again (a 4xx, a code bug) must
                # not leave a transcript silently missing this page.
                raise RuntimeError(
                    f"Gemini Vision could not read page {page_num} of {count} "
                    f"({type(exc).__name__}: {exc})."
                ) from exc
            if _is_deadline_error(exc):
                timed_out += 1
            dropped.append(page_num)
            log.warning("Vision OCR page %d/%d failed: %s", page_num, count, exc)

    if dropped and page_texts:
        log.warning(
            "Vision OCR: the transcript is missing page(s) %s of %d (the AI service was busy).",
            ", ".join(map(str, dropped)), count,
        )
    if not page_texts:
        if timed_out:
            raise AIServiceTimeoutError(ai_timeout_sentence(what))
        raise RuntimeError(
            "Gemini Vision returned no text for any page of the document. "
            "It may contain non-recipe imagery or be unreadable."
        )

    return "\n\n".join(page_texts)


#: How a tag is judged, in the one prompt every tagging path uses: the bulk
#: recategorise, the retag script and, since F-246, the import's TAG stage
#: (Cayenne Fix Roadmap F-205). It names no axis:
#: the axes are the cook's own, and one rule has to serve every one of them.
#: Before it, both prompts asked only for tags that "describe" or "apply to" a
#: recipe, and the model answered by what appeared anywhere in it: gnocchi was
#: tagged Egg for the eggs in its dough, minestrone Chicken for its stock.
TAGGING_RULES = """\
- A tag must be true of the dish as a whole, not of one ingredient in it or one step in making it.
- The test for every tag: would a cook browsing that tag expect to find this recipe there? If not, leave it off.
  * An ingredient that binds, enriches, seasons, garnishes, or makes the stock or sauce does not make
    the dish about that ingredient: eggs in a dough, chicken stock in a soup, butter in a sauce.
  * A step on the way does not name how the dish is cooked: browning meat before braising it,
    boiling pasta before baking it.
  * The same test leaves off a tag the whole dish fails: a soup made with chicken stock is not meat-free.
- Usually one tag per axis. Choose a second only when the dish belongs equally under both.
- An axis with no good answer stays empty, and an empty axis is one of the commonest right
  answers. Here is the mistake to watch for in yourself: an axis looks unanswered, so you reach
  for the nearest thing the recipe mentions and tag that. If the only candidate you can find on
  an axis is something the dish merely contains, or merely does on the way, then there is no
  answer on that axis and you return [] for it. Leaving it empty is the right answer, not a
  failure to find one.
- A tag listed as "A" (under "B") is a kind of B. Choose the most specific tag that fits,
  never together with a tag it is under."""


def _format_tag(tag: str, parents: Optional[Dict[str, str]] = None) -> str:
    """A tag as the prompts list it: quoted, with its parent when it is nested."""
    parent = (parents or {}).get(tag)
    return f'"{tag}" (under "{parent}")' if parent else f'"{tag}"'


# How much of an ingredient one mention in the directions uses (Cayenne's direction amounts
# design). One text, shared by REFINE's rule 2 and the re-tagging pass, so the two cannot drift.
_MENTION_USES = """   - Say how much of the ingredient each mention uses, as "use":
       * all  - the whole amount the ingredient line gives goes in here, at once. Only the FIRST
         time it does: later mentions of the same food ("drain the rice", "until the rice is
         done", "the butter mixture") are none.
       * an amount - the direction itself writes a quantity for this mention. The words are ONLY
         that quantity as written ("1/2 cup (60 g)", "2", "two tablespoons"), never the
         ingredient's name ("Add 1 cup peas": the words are "1 cup", not "1 cup peas"), and the
         use is the quantity as a decimal number and a unit: "0.5 cup", "60 g", "2" for a count.
         If the direction names the ingredient without writing a quantity beside it, the use is
         all, rest or none - never an amount, even when you know the line's amount.
       * rest - what is left after amounts the directions stated earlier: "the remaining flour",
         "the rest of the sugar". The words are the ingredient's name.
       * none - the ingredient is named but no amount follows from the text: "add more flour
         until sticky", "a bit more", "season with salt", "salt to taste", "Salt it", a share
         ("half the cider", "a third of the flour"), a rate ("1 teaspoon at a time", "2 per
         ball"), or a later mention of food already added.
   - When unsure, say "none". A missing number is safe; a wrong one is not.
   - Wrap only the ingredient's words, never "the", "your" or "of": "the flour" -> the words are "flour"."""


# Rule 5 of the REFINE prompt, templates over core.pans' vocabularies so they cannot drift. The
# shared part (_TINS_VOCAB = sizes + bake type) also builds the pans-only prompt; the token and
# bake_step bullets are REFINE's own, because they speak of tokenized_directions. Literal braces
# are doubled for str.format.
_TINS_SIZES = """\
   - "pans": every baking tin, pan, tray or dish the recipe names with a size, in order of first
     mention, ids pan_01, pan_02, ... One entry per size: "two 20cm sandwich tins" is ONE entry with
     "count": 2. "raw" is the recipe's words, copied exactly.
   - "shape": one of {shapes}. "family": one of {families}.
   - "family" stovetop: a frying pan, skillet, sauté pan, wok, paella pan, omelette or pancake pan,
     griddle, saucepan, pot or lidded casserole pot such as a Dutch oven, whether the recipe uses it
     on the hob or in the oven; a baking dish, even one called a casserole dish, is not stovetop.
   - A baking, ovenproof, gratin or casserole dish takes the family of its shape: rectangular
     traybake, square square, round round-cake, a pie plate, pie dish, pie pan or pie tin pie; a tart,
     flan or quiche tin tart. A pie dish named only by its capacity is pie, round, with capacity_ml.
     When the recipe offers a choice of tins or a range of sizes ("8-inch square or round",
     "9- or 10-inch springform"), list one tin: the first size and shape it names.
     A rectangle is traybake, never square: square only when its sides are equal (a 9 x 13-inch dish or
     pan is traybake).
   - A baking sheet, tray or roasting tin that only holds another tin or dish (the pie plate set on a
     baking sheet, a water bath, a tray to catch drips) is not listed; list a tray only when the item
     bakes directly on it.
   - "dims_mm": inside size in MILLIMETRES (inches x 25.4): "d" for a round, "l" and "w" for a
     rectangle, square or loaf; "depth" only when the recipe states it. Never guess a size.
   - "capacity_ml" only when the recipe names the tin by volume ("a 1.5 litre tin", "a 10-cup Bundt").
   - "catalog_hint" only for a tin the recipe names WITHOUT a size, from this list, else null:
     {hints}.
   - A tin with no size and none of those names ("a cake tin", "a baking dish") is not listed."""
_TINS_BAKE = """\
   - "filling_quote": the words of the step that puts a filling or topping into or onto a pastry or
     crumb crust (pours, spreads, spoons, divides or arranges a custard, mousse, gelatin, cream, fruit
     or meat filling in it), copied exactly from that step; null when no step does or there is no crust.
   - "bake_type": one of {bake_types}, or null. Decide by how the item is made, not by its name, and
     take the first that fits, in this order:
     1. pizza: a yeast-dough base baked flat under its toppings.
     2. cheesecake: a filling that is mostly soft cheese (cream cheese, ricotta, quark) set with eggs
        as it bakes; a no-bake cheesecake is null.
     3. a pie or tart, never a recipe for a crust or pastry alone (step 10): a pastry or crumb crust holds the
        filling, or a lid of pastry, a suet crust or mashed potato covers it. Only when the filling
        bakes in it: a filling cooked on the hob or set in the fridge, so that only the crust is baked
        (blind, or a crumb crust) or only a meringue is browned on top, is null and stops here, never pie-shell (banana cream, chiffon
        and banoffee pie, a curd or pastry cream spooned into a baked case). A sweet filling is never
        pie-savoury, whatever the crust (hot water, suet or shortcrust).
        pie-custard: the filling is mostly egg with milk or cream and sets as it bakes (custard tart,
        quiche, any savoury tart filled with eggs and cream, pumpkin and sweet potato pie), or is
        evaporated or condensed milk whisked with sugar and baked until set (Gypsy tart). A filling that
        is mostly meat is pie-savoury, never pie-custard, even when eggs bind it or are baked on top;
        bacon pieces in an egg-and-cream quiche filling stay pie-custard. pie-nut: a sugar-syrup, nut or frangipane
        filling (pecan pie, treacle tart, butter tart, Bakewell tart). pie-fruit: a sweet fruit filling
        (apple pie, mince pies, tarte tatin, sweet fruit galettes), sweet suet puddings and fruit-filled
        pastries (Sussex pond pudding, Eccles cakes, black bun), and fruit baked under a crumble, crisp or
        cobbler topping with no crust. pie-savoury: a savoury filling in or under pastry, a suet crust or
        mashed potato (meat and pot pies, pasties, empanadas, sausage rolls, beef Wellington, steak and
        kidney pudding, savoury tarts and galettes not filled with eggs and cream), and fish or meat under a mashed-potato lid (shepherd's,
        cottage and fish pie): a mashed-potato lid is not a topping. Never pie-savoury: a dish topped with cheese, sauce or breadcrumbs (lasagne,
        moussaka, enchiladas, gratins, aubergine parmigiana), or anything sweet. Pie-savoury is for a
        savoury filling only, and needs a crust or lid of pastry, suet or mashed potato (shepherd's, cottage and fish pie's mashed-potato
        lid counts). A filling rolled in tortillas, pasta or leaves, or packed into a loaf tin with no
        crust or lid (enchiladas, cannelloni, a nut roast wrapped in cabbage leaves, meatloaf), is null.
     4. custard: an egg-set liquid baked with no crust (baked custard, crème caramel, crème brûlée,
        bread and butter pudding, clafoutis, baked rice pudding).
     5. bread-enriched / bread-lean: risen with yeast or a sourdough starter. bread-enriched when the
        dough has egg, or more than a spoonful of butter, oil, sugar or milk (brioche, challah, buns,
        rolls, babka, stollen, yeast cakes); otherwise bread-lean (baguette, sourdough, ciabatta, pitta).
     6. batter-pudding / quick-bread: batter-pudding when a thin pouring batter of eggs, milk and flour,
        with no baking powder or soda, is poured into hot fat or a hot tin and puffs up in a hot oven
        (Yorkshire puddings, popovers, toad in the hole, Dutch baby), whatever it is called; otherwise
        quick-bread: a bread, loaf, muffin or scone raised with baking powder or soda (banana bread,
        muffins, scones, soda bread, cornbread).
     7. butter-cake: a cake raised with baking powder or soda, its fat creamed, melted or oil (layer,
        pound, Bundt, loaf, fruit, carrot, gingerbread and upside-down cakes, cupcakes, steamed sponge
        puddings). A creamed cake
        is butter-cake even when it is called a sponge (Victoria sponge).
     8. sponge: a cake risen by eggs whisked to a foam, with little or no fat (génoise, Swiss roll,
        fatless sponge, angel food, chiffon). A meringue, pavlova or dacquoise (egg whites beaten with
        sugar, no flour), even baked in cake tins as layers, is never sponge: null.
     9. bar: a batter or dough baked in one pan and cut into pieces (brownies, blondies, flapjacks,
        shortbread slices).
     10. pie-shell: a recipe for a pie or tart crust alone (pastry or a crumb crust, baked empty or not
        baked); other pastry or dough alone is null. The recipe's whole result is an empty crust for
        another recipe to fill. If the recipe also makes anything that goes into the crust (a custard,
        mousse, gelatin or cream filling, fruit, meat), it is never pie-shell: step 3 decides it, and a
        pie whose filling is not baked is null (banana cream, chiffon, mango and banoffee pie). Puff pastry rounds or sheets baked flat to be stacked with
        cream and fruit into a torte (Friesentorte, mille-feuille) are not a pie or tart crust: null.
     null: anything else, including roast meat, casseroles, cookies baked as separate pieces,
     meringues and pavlova, granola, crackers, and anything cooked on the hob."""  # noqa: E501 -- prompt text: wrapping it changes what the model reads
_YIELD_RULES = """\
   - "yield_spec": how the recipe's yield is measured. First decide the kind, one of {kinds}, by one
     test, in this order:
     1. component: the recipe's whole result goes into or onto another recipe (a pie or tart crust alone,
        a pizza dough with no toppings, a crumb base alone). Its yield is an area: the tin it names, or
        the count and diameter it states ("4 × 30 cm", "two 12-inch rounds" -> count 2, diameter_mm 305)
        as "area" when a dough names no tin: "noun" is "round" unless the recipe says otherwise. Never a weight.
        A crust or dough that names neither a tin nor a size is still a component, with area null.
     2. pieces: an end recipe eaten by the piece (free-form loaves, rolls, baguettes, bagels, naan, pitta,
        tortillas, hand pies, pasties, topped free-form pizzas): "pieces" holds the count and the size the
        recipe states ("divide into two 450 g pieces", "8 balls of 90 g"); a size it does not state is null.
        "noun" is the thing itself in the singular ("loaf", "roll", "bagel", "pasty", "pizza", "galette"),
        never "serving", "piece" or "slice" when the recipe names the thing. "count" is how many of the
        thing the recipe makes: a galette or free-form tart is usually 1, however many it serves; a
        topped pizza's count is the pizzas, its size their diameter ("two 12-inch pizzas" -> count 2,
        diameter_mm 305). "weight_g" only when the recipe states each piece's weight ("divide into 8 ×
        90 g"); "diameter_mm" only when it states a width ("roll into 20 cm rounds"); never derive either
        from the ingredients.
        Galettes, free-form tarts, crostatas, individual pies, hand pies, pasties, turnovers and sausage
        rolls are pieces. A topped pizza baked on a stone, steel, tray or sheet, or free-form, is pieces.
     3. servings: everything else, cakes, tin loaves, filled pies, quiches included. Cookies, biscuits,
        muffins, cupcakes, scones, brownies, bars and traybakes are servings (they are counted, "Makes 24
        cookies"), never pieces. So is a pizza baked in a deep pan or skillet (Detroit, Sicilian, deep-dish).
     "container": present when the recipe makes a pastry or dough container or lid (a component, or a
     filled pie, tart, quiche, pot pie, crumble or cobbler): which of base, sides and top the method
     makes ("line the plate" is a base with sides; "cover with the second round" is top full; "weave a
     lattice" is top lattice; "scatter the crumble over" is top crumble; a pot pie with only a lid is base
     false, sides none, top full; a crust or pastry recipe that makes a double crust, a lid, two rounds or
     "top and bottom crusts" is top full, even when it says so only in its yield words, "Enough for double
     crust for a standard pie plate"; a crust for an open pie or tart shell is top none), the pastry type by its making, one of {pastry} (cold fat rubbed into
     flour: shortcrust; with sugar and egg: sweet-shortcrust; layered or folded with butter: puff; fat
     melted in boiling water: hot-water; suet: suet; a yeast dough stretched flat: pizza-dough; crumbs and
     butter pressed: crumb; filo sheets: filo), "sides" one of {sides}, "top" one of {tops}, "thickness"
     one of {thicknesses}: standard unless the recipe states a thickness, then the nearest of thin,
     standard, thick; "component_lines" the 1-based positions in INGREDIENTS of the
     crust's or dough's lines and "topping_lines" of a crumble, streusel or pizza topping (a
     crumble, streusel or crisp topping's lines are topping_lines, never component_lines);
     a crumble, crisp or streusel scattered over fruit or a filling is a topping, never a crumb crust:
     top crumble, base false unless the method also lines the dish, and pastry crumb only for crumbs and
     butter pressed into the dish as a base; every other line
     is filling and is not listed. A recipe with no container: null.
     Examples: a double-crust apple pie -> servings, container base true, sides full, top full, shortcrust;
     a pâte sucrée tart shell -> component, sides short, top none, sweet-shortcrust; a boule ->
     pieces 1 × 900 g; a pizza dough for four -> component, area 4 × 300 mm, pizza-dough; a pot pie with a
     puff lid -> servings, container base false, sides none, top full, puff;
     an apple crumble -> servings, container base false, sides none, top crumble, its crumble's lines
     topping_lines; a graham cracker crust in a 9-inch pie plate -> component, base true, sides full,
     top none, crumb; a stew -> servings, no container."""  # noqa: E501 -- prompt text: wrapping it changes what the model reads
# REFINE writes its own ingredient list, so it is told which list the positions count in.
_YIELD_REFINE_NOTE = """\
   - In "yield_spec", INGREDIENTS is the structured_ingredients list you output: count every entry in it,
     headings included, from 1."""
_TINS_VOCAB = _TINS_SIZES + "\n" + _TINS_BAKE
_TINS_TOKEN = """\
   - In the directions, wrap the words naming each listed tin in a tin token {{{{pan_01|words}}}},
     copying the words exactly: "Grease two 20cm sandwich tins" -> "Grease {{{{pan_01|two 20cm sandwich tins}}}}".
     Wrap the first mention in each step only."""
_TINS_STEP = """\
   - "bake_step": the 0-based position in tokenized_directions (the first step is 0, not 1) of the
     step that bakes the main item, or null."""
_TINS_RULES = "\n".join((_TINS_SIZES, _TINS_TOKEN, _TINS_BAKE, _TINS_STEP, _YIELD_RULES, _YIELD_REFINE_NOTE))
_TINS_FILL = dict(
    shapes=", ".join(PAN_SHAPES),
    families=", ".join(PAN_FAMILIES),
    hints=", ".join(HINT_KEYS),
    bake_types=", ".join(BAKE_TYPES),
    kinds=", ".join(YIELD_KINDS),
    pastry=", ".join(PASTRY_TYPES),
    sides=", ".join(SIDES),
    tops=", ".join(TOPS),
    thicknesses=", ".join(THICKNESSES),
)
_YIELD_RULES_TEXT = _YIELD_RULES.format(**_TINS_FILL)
_TINS_VOCAB_TEXT = _TINS_VOCAB.format(**_TINS_FILL)
_TINS_RULES_TEXT = _TINS_RULES.format(**_TINS_FILL)


# One text for both asks of the measure facts: REFINE's, and the ask of stored lines (Cayenne's measure
# facts design, 2026-11-29). Only scripts/measure_benchmark.py reaches it until it passes; a change to it
# needs a recorded score (config/architecture/measure_benchmark.json). It states no unit's size.
_MEASURE_RULES = """\
   - "measure_food": the food the line measures, in the line's own words, without its amount, its unit,
     its size or how it is cut or kept: "1 cup sliced almonds" -> "almonds"; "2 large onions, diced" ->
     "onions"; "1 tbsp lemon zest" -> "lemon zest". Copy words from the line; never use a word it does not write.
   - "measure_form": the line's own words for how the food is cut, kept, packed or sized, when that changes
     what it weighs: "sliced", "melted", "packed", "large". Null for the food as it is bought.
   - "also_each": for a line that counts things and also states a measure. "each" when that measure is one
     item's ("2 (5-pound) chickens"), "total" when it is all of them together ("2 onions, about 300 g in
     all"), "unknown" when the words do not settle it. Null for a line with no second measure, and for a
     line measured by weight or volume.
   - "g_per_ml": for EVERY line measured by weight or volume, the grams in one millilitre of the food in the
     form the line gives it, as a cook fills a measure with it: spooned, not pressed down, unless the line
     says "packed". Liquids too. Work it out from what you know of that food, not from a food like it:
     flours, sugars, nuts and cheeses differ from one another, and so do a food's forms. Null for a line
     that counts things.
   - "g_each": for EVERY line that counts things and states how many, the grams of ONE of what it counts, in
     the form and size the line gives: one onion for "2 onions", one clove for "3 cloves garlic", one slice
     for "4 slices bread". The edible part as a recipe uses it. Null for a line measured by weight or
     volume, for a line with no amount, and where a weight makes no sense ("1 pinch salt", "1 recipe pastry").
   - An unsure figure is better than none: give your best estimate, and never answer null only because you
     are unsure."""  # noqa: E501 -- prompt text: wrapping it changes what the model reads
# The benchmark's other phrasing: a figure with fewer leading noughts, under its own field name.
_MEASURE_RULES_PER_100_ML = _MEASURE_RULES.replace(
    '"g_per_ml": for EVERY line measured by weight or volume, the grams in one millilitre of the food in the',
    '"g_per_100_ml": for EVERY line measured by weight or volume, the grams in 100 millilitres of the food in the',
)


class MeasureAnswer(BaseModel):
    """The model's facts for one line. Each field is asked for, and null when the line has none."""

    index: int = Field(description="The line's number in LINES.")
    measure_food: Optional[str] = Field(description="The food the line measures, in the line's own words.")
    measure_form: Optional[str] = Field(
        description="The line's own words for a cut, state, packing or size that changes the weight."
    )
    also_each: Optional[str] = Field(
        description='"each", "total" or "unknown" for a counted line with a second measure.'
    )
    g_per_ml: Optional[float] = Field(description="The food's density, for a line measured by weight or volume.")
    g_each: Optional[float] = Field(description="Grams of one of what the line counts.")


class MeasureAnswers(BaseModel):
    answers: List[MeasureAnswer] = Field(description="One answer for each line, in order.")


def _measure_rules(per_100_ml: bool) -> str:
    return _MEASURE_RULES_PER_100_ML if per_100_ml else _MEASURE_RULES


def _density_field(name: str, per_100_ml: bool) -> str:
    return "g_per_100_ml" if per_100_ml and name == "g_per_ml" else name


def _ask_per(schema: dict, per_100_ml: bool) -> dict:
    """``schema``, an object's, with the density's field named as the phrasing names it."""
    return {
        **schema,
        "properties": {_density_field(n, per_100_ml): f for n, f in schema["properties"].items()},
        "required": [_density_field(n, per_100_ml) for n in schema["required"]],
    }


def build_measures_prompt(lines: Sequence[str], *, per_100_ml: bool = False) -> str:
    """The prompt asking the measure facts of stored ingredient lines, numbered from 0."""
    numbered = "\n".join(f"{n}: {line}" for n, line in enumerate(lines))
    return (
        "You are a culinary data refiner. Answer for each ingredient line below, each on its own; the lines "
        'are not one recipe. Give one answer for every line, in order, with its number in "index".\n\n'
        f"RULES:\n{_measure_rules(per_100_ml)}\n\nLINES:\n{numbered}\n"
    )


def _measures_schema(*, per_100_ml: bool = False) -> dict:
    schema = _schema_for_gemini(MeasureAnswers)
    schema["$defs"]["MeasureAnswer"] = _ask_per(schema["$defs"]["MeasureAnswer"], per_100_ml)
    return schema


def ask_measures(
    lines: Sequence[str],
    client: Any,
    *,
    per_100_ml: bool = False,
    limiter: Optional["GlobalRateLimiter"] = None,
) -> Dict[int, Dict[str, object]]:
    """The model's facts for each of ``lines``, by its index, under the names core.measure_facts checks.

    Read by hand, so one bad field costs that field and one bad answer that answer. A line with no
    usable answer is absent; the first of two answers counts. The density is grams per millilitre
    whichever phrasing asked.

    Raises:
        Whatever ``_call_with_retry`` raises. ValueError: the reply is empty, is not JSON, or holds
        no list of answers.
    """
    response: Any = _call_with_retry(
        client,
        model=GEMINI_MODEL,
        contents=build_measures_prompt(lines, per_100_ml=per_100_ml),
        config={
            "response_mime_type": "application/json",
            "response_json_schema": _measures_schema(per_100_ml=per_100_ml),
        },
        what="Measures",
        limiter=limiter,
    )
    if not response.text or not response.text.strip():
        raise ValueError("Measures reply was empty")
    reply = json.loads(response.text)  # JSONDecodeError is a ValueError
    answers = reply.get("answers") if isinstance(reply, dict) else None
    if not isinstance(answers, list):
        raise ValueError("Measures reply held no list of answers")
    found: Dict[int, Dict[str, object]] = {}
    for answer in answers:
        index = answer.get("index") if isinstance(answer, dict) else None
        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(lines):
            continue
        found.setdefault(index, read_measures(answer, per_100_ml=per_100_ml))
    return found


def read_measures(answer: Dict[str, Any], *, per_100_ml: bool = False) -> Dict[str, object]:
    """One line's answer, from either ask, under the names core.measure_facts checks."""

    def number(name: str) -> Optional[float]:
        raw = answer.get(name)
        return None if isinstance(raw, bool) or not isinstance(raw, (int, float)) else raw

    def text(name: str) -> Optional[str]:
        raw = answer.get(name)
        return raw if isinstance(raw, str) else None

    density = number(_density_field("g_per_ml", per_100_ml))
    return {
        "food": text("measure_food"),
        "form": text("measure_form"),
        "also_each": text("also_each"),
        "g_per_ml": density / 100 if per_100_ml and density is not None else density,
        "g_each": number("g_each"),
    }


def build_refine_prompt(
    raw_recipe: object,
    source_host: Optional[str],
    *,
    measures: bool = False,
    per_100_ml: bool = False,
) -> str:
    """The Pass-2 prompt: structured ingredients, fat tokens and the source system.

    It asks for no tags: the TAG stage tags one axis per call (Cayenne Fix Roadmap F-246).

    ``SOURCE HOST`` sits before ``RAW RECIPE:`` because the golden replay keys a refine call by the
    text after that marker (tests/goldens/golden_client.py).

    ``measures`` adds the measure rules and nothing else; only the measure benchmark asks for it.
    """
    measure_rules = f"\n\n6. MEASURES:\n{_measure_rules(per_100_ml)}" if measures else ""
    return f"""
You are a culinary data refiner. Transform this raw recipe into the structured Cayenne format.

RULES:
1. STRUCTURED INGREDIENTS:
   - Assign each entry a unique ID (ing_01, ing_02, etc.).
   - Extract numeric "amount", "unit" (null if unitless), and "name".
   - "fallback_string" is the original full line, unchanged.
   - Every line of the ingredients list gets exactly one entry, in the order the lines appear,
     and "line_index" is that line's 0-based position in the RAW RECIPE ingredients list.
   - "kind": "heading" for a line that names a part of the recipe and lists nothing to buy:
     "For the sauce:", "PUDDING", "To serve:", "Garnish", a bold phase such as "**Phase 1**".
     "kind": "ingredient" for every other line, including a food with no amount
     ("Butter for greasing", "Salt to taste", "To serve: crusty bread").
   - A heading has "name" set to its words without emphasis or a trailing colon, "fallback_string"
     the line unchanged, and "amount", "unit", "converted_amount", "converted_unit", "state" null.
     Number headings in the same ing_01, ing_02 sequence as ingredients.
   - STATE: for every ingredient with an amount and a volume or weight unit, say whether it is
     "liquid" - pourable as the recipe uses it: water, milk, cream, stock, oil, wine, juice,
     vinegar, honey, syrup, melted butter - or "solid" - everything else, including flour,
     sugar, salt, cold butter, chopped vegetables and meat. Put it in "state". Leave "state"
     null when the line has no amount or its unit is neither a volume nor a weight.
     Use the state when you compute the conversion below.
   - DUAL MEASURES: when a line states two measures ("1 cup (240 g) flour", "250g/2 cups flour",
     "1 ounce (about 1/3 packed cup) grated pecorino"), the FIRST measure the writer gives is
     "amount" and "unit". When the second is the other kind (a weight beside a volume, or a volume
     beside a weight), put it in "converted_amount" and "converted_unit" exactly as the line writes
     it and set "is_ai_converted" to false. When both are the same kind ("1 pound (450g)"), the
     second is not structured: apply the CONVERSION rule below.
   - CONVERSION: for a line with one measure, give the equivalent in the OTHER measure, in grams or
     millilitres only: a weight for a volume ("1 cup" flour -> 120, "g"), a volume for a weight
     ("150 g" flour -> 300, "ml"). Never answer in cups, spoons, ounces or pints. Put it in
     "converted_amount" and "converted_unit" and set "is_ai_converted" to true. Leave
     "converted_amount" and "converted_unit" null and "is_ai_converted" false when the line
     states no amount ("salt to taste") or its unit is neither a volume nor a weight ("3 eggs",
     "a pinch").
     Sizes for older British measures: gill = 142 ml (a US gill = 118 ml); teacup = 142 ml; breakfast cup = 227 ml; dessertspoon = 10 ml; stone = 14 lb; dram = 1/16 oz (a weight).
   - Never change a number or a unit the line writes: "amount" and "unit" are the line's own.
   - amount: the numeric quantity. Use null - never 0 - when the source states no
     amount ("salt to taste", "a pinch of nutmeg"). A zero would be read as a real
     measurement of nothing.

2. TOKENIZED DIRECTIONS:
   - Rewrite each direction with Fat Tokens: {{{{ingredient_id|words|use}}}}. Copy the direction
     exactly; replacing every token with its words must give back the direction as written.
{_MENTION_USES}
   - Examples:
       "Whisk together the flour and salt" -> "Whisk together the {{{{ing_01|flour|all}}}} and {{{{ing_03|salt|all}}}}"
       "Add about 1/2 cup (60 g) flour" -> "Add about {{{{ing_02|1/2 cup (60 g)|0.5 cup}}}} flour"
       "Add the remaining flour" -> "Add the remaining {{{{ing_02|flour|rest}}}}"
       "Add more flour until sticky" -> "Add more {{{{ing_02|flour|none}}}} until sticky"
   - TEMPERATURES: wrap every temperature a direction states - an oven, a grill, frying oil, sugar,
     water, proving, a core temperature ("until the centre reads 63°C"), a fridge or a freezer - in a
     temperature token {{{{temp:VALUE|words}}}}. The words are the direction's own, copied exactly,
     and the whole run when it gives one setting several ways: "180°C/160°C fan/gas mark 4" is ONE
     token. VALUE is what the writer meant, in the writer's own unit:
       * the figure: a number and C or F ("180C", "350F"), or a Gas Mark ("gas4", "gas0.5", "gas0.25");
       * then ",oven" when it is an oven setting (bake, roast, preheat, a described oven);
       * then ",fan=160C" (or F) when the writer also gives the fan-oven figure;
       * "fan=160C" alone when the writer gives only a fan-oven figure.
       * ",core" (and nothing else after the figure) when it is the food's internal temperature,
         the doneness check: "until the centre reads 200°F", "an internal temperature of 93°C".
     A number with no unit ("bake at 180") or a described oven: decide from the recipe and its
     SOURCE SYSTEM; a described oven is slow 150C, moderate 180C, hot 220C, very hot 230C, each
     with ",oven". Never wrap a range ("170-180°C") or words with no figure ("room temperature",
     "warm", "lukewarm").
   - Examples:
       "Preheat the oven to 350°F" -> "Preheat the oven to {{{{temp:350F,oven|350°F}}}}"
       "Bake at 180°C/160°C fan/gas mark 4" -> "Bake at {{{{temp:180C,oven,fan=160C|180°C/160°C fan/gas mark 4}}}}"
       "Heat the oil to 180C" -> "Heat the oil to {{{{temp:180C|180C}}}}"
       "Bake in a moderate oven" -> "Bake in a {{{{temp:180C,oven|moderate oven}}}}"
       "Bake until it reads 93°C in the centre" -> "Bake until it reads {{{{temp:93C,core|93°C}}}} in the centre"

3. PHASES:
   - If the raw recipe groups its ingredients or directions into phases,
     stages, or days (a bold heading entry such as "**Phase 1**", "**Day 1**",
     "**Soaker**"), keep every one of those headings as its own entry, in
     place, in both lists.
   - A heading is not an ingredient: in the ingredients list it is an entry with "kind": "heading"
     (rule 1); in the directions it is a step whose text is the heading, with no fat tokens.
     Never put a heading's id in a fat token.
   - Do NOT flatten, merge, renumber, or drop a phase. The reader must still
     be able to tell where one session ends and the next begins.

4. SOURCE SYSTEM:
   - "source_uom_system_detected": the measuring system the writer used, exactly one of "US",
     "UK", "EU", "AU", "Imperial", judged only from evidence in the RAW RECIPE or the SOURCE HOST:
       * a size the recipe states for a unit: "1 cup (240 ml)" or "(237 ml)" is US; "1 cup (250 ml)"
         is a metric cup (UK, EU or AU); "1 tbsp (20 ml)" is AU; "1 pint (568 ml)" or a 20 fl oz
         pint is Imperial;
       * the pre-metric British measures: "breakfast cup", "teacup" or "stone" as a measure, or "gill" when nothing points to the US, is Imperial; "dessertspoon" alone is not evidence (modern UK and Australian recipes still use it);
       * a statement about the measures ("Australian standard measures", "US cup measures");
       * the SOURCE HOST: .co.uk is UK, .com.au is AU, .co.nz is UK (New Zealand's measures are UK
         Metric's);
       * spelling and ingredient names only one country uses ("caster sugar", "plain flour" and
         "double cream" are UK; "all-purpose flour" and "heavy cream" are US).
     Grams printed beside cups are not evidence: American writers print them too.
   - "source_uom_system_evidence": the words you relied on, quoted exactly from the RAW RECIPE, or
     the SOURCE HOST exactly as given. One short quote.
   - Leave both null when nothing above applies.

5. TINS AND BAKING:
{_TINS_RULES_TEXT}{measure_rules}

SOURCE HOST: {source_host or "none"}

RAW RECIPE:
{raw_recipe}
"""  # noqa: E501 -- prompt text: wrapping it changes what the model reads


def refine_json_schema() -> dict:
    """
    The schema REFINE's reply is held to: CayenneRefinement's, with additionalProperties
    stripped (the Gemini API rejects response_schema when Pydantic emits them for Dict
    types) and without ``grid_categories``, whose description asked the model to
    classify against axes the prompt no longer gives it (Cayenne Fix Roadmap F-246).
    """
    json_schema = _schema_for_gemini(CayenneRefinement)
    json_schema["properties"].pop("grid_categories", None)
    # Set by refine() from check_yield, never by the model.
    json_schema["properties"].pop("yield_checked", None)
    return schema_without_client_fields(json_schema)


def refine_measures_schema(*, per_100_ml: bool = False) -> dict:
    """``refine_json_schema`` with the fact fields on each ingredient, for the measure benchmark."""
    json_schema = refine_json_schema()
    facts = _ask_per(_schema_for_gemini(MeasureAnswer), per_100_ml)
    line = json_schema["$defs"]["StructuredIngredient"]
    for name, field in facts["properties"].items():
        if name != "index":
            line["properties"][name] = field
            line["required"].append(name)
    return json_schema


def measure_hash() -> str:
    """What the model is sent about measures: the rules, and the fact fields of both asks' schemas, in
    order. config/architecture/measure_benchmark.json holds the hash its scores are of."""

    def facts(line: dict) -> list:
        fields = MeasureAnswer.model_fields.keys() - {"index"}
        return [[name, field, name in line["required"]] for name, field in line["properties"].items() if name in fields]

    sent = [
        _MEASURE_RULES,
        facts(refine_measures_schema()["$defs"]["StructuredIngredient"]),
        facts(_measures_schema()["$defs"]["MeasureAnswer"]),
    ]
    return hashlib.sha256(json.dumps(sent, ensure_ascii=False).encode("utf-8")).hexdigest()


def refine_recipe_for_cayenne(
    raw_recipe: object,
    client,
    source_host: Optional[str] = None,
    *,
    limiter: Optional["GlobalRateLimiter"] = None,
) -> Optional[CayenneRefinement]:
    """
    Post-processing pass to convert raw text recipe into high-fidelity Cayenne data.

    Combines Fat Token generation and UOM conversion into a single LLM call
    (Pass 2). It no longer categorises: offered every axis at once, the model
    filled an empty axis with the nearest ingredient (Cayenne Fix Roadmap F-246),
    so the TAG stage asks one axis per call.

    Args:
        raw_recipe:        The raw RecipeExtraction object from Pass 1.
        client:            Initialised Gemini client.
        source_host:       The recipe's source host (core.citation.host_of), or None — the prompt's
                           only evidence outside the recipe text.
        limiter:           Takes a slot for each retry (F-109; see _call_with_retry). The
                           caller takes the first request's.

    Returns:
        The refinement, or None when Gemini's reply is empty.

    Raises:
        Whatever ``_call_with_retry`` raises once its retries are spent (the API's
        own error types, AIServiceTimeoutError, DailyQuotaExhaustedError,
        JobCancelledError), unchanged: the pipeline's second pass
        (``_worth_a_second_pass``) reads the type to decide whether a busy chunk is
        worth another try, and a None in its place would hide it.
        ValueError: the reply is not JSON or does not match the schema; the
        message names the recipe and the parse error is its cause.
    """
    schema = CayenneRefinement
    prompt = build_refine_prompt(raw_recipe, source_host)
    json_schema = refine_json_schema()
    response = _call_with_retry(
        client,
        model=GEMINI_MODEL,
        contents=prompt,
        config={
            "response_mime_type": "application/json",
            "response_json_schema": json_schema,
        },
        what="Cayenne refinement",
        limiter=limiter,
    )
    # response_json_schema does not auto-parse; we get raw JSON text.
    if not response.text or not response.text.strip():
        log.error("Cayenne refinement failed: Gemini returned empty response")
        return None
    try:
        raw_data = json.loads(response.text)
        # REFINE asks for no tags (F-246); a reply that carries some anyway, or a
        # recording made before the change, must not leak them past the TAG stage.
        return schema.model_validate(raw_data).model_copy(update={"grid_categories": {}})
    except ValueError as e:  # json.JSONDecodeError and pydantic's ValidationError
        name = getattr(raw_recipe, "name", None) or "a recipe"
        log.error("Cayenne refinement reply for '%s' could not be parsed: %s", name, e)
        raise ValueError(f"Cayenne refinement reply for '{name}' could not be parsed: {e}") from e


def build_mentions_prompt(ingredients: List[StructuredIngredient], steps: List[str]) -> str:
    """The re-tagging prompt (Cayenne's direction amounts design): a recipe already refined, its
    ingredient lines with their ids, and its raw steps. The answer is quotes, not rewritten text, so
    ``core.fat_tokens.splice_mentions`` can place each token where its words are and the steps keep
    every word they had."""
    lines = "\n".join(
        f"  {i.id}: (heading) {i.fallback_string}" if i.kind == "heading" else f"  {i.id}: {i.fallback_string}"
        for i in ingredients
    )
    numbered = "\n".join(f"  {n}. {text}" for n, text in enumerate(steps, start=1))
    return f"""
You are a culinary data refiner. For the recipe below, find every mention of an ingredient in the
directions and say how much of that ingredient each mention uses.

RULES:
   - Report the mentions of each step in the order they appear in it.
   - "quote" is the mention's words, copied character for character from that step.
   - "context" is the quote with about five words around it, copied character for character from
     the step, so two mentions with the same words can be told apart.
   - "ingredient_id" is the id of the ingredient line the words refer to.
   - A heading step ("**Phase 1**") has no mentions.
   - A heading line is never a mention: no "ingredient_id" may name a line marked (heading).
{_MENTION_USES}
   - Examples, as step text -> quote, context, use:
       "Whisk together the flour and salt" -> "flour", "Whisk together the flour and", all;
                                              "salt", "the flour and salt", all
       "Place the butter and sugar in a bowl" -> "butter", "Place the butter and sugar", all;
                                                 "sugar", "butter and sugar in a bowl", all
       "Heat 1 tablespoon of the oil" -> "1 tablespoon", "Heat 1 tablespoon of the oil", "1 tablespoon"
       "Add about 1/2 cup (60 g) flour; add more flour until sticky"
           -> "1/2 cup (60 g)", "Add about 1/2 cup (60 g) flour", "0.5 cup";
              "flour", "add more flour until sticky", none
       "Add the remaining flour" -> "flour", "Add the remaining flour", rest

INGREDIENTS:
{lines}

DIRECTIONS:
{numbered}
"""


def tag_direction_mentions(
    ingredients: List[StructuredIngredient],
    steps: List[str],
    client,
    *,
    limiter: Optional["GlobalRateLimiter"] = None,
) -> List[DirectionMention]:
    """Every ingredient mention in ``steps`` with its use, from one Gemini call. Raises on failure:
    the caller (a backfill) decides whether a recipe it could not tag is skipped or retried."""
    response = _call_with_retry(
        client,
        model=GEMINI_MODEL,
        contents=build_mentions_prompt(ingredients, steps),
        config={
            "response_mime_type": "application/json",
            "response_json_schema": _schema_for_gemini(DirectionMentions),
        },
        what="Direction mentions",
        limiter=limiter,
    )
    if not response.text or not response.text.strip():
        raise RuntimeError("tag_direction_mentions(): Gemini returned an empty response")
    return DirectionMentions.model_validate(json.loads(response.text)).mentions


def build_temperatures_prompt(steps: List[str], source_system: Optional[str]) -> str:
    """The temperature backfill's prompt (Cayenne oven temperatures design): steps the deterministic
    splice could not settle - a bare figure, or a described oven. The answer is quotes, placed by
    ``core.temperatures.place_temperature_mentions``, so no word of a step changes."""
    numbered = "\n".join(f"  {n}. {text}" for n, text in enumerate(steps, start=1))
    return f"""
You are a culinary data refiner. Find every temperature these recipe directions state that is not
already written with its unit, and say what the writer meant.

RULES:
   - Report every temperature figure with no C or F after it ("bake at 180", "350 degrees", "375°",
     "a 400° oven", "preheat to 425") and every described oven ("a moderate oven", "a hot oven"). A
     degree sign alone is not a unit. Skip anything inside {{{{ }}}} and any figure already followed
     by C, F, Celsius or Fahrenheit.
   - "quote" is the words to wrap, copied character for character from that step; "context" is the
     quote with about five words around it, copied the same way.
   - "value" is what the writer meant, in the writer's unit: a number and C or F ("180C", "350F"),
     then ",oven" when it is an oven setting. Decide the unit from the SOURCE SYSTEM and the figure:
     US recipes write Fahrenheit; UK, EU and AU recipes write Celsius; an oven figure above 260 is
     Fahrenheit. A described oven is slow 150C, moderate 180C, hot 220C, very hot 230C, each with ",oven".
   - Never report a range ("170-180"), an angle ("turn it 90°"), a time, a weight, a size or a count.
   - An oven, grill or baking figure is always reported, even when the unit must be inferred.

SOURCE SYSTEM: {source_system or "unknown"}

DIRECTIONS:
{numbered}
"""


def tag_temperatures(
    steps: List[str],
    source_system: Optional[str],
    client,
    *,
    limiter: Optional["GlobalRateLimiter"] = None,
) -> List[TemperatureMention]:
    """Every unit-less temperature in ``steps``, from one Gemini call. Raises on failure: the backfill
    decides whether a recipe it could not ask about is skipped."""
    response = _call_with_retry(
        client,
        model=GEMINI_MODEL,
        contents=build_temperatures_prompt(steps, source_system),
        config={
            "response_mime_type": "application/json",
            "response_json_schema": _schema_for_gemini(TemperatureMentions),
        },
        what="Temperatures",
        limiter=limiter,
    )
    if not response.text or not response.text.strip():
        raise RuntimeError("tag_temperatures(): Gemini returned an empty response")
    return TemperatureMentions.model_validate(json.loads(response.text)).mentions


def build_pans_prompt(steps: List[str], ingredients: List[str], source_system: Optional[str]) -> str:
    """The pans backfill's prompt (pan-aware scaling D22): the tins, bake type and baking step of a
    recipe already saved. The answer is quotes, placed by ``core.pans.place_pan_mentions`` and
    ``mark_core``, so no word of a step changes."""
    numbered = "\n".join(f"  {n}. {text}" for n, text in enumerate(steps, start=1))
    lines = "\n".join(f"  - {line}" for line in ingredients)
    return f"""
You are a culinary data refiner. Find the baking tins this recipe uses, what kind of bake it is,
and the internal temperatures its directions state.

RULES:
{_TINS_VOCAB_TEXT}
   - "bake_step": the number, as numbered in the DIRECTIONS below (1-based, like "step" below), of
     the step that bakes the main item, or null.
   - "mentions": for each listed tin, the first mention in each step: "step" (1-based, as numbered),
     "quote" (the words naming the tin, copied character for character from that step, same case and
     spacing), "context" (the quote with about five words around it, copied the same way) and "pan_id".
   - "core": each internal (probe, doneness) temperature figure a step states ("until the centre
     reaches 93°C", "internal temperature of 200F"), never an oven setting: "step" (1-based) and
     "quote", the words of the figure, copied character for character, same case and spacing.

SOURCE SYSTEM: {source_system or "unknown"}

INGREDIENTS:
{lines}

DIRECTIONS:
{numbered}
"""


_PANS_BAKE_STEP_DESC = "1-based number of the step that bakes the main item; null when nothing bakes."


def _with_bake_step_description(schema: Any) -> Any:
    """*schema* with every ``bake_step`` property described as the pans prompt asks for it."""
    if isinstance(schema, dict):
        return {
            k: (
                {n: ({**v, "description": _PANS_BAKE_STEP_DESC} if n == "bake_step" and isinstance(v, dict)
                     else _with_bake_step_description(v)) for n, v in val.items()}
                if k == "properties" and isinstance(val, dict)
                else _with_bake_step_description(val)
            )
            for k, val in schema.items()
        }
    if isinstance(schema, list):
        return [_with_bake_step_description(i) for i in schema]
    return schema


def tag_pans(
    steps: List[str],
    ingredients: List[str],
    source_system: Optional[str],
    client: Any,
    *,
    limiter: Optional["GlobalRateLimiter"] = None,
) -> PanAnswer:
    """The tins, bake type, baking step and core temperatures of one recipe, from one Gemini call.
    Raises on failure: the backfill decides whether a recipe it could not ask about is skipped."""
    response: Any = _call_with_retry(
        client,
        model=GEMINI_MODEL,
        contents=build_pans_prompt(steps, ingredients, source_system),
        config={
            "response_mime_type": "application/json",
            # RecipePan.edited and .removed are set by a person, never by the model.
            "response_json_schema": _with_bake_step_description(
                schema_without_client_fields(_schema_for_gemini(PanAnswer))
            ),
        },
        what="Pans",
        limiter=limiter,
    )
    if not response.text or not response.text.strip():
        raise RuntimeError("tag_pans(): Gemini returned an empty response")
    answer: PanAnswer = PanAnswer.model_validate(json.loads(response.text))
    # Asked 1-based, like mentions and core; PanAnswer.bake_step is 0-based (R-G).
    if answer.bake_step is not None:
        answer.bake_step = answer.bake_step - 1 if answer.bake_step >= 1 else None
    return answer


def build_yields_prompt(
    steps: Sequence[str],
    ingredients: Sequence[StructuredIngredient],
    pans: Sequence[RecipePan],
    bake_type: Optional[str],
    *,
    yield_text: Optional[str] = None,
) -> str:
    """The yields-only prompt (Cayenne yield kinds 11.3): how a saved recipe's yield is measured.
    INGREDIENTS are numbered 1-based over every structured ingredient, headings included and marked
    "(heading)", so the model's positions are the ones ``core.yields.check_yield`` maps to ids. The
    tins and bake type are given as stored, so the model need not re-derive them. ``yield_text`` is the
    recipe's own yield words ("Enough for double crust for a standard pie plate"), shown as a YIELD line
    when given (``core.yields.yield_text`` builds it from a stored row)."""
    lines = "\n".join(
        f"  {n}. " + ("(heading) " if ing.kind == "heading" else "") + ing.fallback_string
        for n, ing in enumerate(ingredients, start=1)
    )
    numbered = "\n".join(f"  {n}. {text}" for n, text in enumerate(steps, start=1))
    tins = "; ".join(p.raw for p in pans) or "none"
    yield_line = f"YIELD: {yield_text}\n\n" if yield_text else ""
    return f"""
You are a culinary data refiner. Decide how this recipe's yield is measured, and what pastry or dough
container it makes, if any.

RULES:
{_YIELD_RULES_TEXT}

Answer with the "yield_spec" object itself: its "kind", "container", "area" and "pieces" are the reply's
own fields.

TINS: {tins}

BAKE TYPE: {bake_type or "none"}

{yield_line}INGREDIENTS:
{lines}

DIRECTIONS:
{numbered}
"""


def tag_yield(
    steps: Sequence[str],
    ingredients: Sequence[StructuredIngredient],
    pans: Sequence[RecipePan],
    bake_type: Optional[str],
    client: Any,
    *,
    limiter: Optional["GlobalRateLimiter"] = None,
    yield_text: Optional[str] = None,
) -> YieldAnswer:
    """How one recipe's yield is measured, from one Gemini call. Raises on failure: the backfill decides
    whether a recipe it could not ask about is skipped. The answer's positions are unchecked; pass it
    through ``core.yields.check_yield`` with the same ingredients."""
    response: Any = _call_with_retry(
        client,
        model=GEMINI_MODEL,
        contents=build_yields_prompt(steps, ingredients, pans, bake_type, yield_text=yield_text),
        config={
            "response_mime_type": "application/json",
            "response_json_schema": schema_without_client_fields(_schema_for_gemini(YieldAnswer)),
        },
        what="Yield",
        limiter=limiter,
    )
    if not response.text or not response.text.strip():
        raise RuntimeError("tag_yield(): Gemini returned an empty response")
    return YieldAnswer.model_validate(json.loads(response.text))


def build_servings_prompt(title: str, ingredients: Sequence[str], directions: Sequence[str]) -> str:
    """The prompt asking how many people one batch of a recipe feeds."""
    steps = "\n".join(f"  {n}. {t}" for n, t in enumerate(directions, 1))
    lines = "\n".join(f"  - {i}" for i in ingredients)
    return (
        "Estimate how many servings this recipe makes: the number of people one batch comfortably feeds, "
        "or the number of items (cookies, slices) it yields. Answer with one whole number from 1 to 200.\n\n"
        f"TITLE: {title}\n\nINGREDIENTS:\n{lines}\n\nDIRECTIONS:\n{steps}\n"
    )


def estimate_servings(
    client: Any,
    title: str,
    ingredients: Sequence[str],
    directions: Sequence[str],
    *,
    limiter: Optional["GlobalRateLimiter"] = None,
) -> Optional[int]:
    """The model's estimate of a recipe's servings, or None.

    None, logged at WARNING, when the API call fails past its retries (an
    ``APIError`` or ``AIServiceTimeoutError``) or the reply is not a servings
    count from 1 to 200. Anything else — a code bug, a transport failure the
    retry does not know, a used-up daily quota, a cancel — propagates, so a
    permanently broken estimate is not mistaken for "no estimate".
    """
    try:
        response: Any = _call_with_retry(
            client,
            model=GEMINI_MODEL,
            contents=build_servings_prompt(title, ingredients, directions),
            config={
                "response_mime_type": "application/json",
                "response_json_schema": {
                    "type": "object",
                    "properties": {"servings": {"type": "integer"}},
                    "required": ["servings"],
                },
            },
            what="Servings",
            limiter=limiter,
        )
    except (genai_errors.APIError, AIServiceTimeoutError) as exc:
        log.warning("Servings estimate for '%s' failed: %s", title, exc)
        return None
    try:
        n = json.loads(response.text)["servings"]
    except (ValueError, KeyError, TypeError) as exc:  # not JSON, no "servings", not an object
        log.warning("Servings reply for '%s' could not be parsed: %s", title, exc)
        return None
    if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= 200:
        log.warning("Servings reply for '%s' was not a count from 1 to 200: %r", title, n)
        return None
    return n


class _RecipeTags(BaseModel):
    recipe_id: str
    tags: List[str] = Field(default_factory=list)


class _BatchCategorization(BaseModel):
    results: List[_RecipeTags] = Field(default_factory=list)


def build_categorize_batch_prompt(
    recipes: List[Dict[str, Any]],
    new_axes: Dict[str, List[str]],
    parents: Optional[Dict[str, str]] = None,
) -> str:
    """The bulk-recategorise prompt: several recipes against newly added tags only.

    The body columns are read through ``raw_body_column``, which raises on a
    double-encoded jsonb column rather than letting it through. Iterating a
    ``str`` yields characters, so a double-encoded ``ingredient_lines`` would
    put forty single-character "ingredients" in this prompt and the model would
    classify the result without complaint. That encoding is not hypothetical:
    all 786 rows in the live library once carried it on
    ``structured_ingredients``. The raise is the point -- a batch that cannot be
    described honestly is a batch for ``RecatWorker`` to record in ``skipped``.
    """
    from recipeparser.core.regen import raw_body_column  # noqa: PLC0415

    axes_text = "\n".join(
        f"- {axis}: {', '.join(_format_tag(t, parents) for t in tags)}" for axis, tags in new_axes.items()
    )
    recipes_text = "\n\n".join(
        f"RECIPE ID: {r['id']}\nTITLE: {r.get('title', '')}\n"
        "INGREDIENTS:\n" + "\n".join(f"  - {line}" for line in raw_body_column(r, "ingredient_lines")) + "\n"
        "DIRECTIONS:\n" + "\n".join(f"  {i + 1}. {s}" for i, s in enumerate(raw_body_column(r, "direction_steps")))
        for r in recipes
    )
    return f"""
You are a culinary classifier. The user has just added these tags to their taxonomy:
{axes_text}

For EACH recipe below, list which of the tags above it belongs under. Rules:
- Use ONLY tags from the list above, spelled exactly. Never invent a tag.
- Return an empty list when none fits.
- Return one result per recipe id, in any order.

TAGGING RULES:
{TAGGING_RULES}

RECIPES:
{recipes_text}
"""


def categorize_batch(
    recipes: List[Dict[str, Any]],
    new_axes: Dict[str, List[str]],
    client,
    parents: Optional[Dict[str, str]] = None,
    limiter: Optional["GlobalRateLimiter"] = None,
) -> Dict[str, List[str]]:
    """
    Categorise several recipes against the tags offered (spec 6.2).  Returns
    recipe_id -> tags.  Used by the bulk recategorise, ``scripts/retag_axis.py``
    and, since Cayenne Fix Roadmap F-246, the import's TAG stage, which offers
    one axis per call: the shape that scored 105/105 on 2026-10-03.  The prompt
    is the measured one, word for word, including its "just added" opening.
    ``limiter`` takes a slot for each retry, as REFINE's does (F-109).

    A well-formed reply with no matches is a normal, successful result: the
    model is told to prefer no tag to a doubtful one, so ``{}`` and empty tag
    lists are expected.

    Raises:
        Exception: whatever the Gemini call raises, and ValueError when the
            reply is empty or unparseable.  Failures MUST propagate.
            ``RecatWorker`` isolates every batch in its own try/except, counts
            the failure, and errors the job when more than 10% of batches fail
            (spec 6.4).  Swallowing them here and returning {} made that
            threshold dead code: a completely broken Gemini produced a job that
            finished status='done', progress_pct=100, recipe_count=0, telling
            the user their library had been recategorised when nothing was
            examined.
    """
    response = _call_with_retry(
        client,
        model=GEMINI_MODEL,
        contents=build_categorize_batch_prompt(recipes, new_axes, parents),
        config={
            "response_mime_type": "application/json",
            "response_json_schema": _schema_for_gemini(_BatchCategorization),
        },
        what="categorize_batch",
        limiter=limiter,
    )
    if not response.text or not response.text.strip():
        raise ValueError("categorize_batch: Gemini returned an empty response.")
    parsed = _BatchCategorization.model_validate(json.loads(response.text))
    return {r.recipe_id: list(r.tags) for r in parsed.results}
