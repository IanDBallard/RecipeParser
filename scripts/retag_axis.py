"""
scripts/retag_axis.py -- re-tag one axis of a library under the tagging rules,
replacing what is there (Cayenne Fix Roadmap F-205).

Until 9.6.0 both tagging prompts asked only for tags that "describe" or "apply
to" a recipe, and the model answered by what appeared anywhere in it: potato
gnocchi was tagged Egg for the eggs in its dough, minestrone Chicken for its
stock. The prompts now carry TAGGING_RULES (recipeparser/gemini.py). A bulk
recategorise only ever adds, so it cannot take the old tags off; this can.

Two steps, so what is written is exactly what was read:

    # 1. ask the model, write every change to a plan, write nothing to the database
    python scripts/retag_axis.py --user-id <uuid> --axis Protein --plan protein.csv

    # 2. read protein.csv, then write exactly what it says (no model call)
    python scripts/retag_axis.py --user-id <uuid> --apply protein.csv

Step 1 reads SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY and GOOGLE_API_KEY, and
makes one model call per 5 recipes (about 320 for a 1,600-recipe library).
Step 2 needs only the Supabase pair.

Every recipe the user owns is put to the model against the axis's tags, exactly
as "Apply to existing recipes" on that axis would, and the answer replaces the
recipe's links within the axis: a link the answer does not repeat is dropped, a
tag it adds is added, links on other axes are never touched. A link to the axis
row itself is in scope and is dropped, since an axis is no longer offered as a
tag. A recipe whose batch fails twice keeps every link it had.

``--since <ISO timestamp>`` plans only recipes created after it (Cayenne Fix
Roadmap F-246, design D3): the recipes imported after the 2026-10-03 clean-up,
which REFINE tagged with every axis in one request, without touching the rest of
the library.

    python scripts/retag_axis.py --user-id <uuid> --axis Protein \
        --since 2026-10-03T21:00:00Z --plan protein-since.csv

recipe_categories records no provenance, so a tag the cook chose is replaced
like any other; the plan names every drop, so those few can be seen and kept
by deleting their lines before step 2. The plan is also the undo: its drop
lines are the links to put back.

``--model decisions`` is the planning-tree re-tag (design 2026-12-09, section 7). It
fills an EMPTY Meal and an EMPTY Course for each Dish, through the Gemini Decisions
API, and never replaces a link. The axes are found by key (``meal``, ``course``), a
Dish is a recipe linked to the ``role.dish`` row whose yield is not a component, and
a recipe on ``role_disagreements`` is left alone. Every answer and its probability
goes in the plan; ``--apply`` writes only Breakfast, Dessert, Dinner and Side at 0.8
or above. ``--all-users`` runs it for every account that has a Meal row.

    python scripts/retag_axis.py --model decisions --all-users --plan planning.csv
    python scripts/retag_axis.py --model decisions --all-users --apply planning.csv
"""
from __future__ import annotations

import argparse
import csv
import logging
import os
import sys
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

import httpx

# Running this file directly puts scripts/ on sys.path rather than the repository
# root, so `recipeparser` would not import. Make the root importable either way.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from recipeparser.adapters.recat_worker import resolve_new_axes  # noqa: E402
from recipeparser.core.stages.categorize import chunked, filter_batch_result  # noqa: E402
from recipeparser.core.stages.tag import TAG_BATCH_SIZE  # noqa: E402
from recipeparser.core.taxonomy import (  # noqa: E402
    descendants_of,
    is_component,
    parents_from_rows,
    subtree_ids,
    without_app_owned,
)
from recipeparser.decisions import DecisionsClient, choice_questions, read_choices  # noqa: E402

log = logging.getLogger("retag-axis")

PAGE = 500
#: The import's TAG stage size, so the retag, the import and Apply to existing recipes
#: ask in the same batches (Cayenne Fix Roadmap F-246, F-256).
BATCH_SIZE = TAG_BATCH_SIZE
PLAN_COLUMNS = ["action", "user_id", "recipe_id", "title", "tag", "category_id", "probability"]
#: Recipes per Decisions call; the API bills input tokens only, so batches are larger than the tag stage's.
DECISIONS_BATCH_SIZE = 20
#: The re-tag floor (design section 10.4): only these answers are written, at this probability or above.
DECISIONS_FLOOR = 0.8
#: Answer -> the row key it is written under. Every other answer is recorded, never written.
WRITABLE_KEYS: Dict[str, str] = {
    "Breakfast": "meal.breakfast",
    "Dessert": "meal.dessert",
    "Dinner": "meal.dinner",
    "Side": "course.side",
}
#: axis row key -> the options put to the model. "none" is always an option.
DECISION_AXES: Dict[str, Dict[str, str]] = {
    "meal": {
        "Breakfast": "Breakfast: eaten in the morning (eggs, pancakes, porridge, granola).",
        "Lunch": "Lunch: a light midday meal (sandwiches, soups, salads).",
        "Snack": "Snack: eaten between meals or as a nibble.",
        "Dinner": "Dinner: the main evening meal.",
        "Dessert": "Dessert: a sweet course after a meal (cakes, puddings, ice cream).",
        "none": "none: it fits no single meal, or you cannot tell.",
    },
    "course": {
        "Starter": "Starter: a small first course.",
        "Main": "Main: the centrepiece of a meal.",
        "Side": "Side: served alongside a main (vegetables, potatoes, rice, salad).",
        "none": "none: it fits no single course, or you cannot tell.",
    },
}


@dataclass(frozen=True)
class Offer:
    """What one axis offers the model, and which links it owns."""
    axes: Dict[str, List[str]]
    tag_ids: Dict[str, str]
    parents: Dict[str, str]
    scope: Set[str]  # every category id in the axis, the axis row included
    names: Dict[str, str]  # category id -> name, for every id in scope


@dataclass(frozen=True)
class Change:
    action: str  # "drop" or "add"; a decisions plan also has "skip" (an answer recorded, never written)
    recipe_id: str
    title: str
    tag: str
    category_id: str
    probability: str = ""  # a Decisions answer's probability; empty for a model-less line
    user_id: str = field(default="", compare=False)  # one decisions file spans users


@dataclass
class Plan:
    changes: List[Change] = field(default_factory=list)
    kept: int = 0
    failed: List[Tuple[str, str]] = field(default_factory=list)  # (title, reason): links left as they were


def axis_offer(rows: Sequence[Mapping[str, Any]], axis_name: str) -> Offer:
    """The offer for the top-level category named ``axis_name``. Raises when there is not exactly one."""
    rows = without_app_owned(list(rows))  # a Lists or Role root is never an axis
    roots = [r for r in rows if not r.get("parent_id") and (r.get("name") or "").strip() == axis_name]
    if len(roots) != 1:
        raise ValueError(f"Expected one top-level category named {axis_name!r}, found {len(roots)}.")
    scope = descendants_of(roots[0]["id"], rows)
    axes, tag_ids = resolve_new_axes([dict(r) for r in rows], scope)
    names = {r["id"]: (r.get("name") or "").strip() for r in rows if r.get("id") in set(scope)}
    return Offer(axes=axes, tag_ids=tag_ids, parents=parents_from_rows(rows), scope=set(scope), names=names)


def parse_since(value: str) -> datetime:
    """An ISO 8601 timestamp with a zone ("...Z" or "+00:00"). Refuses a naive one: a cutoff
    read in the wrong zone would plan hours of recipes too many or too few."""
    try:
        when = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(f"--since {value!r} is not an ISO 8601 timestamp.") from None
    if when.tzinfo is None:
        raise ValueError(f"--since {value!r} has no time zone; add Z for UTC.")
    return when.astimezone(timezone.utc)


def created_after(recipes: Sequence[Mapping[str, Any]], since: datetime) -> List[Mapping[str, Any]]:
    """The recipes whose ``created_at`` is after ``since``. A row without one is left out."""
    kept: List[Mapping[str, Any]] = []
    for r in recipes:
        raw = r.get("created_at")
        if not raw:
            continue
        created = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        if created > since:
            kept.append(r)
    return kept


def plan_retag(
    recipes: Sequence[Mapping[str, Any]],
    links: Iterable[Mapping[str, Any]],
    offer: Offer,
    categorize: Callable[[List[Mapping[str, Any]]], Dict[str, List[str]]],
    batch_size: int = BATCH_SIZE,
) -> Plan:
    """Every link to drop and add so each recipe's tags on the axis are the model's answer. No writes."""
    existing: Dict[str, Set[str]] = {}
    for link in links:
        if link["category_id"] in offer.scope:
            existing.setdefault(link["recipe_id"], set()).add(link["category_id"])

    plan = Plan()
    for batch in chunked(list(recipes), batch_size):
        hits: Optional[Dict[str, List[str]]] = None
        reason = ""
        for _attempt in (1, 2):
            try:
                raw = categorize(batch)
                hits = filter_batch_result(raw, set(offer.tag_ids), offer.axes, offer.parents)
                break
            except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: one bad batch must not stop the run
                reason = str(exc)[:300]
        if hits is None:
            plan.failed.extend((r.get("title") or r["id"], reason) for r in batch)
            continue
        for recipe in batch:
            rid, title = recipe["id"], recipe.get("title") or recipe["id"]
            old = existing.get(rid, set())
            new = {offer.tag_ids[t] for t in hits.get(rid, [])}
            plan.kept += len(old & new)
            for cid in sorted(old - new):
                plan.changes.append(Change("drop", rid, title, offer.names.get(cid, cid), cid))
            for cid in sorted(new - old):
                plan.changes.append(Change("add", rid, title, offer.names.get(cid, cid), cid))
    return plan


def _recipe_prompt(recipe: Mapping[str, Any], axis: str) -> str:
    lines = recipe.get("ingredient_lines") or []
    ingredients = "; ".join(str(x) for x in lines[:40])
    return (
        f"Recipe: {recipe.get('title') or ''}\nIngredients: {ingredients}\n"
        f"Which {axis} is this recipe for?"
    )


def plan_decisions(
    rows: Sequence[Mapping[str, Any]],
    recipes: Sequence[Mapping[str, Any]],
    links: Iterable[Mapping[str, Any]],
    disagreed: Set[str],
    choose: Callable[[str, List[Mapping[str, Any]]], List[Tuple[str, float]]],
    user_id: str = "",
    batch_size: int = DECISIONS_BATCH_SIZE,
) -> Plan:
    """Fill each Dish's empty Meal and Course. No writes.

    ``rows`` are one account's categories (id, name, parent_id, key); ``links`` its recipe links,
    which must include the Role and axis links. ``choose(axis_key, batch)`` answers one
    ``(option, probability)`` per recipe. A recipe is put to the model for an axis only when it is
    a Dish (linked to the ``role.dish`` row and its yield is not a component), is not on the
    disagreement list, and has no link under that axis. An answer that is not Breakfast, Dessert,
    Dinner or Side, or is under the floor, is recorded as a ``skip`` line and never written.
    """
    by_key = {r["key"]: r["id"] for r in rows if r.get("key") and r.get("id")}
    dish_id = by_key.get("role.dish")
    plan = Plan()
    if dish_id is None:
        return plan
    linked: Dict[str, Set[str]] = {}
    for link in links:
        linked.setdefault(link["recipe_id"], set()).add(link["category_id"])
    dishes = [
        r for r in recipes
        if dish_id in linked.get(r["id"], set())
        and not is_component(r.get("used_as"), r.get("used_as_detected"), r.get("yield_spec"))
        and r["id"] not in disagreed
    ]
    for axis_key in DECISION_AXES:
        scope = subtree_ids(axis_key, rows)
        if not scope:
            continue
        empty = [r for r in dishes if not (linked.get(r["id"], set()) & scope)]
        for batch in chunked(empty, batch_size):
            answers: Optional[List[Tuple[str, float]]] = None
            reason = ""
            for _attempt in (1, 2):
                try:
                    answers = choose(axis_key, batch)
                    if len(answers) != len(batch):
                        raise ValueError(f"asked {len(batch)} questions, got {len(answers)} answers")
                    break
                except (RuntimeError, ValueError, httpx.HTTPError) as exc:  # DecisionsAPIError is a RuntimeError
                    answers = None
                    reason = str(exc)[:300]
            if answers is None:
                plan.failed.extend((r.get("title") or r["id"], reason) for r in batch)
                continue
            for recipe, (choice, probability) in zip(batch, answers):
                title = recipe.get("title") or recipe["id"]
                key = WRITABLE_KEYS.get(choice)
                cid = by_key.get(key) if key else None
                if cid is not None and cid in scope and probability >= DECISIONS_FLOOR:
                    plan.changes.append(Change("add", recipe["id"], title, choice, cid, f"{probability:g}", user_id))
                else:
                    plan.changes.append(Change("skip", recipe["id"], title, choice, "", f"{probability:g}", user_id))
    return plan


def write_plan(path: str, user_id: str, plan: Plan) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(PLAN_COLUMNS)
        for c in plan.changes:
            writer.writerow([c.action, c.user_id or user_id, c.recipe_id, c.title, c.tag, c.category_id, c.probability])


def read_plan(path: str, user_id: Optional[str]) -> List[Change]:
    """The plan's changes. Refuses a plan made for another user or holding an unknown action.

    ``user_id`` None (``--all-users``) accepts any user; each change then carries its own.
    """
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    changes: List[Change] = []
    for n, row in enumerate(rows, start=2):
        if user_id is None and not row["user_id"]:
            raise ValueError(f"Line {n} of {path} has no user_id.")
        if user_id is not None and row["user_id"] != user_id:
            raise ValueError(f"Line {n} of {path} is for user {row['user_id']}, not {user_id}.")
        if row["action"] not in ("drop", "add", "skip"):
            raise ValueError(f"Line {n} of {path} has unknown action {row['action']!r}.")
        changes.append(Change(row["action"], row["recipe_id"], row["title"], row["tag"], row["category_id"],
                              row.get("probability") or "", row["user_id"]))
    return changes


def writable(change: Change, decisions: bool = False) -> bool:
    """Whether ``--apply`` may write this line.

    In decisions mode (decided by the run, never by a cell) only an ``add`` with a parseable
    probability, a tag in Breakfast/Dessert/Dinner/Side, and a probability at the floor or above.
    Otherwise a line with no probability is an old gemini-plan line and passes; one with a
    probability is held to the same floor.
    """
    if not change.probability:
        return not decisions
    try:
        probability = float(change.probability)
    except ValueError:
        return False
    return change.action == "add" and change.tag in WRITABLE_KEYS and probability >= DECISIONS_FLOOR


def apply_plan(sb: Any, user_id: str, changes: Sequence[Change]) -> Tuple[int, int, int]:
    """Adds first, then drops, so a run cut short leaves a recipe over-tagged, never untagged.

    Returns (added, dropped, failed). An add that already exists is skipped by the
    unique pair, and a drop already gone deletes nothing: re-running a plan is safe.
    """
    added = dropped = failed = 0
    for c in [c for c in changes if c.action == "add"] + [c for c in changes if c.action == "drop"]:
        try:
            if c.action == "add":
                sb.table("recipe_categories").upsert(
                    [{"id": str(uuid.uuid4()), "recipe_id": c.recipe_id, "category_id": c.category_id,
                      "user_id": user_id}],
                    on_conflict="recipe_id,category_id", ignore_duplicates=True,
                ).execute()
                added += 1
            else:
                (sb.table("recipe_categories").delete()
                 .eq("recipe_id", c.recipe_id).eq("category_id", c.category_id).eq("user_id", user_id).execute())
                dropped += 1
        except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: report it and carry on with the rest
            failed += 1
            log.error("could not %s %s on %r: %s", c.action, c.tag, c.title, exc)
    return added, dropped, failed


# ---------------------------------------------------------------------------
# The I/O shell
# ---------------------------------------------------------------------------

def _paged(query: Callable[[], Any], order: str = "id") -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    offset = 0
    while True:
        page = query().order(order).range(offset, offset + PAGE - 1).execute().data or []
        out.extend(page)
        if len(page) < PAGE:
            return out
        offset += PAGE


def _supabase() -> Any:
    url = os.environ.get("SUPABASE_URL", "")
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
    if not url or not key:
        raise SystemExit("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must both be set.")
    from supabase import create_client  # noqa: PLC0415
    return create_client(url, key)


def _gemini() -> Any:
    key = os.environ.get("GOOGLE_API_KEY", "")
    if not key:
        raise SystemExit("GOOGLE_API_KEY must be set to plan: the plan asks the model.")
    from google import genai  # noqa: PLC0415
    return genai.Client(api_key=key)


def _plan(sb: Any, user_id: str, axis: str, path: str, since: Optional[datetime] = None) -> int:
    from recipeparser.gemini import categorize_batch  # noqa: PLC0415

    client = _gemini()
    rows = _paged(lambda: sb.table("categories").select("id,name,parent_id,key").eq("user_id", user_id))
    rows = without_app_owned(rows)  # Lists and Role are never re-tagged
    try:
        offer = axis_offer(rows, axis)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    recipes = _paged(lambda: sb.table("recipes").select("id,title,ingredient_lines,direction_steps,created_at")
                     .eq("user_id", user_id))
    if since is not None:
        everything = len(recipes)
        recipes = created_after(recipes, since)
        log.info("--since %s: %d of %d recipes.", since.isoformat(), len(recipes), everything)
    links = _paged(lambda: sb.table("recipe_categories").select("id,recipe_id,category_id")
                   .in_("category_id", sorted(offer.scope)))
    log.info("%s: %d tags, %d recipes, %d links on the axis. One model call per %d recipes.",
             axis, len(offer.tag_ids), len(recipes), len(links), BATCH_SIZE)

    plan = plan_retag(
        recipes, links, offer,
        lambda batch: categorize_batch([dict(r) for r in batch], offer.axes, client, parents=offer.parents),
    )
    write_plan(path, user_id, plan)
    for c in plan.changes:
        log.info("%s %s %s", c.title, "-" if c.action == "drop" else "+", c.tag)
    for title, reason in plan.failed:
        log.warning("%s: left as it is, the model could not be asked (%s).", title, reason)
    drops = sum(c.action == "drop" for c in plan.changes)
    log.info("PLAN %s: %d to drop, %d to add, %d kept, %d recipes left as they are. Nothing was written.",
             path, drops, len(plan.changes) - drops, plan.kept, len(plan.failed))
    return 0


def _decisions_model(client: DecisionsClient) -> Callable[[str, List[Mapping[str, Any]]], List[Tuple[str, float]]]:
    from recipeparser.config import AISLES_TIMEOUT_SECS, GEMINI_DECISION_MODEL  # noqa: PLC0415

    def choose(axis_key: str, batch: List[Mapping[str, Any]]) -> List[Tuple[str, float]]:
        reply = client.create(
            model=GEMINI_DECISION_MODEL,
            input=("You are filing a household's recipes. Each question names one recipe; "
                   "choose the option that fits it best."),
            questions=choice_questions([_recipe_prompt(r, axis_key) for r in batch], DECISION_AXES[axis_key]),
            timeout=AISLES_TIMEOUT_SECS,
        )
        return read_choices(reply, len(batch))

    return choose


def _users_with_meal(sb: Any) -> List[str]:
    rows = _paged(lambda: sb.table("categories").select("id,user_id").eq("key", "meal"))
    return sorted({r["user_id"] for r in rows})


@dataclass(frozen=True)
class UserState:
    rows: List[Dict[str, Any]]
    recipes: List[Dict[str, Any]]
    links: List[Dict[str, Any]]
    disagreed: Set[str]


def _load_user(sb: Any, user_id: str) -> UserState:
    """One account's categories, recipes, Role/Meal/Course links and disagreement list."""
    rows = _paged(lambda: sb.table("categories").select("id,name,parent_id,key").eq("user_id", user_id))
    by_key = {r["key"]: r["id"] for r in rows if r.get("key")}
    watched = sorted(subtree_ids("meal", rows) | subtree_ids("course", rows) | {by_key.get("role.dish", "")} - {""})
    recipes = _paged(
        lambda: sb.table("recipes")
        .select("id,title,ingredient_lines,yield_spec,used_as,used_as_detected").eq("user_id", user_id)
    )
    links = _paged(lambda: sb.table("recipe_categories").select("id,recipe_id,category_id").in_("category_id", watched))
    disagreed = {r["recipe_id"] for r in _paged(
        lambda: sb.table("role_disagreements").select("recipe_id").eq("user_id", user_id), order="recipe_id")}
    return UserState(rows, recipes, links, disagreed)


def _plan_decisions_for(sb: Any, user_id: str, choose: Any) -> Plan:
    st = _load_user(sb, user_id)
    return plan_decisions(st.rows, st.recipes, st.links, st.disagreed, choose, user_id=user_id)


def vet_decisions(changes: Sequence[Change], st: UserState) -> Tuple[List[Change], List[Tuple[Change, str]]]:
    """Split one user's decisions lines into those still safe to write and those refused, with a reason.

    A line is safe when the recipe is this user's, the category is this user's row for the tag, and
    the recipe still qualifies now: a Dish (role.dish link, not a component), not on the disagreement
    list, and with no link yet under the tag's axis (counting lines accepted earlier in this run).
    """
    by_key = {r["key"]: r["id"] for r in st.rows if r.get("key")}
    recipes = {r["id"]: r for r in st.recipes}
    linked: Dict[str, Set[str]] = {}
    for link in st.links:
        linked.setdefault(link["recipe_id"], set()).add(link["category_id"])
    dish_id = by_key.get("role.dish")
    ok: List[Change] = []
    refused: List[Tuple[Change, str]] = []
    for c in changes:
        key = WRITABLE_KEYS.get(c.tag)
        recipe = recipes.get(c.recipe_id)
        if key is None or by_key.get(key) != c.category_id:
            reason = "category is not this user's row for the tag"
        elif recipe is None:
            reason = "recipe is not this user's"
        elif (
            dish_id is None
            or dish_id not in linked.get(c.recipe_id, set())
            or is_component(recipe.get("used_as"), recipe.get("used_as_detected"), recipe.get("yield_spec"))
        ):
            reason = "recipe is no longer a Dish"
        elif c.recipe_id in st.disagreed:
            reason = "recipe is on the role disagreement list"
        elif linked.get(c.recipe_id, set()) & subtree_ids(key.split(".")[0], st.rows):
            reason = "axis already has a link"
        else:
            linked.setdefault(c.recipe_id, set()).add(c.category_id)
            ok.append(c)
            continue
        refused.append((c, reason))
    return ok, refused


def _plan_all_decisions(sb: Any, user_ids: Sequence[str], path: str) -> int:
    key = os.environ.get("GOOGLE_API_KEY", "")
    if not key:
        raise SystemExit("GOOGLE_API_KEY must be set to plan: the plan asks the model.")
    choose = _decisions_model(DecisionsClient(key))
    merged = Plan()
    for uid in user_ids:
        plan = _plan_decisions_for(sb, uid, choose)
        merged.changes.extend(plan.changes)
        merged.failed.extend(plan.failed)
        adds = sum(c.action == "add" for c in plan.changes)
        log.info("%s: %d to add, %d answers recorded only, %d recipes could not be asked.",
                 uid, adds, len(plan.changes) - adds, len(plan.failed))
    write_plan(path, "", merged)
    for title, reason in merged.failed:
        log.warning("%s: left as it is, the model could not be asked (%s).", title, reason)
    log.info("PLAN %s: %d lines. Nothing was written.", path, len(merged.changes))
    return 0


def _apply(sb: Any, user_id: Optional[str], path: str, decisions: bool = False) -> int:
    """Write a plan. ``decisions`` (the run's ``--model decisions``) holds every line to the floor,
    refuses drops and lines without a probability, and re-checks each against the live data."""
    try:
        changes = read_plan(path, user_id)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    by_user: Dict[str, List[Change]] = {}
    for c in changes:
        if c.action == "skip":
            continue
        if not writable(c, decisions):
            log.warning("refused %s %s on %r: not writable under the re-tag floor.", c.action, c.tag, c.title)
            continue
        by_user.setdefault(user_id or c.user_id, []).append(c)
    added = dropped = failed = 0
    for uid, group in by_user.items():
        if decisions:
            group, refused = vet_decisions(group, _load_user(sb, uid))
            for c, reason in refused:
                log.warning("refused %s %s on %r for %s: %s.", c.action, c.tag, c.title, uid, reason)
        a, d, f = apply_plan(sb, uid, group)
        added, dropped, failed = added + a, dropped + d, failed + f
    log.info("APPLIED %s: %d added, %d dropped%s.", path, added, dropped, f", {failed} FAILED" if failed else "")
    return 1 if failed else 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Re-tag one axis under the tagging rules (Cayenne F-205).")
    who = parser.add_mutually_exclusive_group(required=True)
    who.add_argument("--user-id", help="The owner whose library to re-tag.")
    who.add_argument("--all-users", action="store_true", help="With --model decisions: every account with a Meal row.")
    parser.add_argument("--model", choices=("gemini", "decisions"), default="gemini",
                        help="gemini: re-tag one --axis by name. decisions: fill empty Meal and Course for Dishes.")
    parser.add_argument("--axis", help="With --plan: the top-level category to re-tag, by name.")
    step = parser.add_mutually_exclusive_group(required=True)
    step.add_argument("--plan", help="Ask the model and write every change to this CSV. Writes no data.")
    step.add_argument("--apply", help="Write the changes in this CSV, made by --plan. Asks no model.")
    parser.add_argument("--since", help="With --plan: only recipes created after this ISO timestamp (e.g. ...Z).")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if args.all_users and args.model != "decisions":
        raise SystemExit("--all-users needs --model decisions.")
    if args.model == "decisions" and (args.axis or args.since):
        raise SystemExit("--model decisions re-tags Meal and Course together; --axis and --since do not apply.")
    if args.plan and args.model == "gemini" and not args.axis:
        raise SystemExit("--plan needs --axis.")
    if args.since and not args.plan:
        raise SystemExit("--since only narrows a --plan.")
    try:
        since = parse_since(args.since) if args.since else None
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    sb = _supabase()
    if args.plan and args.model == "decisions":
        return _plan_all_decisions(sb, _users_with_meal(sb) if args.all_users else [args.user_id], args.plan)
    if args.plan:
        return _plan(sb, args.user_id, args.axis, args.plan, since)
    return _apply(sb, args.user_id, args.apply, decisions=args.model == "decisions")


if __name__ == "__main__":
    raise SystemExit(main())
