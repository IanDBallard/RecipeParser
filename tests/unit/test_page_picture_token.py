"""The signed, expiring token for a page picture on offer (Cayenne picture ways in, 2b)."""

import base64
import json

import pytest

from recipeparser.adapters.page_picture_token import TokenError, sign, token_key, verify

KEY = b"k" * 32
URL = "https://example.com/pics/soup.jpg"
NOW = 1_000_000.0


def _token() -> str:
    return sign(KEY, recipe_id="r1", user_id="u1", url=URL, now=NOW)


def _reencode(token: str, **changes) -> str:
    body = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
    body.update(changes)
    return base64.urlsafe_b64encode(json.dumps(body).encode()).decode().rstrip("=")


def test_round_trip():
    assert verify(KEY, _token(), recipe_id="r1", user_id="u1", now=NOW + 10) == URL


def test_expired():
    with pytest.raises(TokenError):
        verify(KEY, _token(), recipe_id="r1", user_id="u1", now=NOW + 901)


def test_other_recipe():
    with pytest.raises(TokenError):
        verify(KEY, _token(), recipe_id="r2", user_id="u1", now=NOW)


def test_other_user():
    with pytest.raises(TokenError):
        verify(KEY, _token(), recipe_id="r1", user_id="u2", now=NOW)


def test_other_key():
    with pytest.raises(TokenError):
        verify(b"x" * 32, _token(), recipe_id="r1", user_id="u1", now=NOW)


def test_tampered_url():
    with pytest.raises(TokenError):
        verify(KEY, _reencode(_token(), u="https://evil.test/x.jpg"), recipe_id="r1", user_id="u1", now=NOW)


def test_extended_expiry_is_refused():
    with pytest.raises(TokenError):
        verify(KEY, _reencode(_token(), e=int(NOW) + 99999), recipe_id="r1", user_id="u1", now=NOW)


@pytest.mark.parametrize(
    "bad",
    ["", "!!!", "bm90IGpzb24", base64.urlsafe_b64encode(b"[]").decode(),
     base64.urlsafe_b64encode(b'{"u": 1, "e": "x", "m": 2}').decode(),
     base64.urlsafe_b64encode(b'{"u": "a"}').decode()],
)
def test_malformed_token_raises_token_error(bad):
    with pytest.raises(TokenError):
        verify(KEY, bad, recipe_id="r1", user_id="u1", now=NOW)


def test_nul_in_a_field_is_refused():
    with pytest.raises(TokenError):
        sign(KEY, recipe_id="r1\0x", user_id="u1", url=URL, now=NOW)
    with pytest.raises(TokenError):
        sign(KEY, recipe_id="r1", user_id="u1", url=URL + "\0", now=NOW)
    with pytest.raises(TokenError):
        verify(KEY, _token(), recipe_id="r1\0", user_id="u1", now=NOW)


def test_fields_cannot_shift_across_the_separator():
    tok = sign(KEY, recipe_id="a", user_id="b", url=URL, now=NOW)
    with pytest.raises(TokenError):
        verify(KEY, tok, recipe_id="a\0b", user_id="", now=NOW)


def test_token_key_is_stable_and_32_bytes(monkeypatch):
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "service-role")
    assert token_key() == token_key()
    assert len(token_key()) == 32
    assert token_key() != b"service-role"


def test_token_key_follows_the_variable_at_call_time(monkeypatch):
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "one")
    first = token_key()
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "two")
    assert token_key() != first


def test_no_key_raises(monkeypatch):
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    with pytest.raises(TokenError):
        token_key()
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "")
    with pytest.raises(TokenError):
        token_key()


def _forged(**body) -> str:
    """A token body with a MAC that is valid for the values it carries, so only a type check can refuse it."""
    from recipeparser.adapters import page_picture_token as mod

    mac = mod._mac(KEY, "r1", "u1", body["u"], body["e"])
    body["m"] = base64.urlsafe_b64encode(mac).decode().rstrip("=")
    return base64.urlsafe_b64encode(json.dumps(body).encode()).decode().rstrip("=")


def test_lone_surrogate_in_url_is_a_token_error():
    raw = b'{"u":"\\ud800","e":1,"m":"AA"}'
    with pytest.raises(TokenError):
        verify(KEY, base64.urlsafe_b64encode(raw).decode(), recipe_id="r1", user_id="u1", now=NOW)
    with pytest.raises(TokenError):
        sign(KEY, recipe_id="r1", user_id="u1", url="\ud800", now=NOW)


def test_deeply_nested_body_is_a_token_error():
    token = base64.urlsafe_b64encode(b"[" * 200_000).decode()
    with pytest.raises(TokenError):
        verify(KEY, token, recipe_id="r1", user_id="u1", now=NOW)


def test_a_real_token_is_far_under_the_length_cap():
    long_url = "https://example.com/" + "a" * 2000
    token = sign(KEY, recipe_id="r1", user_id="u1", url=long_url, now=NOW)
    assert len(token) < 4096
    assert verify(KEY, token, recipe_id="r1", user_id="u1", now=NOW) == long_url


@pytest.mark.parametrize("expiry, now", [(True, 0.0), (float(int(NOW) + 900), NOW)])
def test_expiry_must_be_an_int(expiry, now):
    # Both tokens carry a valid MAC and are unexpired at `now`: only the type check refuses them.
    with pytest.raises(TokenError):
        verify(KEY, _forged(u=URL, e=expiry), recipe_id="r1", user_id="u1", now=now)


def test_url_must_be_a_string():
    body = {"u": 5, "e": int(NOW) + 900, "m": "AA"}
    token = base64.urlsafe_b64encode(json.dumps(body).encode()).decode()
    with pytest.raises(TokenError):
        verify(KEY, token, recipe_id="r1", user_id="u1", now=NOW)


def test_valid_through_the_expiry_second():
    assert verify(KEY, _token(), recipe_id="r1", user_id="u1", now=NOW + 900) == URL


def test_nan_now_fails_closed():
    with pytest.raises(TokenError):
        verify(KEY, _token(), recipe_id="r1", user_id="u1", now=float("nan"))
