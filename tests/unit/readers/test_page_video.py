"""Finding a page's video: the one its recipe data names, else its only player (spec R1, R2, R4)."""
from unittest.mock import patch

import pytest

from recipeparser.core.video import StatedVideo, canonical_video, video_title
from recipeparser.exceptions import RecipeParserError
from recipeparser.io.readers.page_video import NodesById, embedded_video, named_video

WATCH = "https://www.youtube.com/watch?v=TZaWrYq2IAI"
EMBED = "https://www.youtube.com/embed/TZaWrYq2IAI"
OTHER = "https://www.youtube.com/embed/aaaaaaaaaaa"
VIMEO = "https://vimeo.com/76979871"
FILE = "https://cdn.test/stew.mp4"


def _named(video, *others):
    recipe = {"@type": "Recipe", "video": video}
    return named_video(recipe, NodesById([recipe, *others]))


@pytest.mark.parametrize("video, want", [
    ({"contentUrl": "https://youtu.be/TZaWrYq2IAI", "name": "Beef Stew"}, StatedVideo(WATCH, "Beef Stew")),
    ({"url": EMBED}, StatedVideo(WATCH)),
    ({"contentUrl": FILE, "embedUrl": EMBED}, StatedVideo(WATCH)),
    ({"embedUrl": EMBED + "?rel=0&amp;start=90"}, StatedVideo(WATCH + "&t=90")),
    ({"embedUrl": "//www.youtube.com/embed/TZaWrYq2IAI"}, StatedVideo(WATCH)),
    ("https://youtu.be/TZaWrYq2IAI", StatedVideo(WATCH)),
    (FILE, StatedVideo(None)),
    ([{"contentUrl": FILE, "name": "A"}, VIMEO], StatedVideo(VIMEO)),
    (["", 5, {"contentUrl": FILE, "name": "A"}, {"name": "B"}], StatedVideo(None, "A")),
    (["", FILE, {"name": "B"}], StatedVideo(None)),
    ({"contentUrl": FILE, "name": "Beef Stew"}, StatedVideo(None, "Beef Stew")),
    ({"@id": "#nothing"}, StatedVideo(None)),
    ({"name": "B"}, StatedVideo(None, "B")),
    ({"contentUrl": " x "}, StatedVideo(None)),
    ([{}, {"contentUrl": FILE, "name": "A"}], StatedVideo(None, "A")),
    ({"contentUrl": "https://[bad/", "url": "https://a.test:port/"}, StatedVideo(None)),
    ({"contentUrl": "&#" + "1" * 5000 + ";"}, StatedVideo(None)),
])
def test_a_named_video(video, want):
    assert _named(video) == want


@pytest.mark.parametrize("video", [
    [], "", "  ", None, 5, True, [""], [[]], [5, None],
    {}, [{}, ""],
    {"@type": "VideoObject", "name": "", "contentUrl": "", "embedUrl": ""},
    {"name": "  ", "url": "\n", "@id": " "},
    {"contentUrl": ["x"], "name": {"a": 1}, "@id": ["#v"]},
    {"thumbnailUrl": "https://a.test/s.jpg"},
])
def test_nothing_named(video):
    assert _named(video) is None


def test_no_video_key_is_nothing_named():
    assert named_video({"@type": "Recipe"}, NodesById([])) is None


def test_an_id_is_followed_to_the_object_elsewhere():
    elsewhere = {"@id": "#v", "@type": "VideoObject", "embedUrl": EMBED, "name": "Theirs"}
    assert _named({"@id": "#v"}, elsewhere) == StatedVideo(WATCH, "Theirs")
    assert _named({"@id": "#v", "name": "Ours"}, elsewhere) == StatedVideo(WATCH, "Ours")
    assert _named([{"@id": "#x"}, {"@id": "#v"}], elsewhere) == StatedVideo(WATCH, "Theirs")


def test_an_id_that_points_at_itself_is_a_named_video():
    entry = {"@id": "#v"}
    entry["video"] = entry
    assert _named(entry) == StatedVideo(None)


def test_the_document_is_read_once_and_only_for_an_id():
    def untouched():
        raise AssertionError("no @id, so the document is not needed")
        yield {}

    assert named_video({"video": {"url": EMBED}}, NodesById(untouched())) == StatedVideo(WATCH)
    nodes = (node for node in [{"@id": "#b", "url": EMBED}])
    assert named_video({"video": [{"@id": "#a"}, {"@id": "#b"}]}, NodesById(nodes)) == StatedVideo(WATCH)


def _frame(attributes):
    return f"<html><body><iframe {attributes}></iframe></body></html>"


@pytest.mark.parametrize("attributes", [
    f'src="{EMBED}"',
    f'src="about:blank" data-src="{EMBED}"',
    f'data-lazy-src="{EMBED}"',
    'src="//www.youtube.com/embed/TZaWrYq2IAI"',
])
def test_one_player(attributes):
    assert embedded_video(_frame(attributes)) == StatedVideo(WATCH)


def test_the_same_video_twice_is_one_video_in_its_first_form():
    html = _frame(f'src="{EMBED}?start=90"') + _frame(f'src="{EMBED}"')
    assert embedded_video(html) == StatedVideo(WATCH + "&t=90")


def test_two_videos_are_none():
    assert embedded_video(_frame(f'src="{EMBED}"') + _frame(f'src="{OTHER}"')) is None


def test_a_playlist_beside_one_video_is_that_video():
    html = _frame('src="https://www.youtube.com/embed/videoseries?list=PL1"') + _frame(f'src="{EMBED}"')
    assert embedded_video(html) == StatedVideo(WATCH)


@pytest.mark.parametrize("html", [
    "", f'<a href="{EMBED}">watch</a>', f'<!-- <iframe src="{EMBED}"></iframe> -->',
    f'<script>var a = \'<iframe src="{EMBED}">\';</script>',
    _frame('src="https://maps.test/"'), _frame("src"), _frame('src="https://[bad/"'),
    _frame('src="&#' + "1" * 5000 + ';"'),
])
def test_no_player(html):
    assert embedded_video(html) is None


def test_the_tag_is_found_in_any_case():
    assert embedded_video(f'<IFRAME SRC="{EMBED}"></IFRAME>') == StatedVideo(WATCH)


@pytest.mark.parametrize("title, want", [
    ("Beef  Stew", "Beef Stew"),
    ("YouTube video player", None), ("youtube VIDEO", None),
    ("Vimeo video player", None), ("Vimeo-Player", None), ("", None),
])
def test_the_title_is_the_players_unless_it_is_stock(title, want):
    assert embedded_video(_frame(f'src="{EMBED}" title="{title}"')) == StatedVideo(WATCH, want)


@pytest.mark.parametrize("sources, want", [
    (["", "/abc123def4"], VIMEO + "/abc123def4"),
    (["/abc123def4", ""], VIMEO + "/abc123def4"),
    (["#t=30s", "/abc123def4"], VIMEO + "/abc123def4"),
    (["/abc123def4", "/fff000fff0"], VIMEO + "/abc123def4"),
    (["#t=30s", ""], VIMEO + "#t=30s"),
])
def test_one_vimeo_id_is_one_video_with_or_without_its_hash(sources, want):
    html = "".join(_frame(f'src="{VIMEO}{suffix}"') for suffix in sources)
    assert embedded_video(html) == StatedVideo(want)


def test_the_hashed_form_keeps_a_title_the_first_one_gave():
    html = _frame(f'src="{VIMEO}" title="Stew"') + _frame(f'src="{VIMEO}/abc123def4"')
    assert embedded_video(html) == StatedVideo(VIMEO + "/abc123def4", "Stew")


def test_the_document_is_indexed_once_however_many_ids_point_into_it():
    reads = 0

    class Node(dict):
        def get(self, key, default=None):
            nonlocal reads
            reads += 1
            return super().get(key, default)

        def items(self):
            nonlocal reads
            reads += len(self)
            return super().items()

    # Every node answers to the one id and adds a key of its own.
    nodes = [Node({"@id": "#v", f"k{n}": n}) for n in range(200)]
    nodes.append(Node({"@id": "#v", "url": FILE, "name": "Stew"}))
    entries = [{"@id": "#v"} for _ in range(199)] + [{"@id": "#v", "name": "Ours"}]
    assert named_video({"video": entries}, NodesById(iter(nodes))) == StatedVideo(None, "Stew")
    assert reads < 10 * len(nodes)


def test_the_first_node_of_an_id_to_state_a_field_wins():
    nodes = [{"@id": "#v", "url": "", "name": "First"}, {"@id": "#v", "url": EMBED, "name": "Second"},
             {"@id": "#v", "url": VIMEO}]
    assert _named({"@id": "#v"}, *nodes) == StatedVideo(WATCH, "First")


def test_an_entrys_own_fields_win_and_the_nodes_fill_what_it_leaves_out():
    node = {"@id": "#v", "url": EMBED, "name": "Theirs"}
    assert _named({"@id": "#v", "url": VIMEO, "name": ""}, node) == StatedVideo(VIMEO, "Theirs")


class _Nodes:
    """An iterable of nodes that counts how often it is read."""

    def __init__(self, *nodes):
        self.nodes, self.reads = nodes, 0

    def __iter__(self):
        self.reads += 1
        yield from self.nodes


def test_the_nodes_are_read_once_for_several_recipes():
    nodes = _Nodes({"@id": "#a", "url": EMBED}, {"@id": "#b", "url": VIMEO})
    by_id = NodesById(nodes)
    assert nodes.reads == 0
    got = [named_video({"video": {"@id": key}}, by_id) for key in ("#a", "#b", "#a")]
    assert got == [StatedVideo(WATCH), StatedVideo(VIMEO), StatedVideo(WATCH)]
    assert nodes.reads == 1


def test_an_index_that_fails_to_build_is_not_built_again():
    class Deep(_Nodes):
        def __iter__(self):
            yield from super().__iter__()
            raise RecursionError("too deep")

    nodes = Deep({"@id": "#a", "url": EMBED})
    by_id = NodesById(nodes)
    with pytest.raises(RecursionError):
        named_video({"video": {"@id": "#a"}}, by_id)
    # Not the half-built index, which would say the next recipe's page plays its video.
    with pytest.raises(RecipeParserError):
        named_video({"video": {"@id": "#a"}}, by_id)
    assert nodes.reads == 1
    assert named_video({"video": {"url": EMBED}}, by_id) == StatedVideo(WATCH)


def test_a_nodes_text_is_read_once_however_many_entries_name_it():
    long_name, long_address = "Stew " * 1000, "https://a.test/" + "x" * 5000
    by_id = NodesById([{"@id": "#v", "url": long_address, "name": long_name}] * 50)
    module = "recipeparser.io.readers.page_video."
    with patch(module + "video_title", wraps=video_title) as titled, \
         patch(module + "canonical_video", wraps=canonical_video) as read:
        for _recipe in range(20):
            got = named_video({"video": [{"@id": "#v"}] * 20}, by_id)
    assert got == StatedVideo(None, ("Stew " * 40).rstrip())
    assert [c.args[0] for c in titled.call_args_list] == [long_name]
    assert [c.args[0] for c in read.call_args_list] == [long_address]
