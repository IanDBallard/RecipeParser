"""The food table: its models, its loader and the rules every table is held to.

A table is a reviewed YAML file (``recipeparser/data/foods.yaml``). ``load_table`` either returns a table that
keeps every rule below or raises ``FoodTableError`` naming the file and the first rule it breaks, so no later
stage of the region step has to re-check one.
"""
import datetime
import re
import unicodedata
from collections.abc import Hashable
from importlib.resources import files
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError, model_validator

from recipeparser.exceptions import FoodTableError

TABLE_COUNTRIES = ("US", "GB", "CA", "AU", "IE", "NZ", "FR", "DE", "IT", "ES", "NL", "AT", "CH", "BE")
FAMILIES = frozenset({"cream", "wheat-flour", "curing-salt", "gelatine", "yeast", "raising-agent"})
CONVERSIONS = frozenset({"curing_salt", "cream", "gelatine", "wheat_flour", "yeast", "raising_agent"})

Status = Literal["confirmed", "unconfirmed"]


class _Cell(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _Confirmable(_Cell):
    """A cell a person confirms: ``confirmed`` says who did and when."""

    status: Status
    confirmed_by: str | None = None
    confirmed_on: datetime.date | None = None

    @model_validator(mode="after")
    def _confirmed_names_who_and_when(self) -> "_Confirmable":
        if self.status == "confirmed" and (not self.confirmed_by or self.confirmed_on is None):
            raise ValueError("a confirmed cell needs confirmed_by and confirmed_on")
        return self


class Source(_Cell):
    kind: Literal["law", "table", "vocabulary", "label"]
    ref: str
    quote: str | None = None


class Figure(_Cell):
    value: float | tuple[float, float]
    unit: str
    basis: Literal["legal_min", "legal_range", "typical", "label"]
    source: Source

    @model_validator(mode="before")
    @classmethod
    def _has_source(cls, data: object) -> object:
        if isinstance(data, dict) and data.get("source") is None:
            raise ValueError("a figure needs a source")
        return data


class FamilyFigure(Figure, _Confirmable):
    """A conversion's own figure, confirmed on its own: the family's status covers only its tolerances."""


class Name(_Cell):
    text: str
    regions: tuple[str, ...] = ()
    recognise_only: bool = False

    @model_validator(mode="before")
    @classmethod
    def _bare_string(cls, data: object) -> object:
        return {"text": data} if isinstance(data, str) else data


class CountryEntry(_Confirmable):
    sold: bool
    use: str | None = None
    figures: dict[str, Figure] = {}
    note: str | None = None
    source: Source | None = None

    @model_validator(mode="after")
    def _not_sold_is_sourced_and_says_what_instead(self) -> "CountryEntry":
        if self.sold:
            return self
        if self.source is None:
            raise ValueError("sold: false needs a source")
        if "use" not in self.model_fields_set:
            raise ValueError("sold: false needs a use key (a concept, or null with a note)")
        if self.use is None and not self.note:
            raise ValueError("use: null needs a note")
        return self


class Concept(_Cell):
    id: str
    label: str
    family: str | None
    properties: tuple[str, ...] = ()
    guard: bool = False
    names: dict[str, tuple[Name, ...]]
    countries: dict[str, CountryEntry]


class Family(_Confirmable):
    name: str
    conversion: str
    # What a cook is told about every guarded concept of the family, where its country entry says nothing.
    note: str | None = None
    tolerance: dict[str, float]
    figures: dict[str, FamilyFigure]


class EvidenceEntry(_Confirmable):
    pattern: str
    countries: tuple[str, ...]
    kind: Literal["spelling", "vocabulary"]
    source: Source

    @model_validator(mode="after")
    def _pattern_compiles(self) -> "EvidenceEntry":
        try:
            re.compile(self.pattern)
        except re.error as error:
            raise ValueError(f"pattern {self.pattern!r} is not a regular expression: {error}") from error
        unfolded = _unfolded(self.pattern)
        if unfolded is not None:
            raise ValueError(f"pattern {self.pattern!r} is not in folded form ({unfolded!r}): evidence is matched "
                             "against folded text, so write it in lower case, without accents and with straight "
                             "apostrophes")
        return self


def _unfolded(pattern: str) -> str | None:
    """The first character of ``pattern``'s text that folding would change; ``None`` where there is none.

    A regular expression's own escapes (``\\b``, ``\\W``, ``\\S``) are not text and are passed over.
    """
    for char in re.sub(r"\\.", "", pattern):
        if not char.isspace() and fold_name(char) != char:
            return char
    return None


class FoodTable(_Cell):
    version: str
    countries: tuple[str, ...]
    families: dict[str, Family]
    concepts: dict[str, Concept]
    evidence: tuple[EvidenceEntry, ...]

    def concept(self, concept_id: str) -> Concept:
        if concept_id not in self.concepts:
            raise FoodTableError(f"the food table has no concept {concept_id}")
        return self.concepts[concept_id]

    @model_validator(mode="before")
    @classmethod
    def _name_entries_from_their_keys(cls, data: object) -> object:
        """A family's name and a concept's id are the keys they are filed under."""
        if not isinstance(data, dict):
            return data
        named = dict(data)
        for section, field in (("families", "name"), ("concepts", "id")):
            entries = named.get(section)
            if isinstance(entries, dict):
                named[section] = {
                    key: {**entry, field: key} if isinstance(entry, dict) else entry for key, entry in entries.items()
                }
        return named

    @model_validator(mode="after")
    def _entries_agree(self) -> "FoodTable":
        for family in self.families.values():
            if family.conversion not in CONVERSIONS:
                raise ValueError(f"family {family.name} names the unknown conversion {family.conversion}")
        for concept in self.concepts.values():
            self._check_concept(concept)
        for evidence in self.evidence:
            for country in evidence.countries:
                if country not in self.countries:
                    raise ValueError(f"evidence {evidence.pattern!r}: country {country} is not in countries")
        self._check_names()
        return self

    def _check_concept(self, concept: Concept) -> None:
        if concept.family is not None and concept.family not in self.families:
            raise ValueError(f"{concept.id}: family {concept.family} is not in families")
        if concept.guard and concept.family is None:
            raise ValueError(f"{concept.id}: a guarded concept needs a family")
        if concept.guard and concept.family is not None and not self.families[concept.family].note:
            raise ValueError(f"{concept.id}: a guarded concept's family {concept.family} needs a note")
        if concept.family is None and concept.properties:
            raise ValueError(f"{concept.id}: a concept with no family has no properties (no tolerance weighs them)")
        for country, entry in concept.countries.items():
            if country not in self.countries:
                raise ValueError(f"{concept.id}: country {country} is not in countries")
            if concept.family is None and entry.figures:
                raise ValueError(f"{concept.id} {country}: a concept with no family has no figures")
            for key in entry.figures:
                if key not in concept.properties:
                    raise ValueError(f"{concept.id} {country}: figure {key} is not one of its properties")
            if entry.use is None:
                continue
            if concept.family is None:
                raise ValueError(f"{concept.id} {country}: use {entry.use} needs a family to convert by")
            target = self.concepts.get(entry.use)
            if target is None:
                raise ValueError(f"{concept.id} {country}: use {entry.use} names no concept")
            if target.family != concept.family:
                raise ValueError(f"{concept.id} {country}: use {entry.use} is in another family")

    def _check_names(self) -> None:
        """No two concepts claim one name in one language and region, unless one only recognises it."""
        claims: dict[tuple[str, str], list[tuple[str, frozenset[str]]]] = {}
        for concept in self.concepts.values():
            for language, names in concept.names.items():
                for name in names:
                    for region in name.regions:
                        if region not in self.countries:
                            raise ValueError(f"{concept.id}: name {name.text!r}: region {region} is not in countries")
                    if name.recognise_only:
                        continue
                    regions = frozenset(name.regions)
                    earlier = claims.setdefault((language, fold_name(name.text)), [])
                    for other_id, other_regions in earlier:
                        overlap = not regions or not other_regions or bool(regions & other_regions)
                        if other_id != concept.id and overlap:
                            raise ValueError(f"{other_id} and {concept.id} both claim the name {name.text!r}")
                    earlier.append((concept.id, regions))


def fold_name(text: str) -> str:
    """``text`` as names are compared: lower case, no accents, straight apostrophes, single spaces."""
    decomposed = unicodedata.normalize("NFKD", text.lower())
    bare = "".join(c for c in decomposed if not unicodedata.combining(c)).replace("\u2018", "'").replace("\u2019", "'")
    return " ".join(bare.split())


class _UniqueKeyLoader(yaml.SafeLoader):
    """``yaml.SafeLoader`` that refuses a key written twice in one mapping, where it would keep only the last."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Hashable, object]:
        seen: list[object] = []
        for key_node, _ in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                continue
            key = self.construct_object(key_node, deep=True)
            if key in seen:
                raise yaml.constructor.ConstructorError(None, None, f"repeated key {key!r}", key_node.start_mark)
            seen.append(key)
        return super().construct_mapping(node, deep=deep)


def load_table(path: Path | None = None) -> FoodTable:
    """The table in ``path``, or the packaged one; ``FoodTableError`` if it is unreadable or breaks a rule."""
    source = files("recipeparser") / "data" / "foods.yaml" if path is None else path
    try:
        data = yaml.load(source.read_text(encoding="utf-8"), Loader=_UniqueKeyLoader)
    # ValueError: a date that does not exist, and a file that is not UTF-8.
    except (OSError, ValueError, yaml.YAMLError) as error:
        raise FoodTableError(f"{source}: the food table could not be read: {error}") from error
    if isinstance(data, dict):
        # A top-level "x-" key holds YAML anchors for the file's own use.
        data = {key: value for key, value in data.items() if not str(key).startswith("x-")}
    try:
        return FoodTable.model_validate(data)
    except ValidationError as error:
        first = error.errors()[0]
        where = ".".join(str(part) for part in first["loc"])
        message = first["msg"].removeprefix("Value error, ")
        raise FoodTableError(f"{source}: {where + ': ' if where else ''}{message}") from error
