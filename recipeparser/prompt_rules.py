"""Prompt texts that gemini.py sends: those more than one path shares, and those too long to sit in it."""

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

#: What a book chunk holds that is a recipe, and what only looks like one (#328).
ONLY_RECIPES = """\
- Extract only recipes: a dish, drink or preparation made from foods. A tip or note that makes
  nothing (how to keep, choose or clean a food) is not a recipe, even when it has a heading like one.
- A recipe the text only names, with neither its ingredients nor its method (a cross-reference such as
  "serve with Tomato Relish (page 212)", a menu, a contents list, an index), is not in the text:
  leave it out. Never write a placeholder for it, such as "This recipe is not provided".
- A recipe whose text gives no method has an empty directions list. Never write a step for it, nor a
  sentence saying that the text has none."""
