"""Prompt texts that more than one path of gemini.py sends."""

#: EXTRACT's rule that the source's language is kept: translating is the delivery worker's job, after the original
#: is stored. It opens the rules of both extraction prompts.
KEEP_LANGUAGE = (
    "- Keep the text's own language. Never translate: the title, every ingredient line, every direction, heading\n"
    "  and note stays in the language the text writes it in, whatever language these rules and field names are in."
)

#: What the vision OCR is told, for a scanned PDF page and a photo alike. "Exactly as it appears" keeps
#: the page's language too. The recorded replies (tests/goldens) are keyed by this text: a change needs a new recording.
VISION_PROMPT = (
    "You are an OCR assistant. The image is a page from a recipe document. "
    "Transcribe ALL text exactly as it appears — including the recipe title, "
    "ingredient quantities and names, and every numbered direction step. "
    "Preserve line breaks between sections. "
    "Do NOT add commentary, summaries, or any text not present in the image."
)
