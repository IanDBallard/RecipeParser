"""A share.google link is followed to its page, so the recipe names the site and not Google."""

from typing import Any, List, Optional
from unittest.mock import MagicMock, patch

import pytest
import requests

from recipeparser.io.readers.guarded_fetch import resolve_share_link
from tests.page_gets import page_gets

SHARE = "https://share.google/WkQsSAC4225RZFcFz"
GOOGLE = "https://www.google.com/share.google?q=WkQsSAC4225RZFcFz"
PAGE = "https://www.allrecipes.com/recipe/218562/super-easy-chicken-and-dumplings/"


@pytest.fixture(autouse=True)
def public_dns() -> Any:
    with patch("recipeparser.io.readers.guarded_fetch._resolves_to_public", return_value=True):
        yield


def _hop(location: Optional[str]) -> MagicMock:
    return MagicMock(status_code=302 if location else 200, headers={"location": location} if location else {})


def _resolve(url: str, hops: List[Any]) -> Any:
    with page_gets(side_effect=hops) as get:
        return resolve_share_link(url, base_language="de"), [call.args[0] for call in get.call_args_list]


def test_a_share_link_becomes_the_page_it_points_to_without_fetching_the_page() -> None:
    assert _resolve(SHARE, [_hop(GOOGLE), _hop(PAGE)]) == (PAGE, [SHARE, GOOGLE])


def test_any_other_link_is_left_alone_and_not_fetched() -> None:
    assert _resolve(PAGE, []) == (PAGE, [])


@pytest.mark.parametrize("hops", [
    [_hop(None)],  # Google answered with a page of its own
    [requests.Timeout()],
    [_hop(GOOGLE)] * 20,
    [_hop("http://169.254.169.254/latest")],
    [_hop("http://[bad")],
])
def test_a_share_link_that_leads_nowhere_usable_is_kept_as_it_is(hops: List[Any]) -> None:
    resolved, _fetched = _resolve(SHARE, hops)
    assert resolved == SHARE


def test_the_hops_are_asked_for_in_the_cooks_base_language() -> None:
    with page_gets(side_effect=[_hop(GOOGLE), _hop(PAGE)]) as get:
        resolve_share_link(SHARE, base_language="de")
    assert [c.kwargs["headers"]["Accept-Language"] for c in get.call_args_list] == ["de", "de"]
