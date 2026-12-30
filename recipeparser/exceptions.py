"""
Custom exceptions for the recipeparser package.

Library consumers can catch these programmatically; the CLI catches them and
prints a friendly message without a traceback.
"""
from typing import Literal, Optional


class RecipeParserError(Exception):
    """Base class for all recipeparser errors."""


class UnsupportedUploadError(RecipeParserError):
    """Raised when an upload is a kind of file Cayenne does not read; its text is the sentence shown to the cook."""


class UnknownReaderError(RecipeParserError):
    """Raised when a reader name is not one the import-format registry knows."""


class ConfigurationError(RecipeParserError):
    """Raised when required configuration (e.g. API key) is missing or invalid."""


class ProfileReadError(RecipeParserError):
    """A cook's profile could not be read, so their base language is unknown.

    The message is the sentence the cook sees; the cause is chained for the log.
    """

    def __init__(self) -> None:
        super().__init__("Your language setting could not be read. Try again later.")


class ClaimContractError(RecipeParserError):
    """A row a claim function returned lacks what that function promises (a Cayenne migration out of step)."""


class GeminiConnectionError(RecipeParserError):
    """Raised when the Gemini API is unreachable or returns an auth error."""


class UnreadableInputError(RecipeParserError):
    """A reader could not turn its input into text, before any model call.

    The message is a predicate about the input — "is password-protected.",
    "contains no readable text." — and never names the server's temp path, so
    the API can prefix the user's own filename or URL and show the result as
    the job's error message.
    """


class ArchiveTooLargeError(UnreadableInputError):
    """An archive holds more files, or unpacks to more, than the server will read (``io/readers/_archive.py``)."""


class EpubExtractionError(UnreadableInputError):
    """Raised when the EPUB file cannot be opened or parsed."""


class PdfExtractionError(UnreadableInputError):
    """Raised when the PDF cannot be opened, parsed, or fails pre-flight (e.g. no text layer, password-protected)."""


class ImageExtractionError(UnreadableInputError):
    """Raised when a photo cannot be opened as an image."""


class PaprikaExtractionError(UnreadableInputError):
    """Raised when a .paprikarecipes archive cannot be opened or holds no recipe."""


class MelaExtractionError(UnreadableInputError):
    """Raised when a Mela export (.melarecipes) or recipe (.melarecipe) cannot be read or holds no recipe."""


class JsonLdExtractionError(UnreadableInputError):
    """Raised when a schema.org Recipe JSON-LD file cannot be read or holds no recipe."""


class RecipeKeeperExtractionError(UnreadableInputError):
    """Raised when a Recipe Keeper export (.zip) cannot be read or holds no recipe."""


class PlanToEatExtractionError(UnreadableInputError):
    """Raised when a Plan to Eat export (.csv) cannot be read or holds no recipe."""


class CopyMeThatExtractionError(UnreadableInputError):
    """Raised when a Copy Me That export (.zip) cannot be read or holds no recipe."""


class CroutonExtractionError(UnreadableInputError):
    """Raised when a Crouton export (.zip) or recipe (.crumb) cannot be read or holds no recipe."""


class UrlFetchError(UnreadableInputError):
    """Raised when a page cannot be fetched, fetched but holds no text, or
    fetched but is a bot-protection challenge page rather than the article.

    ``kind`` says which of two causes a lost picture's code needs to tell apart, so the code
    never comes from the message's words (Cayenne F-1081): ``timed_out`` (the fetch's time was
    spent), ``too_large`` (the body passed its byte cap), else ``other``.
    """

    def __init__(self, message: str, kind: Literal["timed_out", "too_large", "other"] = "other") -> None:
        super().__init__(message)
        self.kind = kind


class SiteRefusedError(UrlFetchError):
    """A page whose site refuses automated readers: a 401, 402, 403 or 451, or a
    bot-protection challenge page, answered to the reader's direct fetch or
    rendered by Jina in place of the article.

    No retry from the server will get past it, so the message tells the person
    what does: their own browser can read the page, and the import box takes
    the recipe's text.

    ``host`` is the site that refused, lower-cased without a leading www., so
    the job row carries a typed reason (``site_blocked``) that the client names
    the site from, rather than parsing this sentence (Cayenne Fix Roadmap F-480).
    """

    def __init__(self, message: str, host: str = "") -> None:
        super().__init__(message)
        self.host = host


#: Why the page a social post links to gave no recipe: it could not be read, the AI failed on it, it held no
#: recipe for the post's dish, or it shows the rest of itself to the site's members only.
LinkFailure = Literal["unread", "ai_failed", "no_recipe", "members_only"]


class PostLinkError(RecipeParserError):
    """A social post held no recipe, and the page it links to gave none either (social post links design, rule 7).

    The message is the sentence the cook sees, whole. ``address`` is where the link ended, or as the author
    wrote it when it never got there.
    """

    def __init__(self, address: str, cause: LinkFailure) -> None:
        super().__init__({
            "unread": (
                f"This post links to its recipe at {address}, but that page could not be read. "
                "Open it and paste the recipe's text."
            ),
            "ai_failed": (
                f"This post links to its recipe at {address}, but the recipe could not be taken from that page "
                "just now. Try again later, or open it and paste the recipe's text."
            ),
            "no_recipe": (
                f"This post links to {address}, but no recipe for this dish was found there. "
                "If you can see one, open it and paste the recipe's text."
            ),
            "members_only": (
                f"This post links to {address}, but that page shows the rest only to its members. "
                "Sign in or join there, then paste the recipe's text."
            ),
        }[cause])
        self.address = address
        self.cause = cause


class CategoryLoadError(RecipeParserError):
    """The user's categories could not be loaded: the request failed, the file
    could not be read or parsed, or the database could not be queried.

    Never "no categories" — a source returns an empty taxonomy for that. An
    import that cannot know the user's categories stops rather than writing
    every recipe untagged and calling it a success. The message is a sentence
    the job row can show the cook as it is.
    """


class ImageStoreError(RecipeParserError):
    """A picture could not be stored (the upload or its public URL failed), or a
    restore's bucket picture could not be downloaded to be stored again.

    Distinct from "no picture": ``ImageStore.put`` returns ``None`` for that, and so
    does ``download_bucket_picture`` for a URL that is not a bucket picture.
    The pipeline catches this, keeps the recipe without the picture and
    reports the loss on the job.
    """


class FoodTableError(RecipeParserError):
    """The food table (``core.region.table``) could not be read or breaks one of its rules: a defect in the file."""


class RegionDecisionError(RecipeParserError):
    """The region step's Decisions call (``core.region.classify``) failed, or its reply could not be used."""


class RegionConversionError(RecipeParserError):
    """A family conversion (``core.region.convert``) is registered twice, or a family names one never registered."""


class ExportError(RecipeParserError):
    """Raised when the Paprika export bundle cannot be written."""


class PipelineTransitionError(RecipeParserError):
    """Raised when an invalid FSM transition is attempted on PipelineController."""


class RecategorizationError(RecipeParserError):
    """Raised when the recategorize operation fails (bad file, unreadable archive, etc.)."""


class ExtractionParseError(RecipeParserError):
    """Raised when Gemini's extraction reply could not be parsed on any attempt.

    Distinct from a chunk that genuinely contains no recipe: that is an empty
    result, not an error. This means the reply itself was unusable — usually
    truncated JSON — and the chunk's recipes are lost unless something upstream
    counts it. The message carries the reply's finish reason and first line,
    which is what separates truncation from malformed content.
    """


class UnsupportedGenerationParameterError(RecipeParserError):
    """Raised when a Gemini call's config sets a sampling parameter this service never sends.

    ``temperature``, ``top_p``, ``top_k`` and ``thinking_budget`` are deprecated by Google:
    Gemini 4 and 3.6+ ignore them (and will reject them in a future release), and for earlier
    Gemini 3 models Google says to leave them at their defaults. Until 9.46.0 they were dropped
    silently, so callers passing ``temperature: 0`` believed a determinism they never had. A
    caller that sets one is a programming error, raised before any request is made.
    """


class MeasureFactsError(RecipeParserError):
    """A line about to be written holds a measure fact the checks should have dropped
    (``core.measure_facts.dump_lines``): a defect, which costs one recipe."""


class ModelCallError(RecipeParserError):
    """A single model call that may fail did: refused, timed out or never connected (``gemini.call_once``).

    For a caller with an answer of its own to fall back on. Its message is the cause's type only: an
    API error's text can carry the request.
    """


class ModelUnavailableError(ModelCallError):
    """The service still would not answer when the back-off gave up: a server error (5xx), or a rate limit that is
    not the daily quota. The same call may well succeed in a few minutes, so it counts as no try of its caller's."""


class TranslationShapeError(RecipeParserError):
    """A recipe to translate, or the model's translation of it, is not the shape asked for (``core.translation``).

    The message says what is wrong (a key, a list's length), never the recipe's text or the reply's.
    """


class CorpusShapeError(RecipeParserError):
    """The help guide Cayenne published is not the shape the contract promises (``adapters.help_corpus``).

    The message names what is wrong (a key, an id, a kind), never the guide's text.
    """


class JobCancelledError(RecipeParserError):
    """Raised at a job checkpoint once its owner has cancelled it (Cayenne F-426).

    Not a failure: the job ends with status 'cancelled' and keeps the recipes it
    already wrote. Raised from ``recipeparser.core.job_signal`` between stages,
    between chunks and between Gemini retries, so every ``except Exception`` on
    the way out must let it through rather than recording it as a skip or an
    unreadable file.
    """


def _duration(secs: float) -> str:
    """'4 h 44 min', '25 min', 'under a minute'."""
    minutes = int(round(secs / 60))
    if minutes < 1:
        return "under a minute"
    hours, minutes = divmod(minutes, 60)
    if not hours:
        return f"{minutes} min"
    return f"{hours} h {minutes} min" if minutes else f"{hours} h"


class DailyQuotaExhaustedError(RecipeParserError):
    """Gemini's daily request quota is used up (429 RESOURCE_EXHAUSTED on a per-day quota, #161).

    Raised at once where nothing may wait for hours (the server), and by the CLI's
    ``core.quota_wait.QuotaWait`` when it has waited 24 hours. It stops the whole run,
    never just a recipe or a chunk: every later call would fail the same way. Every
    ``except Exception`` that reads a failure as a skip must let it through.
    """

    def __init__(self, retry_after_secs: Optional[float] = None, *, gave_up_after_secs: Optional[float] = None) -> None:
        self.retry_after_secs = retry_after_secs
        self.gave_up_after_secs = gave_up_after_secs
        if gave_up_after_secs is not None:
            text = (
                f"Gemini's daily request quota was still used up after waiting {_duration(gave_up_after_secs)}. "
                "Try again later."
            )
        elif retry_after_secs:
            text = f"Gemini's daily request quota is used up. It resets in about {_duration(retry_after_secs)}."
        else:
            text = "Gemini's daily request quota is used up. Try again later."
        super().__init__(text)


class AiPaymentRequiredError(DailyQuotaExhaustedError):
    """Gemini refuses every call until the account is paid for: a 402, as when its credit runs out.

    A DailyQuotaExhaustedError by type, so whatever stops for the quota stops for this too: a
    worker releases its claim, a run keeps the recipes already made. It has no reset time, so no
    run waits it out. The message is the sentence the cook sees on the job row; the cause is for
    the owner and goes to the log.
    """

    def __init__(self) -> None:
        super().__init__()
        self.args = ("The AI service is unavailable right now. Try again later.",)


class AIServiceTimeoutError(RuntimeError):
    """The AI service kept timing out (504 DEADLINE_EXCEEDED, or our own per-call
    timeout) until the retry budget ran out.

    The message is the sentence the cook sees on the job row. A RuntimeError so
    the readers that already let ``extract_text_via_vision``'s RuntimeError
    through pass this one through unchanged too.
    """


def ai_timeout_sentence(what: str) -> str:
    """The job row's error_message when the AI service kept timing out (Cayenne F-426)."""
    return f"The AI service took too long to read this {what}. Try again in a few minutes."
