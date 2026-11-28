import pytest

from proxy_config import (
    ProxyConfigError,
    build_password,
    build_proxy_url,
    new_session_id,
    proxy_url_from_env,
)


def test_rotating_url_has_no_session():
    url = build_proxy_url("user", "pass")
    assert url == "http://user:pass@geo.iproyal.com:12321"


def test_country_and_sticky_session_follow_iproyal_syntax():
    url = build_proxy_url("user", "pass", country="US", session="ab12CD34", lifetime="10m")
    assert url == "http://user:pass_country-us_session-ab12CD34_lifetime-10m@geo.iproyal.com:12321"


def test_session_defaults_to_ten_minutes():
    assert build_password("pass", session="abcd1234") == "pass_session-abcd1234_lifetime-10m"


def test_state_and_city_targeting():
    assert build_password("p", country="us", state="California") == "p_country-us_state-california"
    assert build_password("p", country="de", city="Berlin") == "p_country-de_city-berlin"


def test_multiple_countries_keep_the_comma():
    url = build_proxy_url("user", "pass", country="dk,it,ie")
    assert "pass_country-dk,it,ie@" in url


def test_socks5_uses_its_own_port():
    assert build_proxy_url("u", "p", scheme="socks5").endswith("@geo.iproyal.com:32325")


def test_special_characters_in_credentials_are_encoded():
    url = build_proxy_url("user@example", "p:ss/word")
    assert url.startswith("http://user%40example:p%3Ass%2Fword@")


@pytest.mark.parametrize("session", ["short", "toolong123", "ab12cd3!"])
def test_bad_session_ids_are_rejected(session):
    with pytest.raises(ProxyConfigError):
        build_password("p", session=session)


@pytest.mark.parametrize("lifetime", ["0s", "8d", "10", "1h30m", "5w"])
def test_bad_lifetimes_are_rejected(lifetime):
    with pytest.raises(ProxyConfigError):
        build_password("p", session="abcd1234", lifetime=lifetime)


@pytest.mark.parametrize("lifetime", ["1s", "59m", "24h", "7d"])
def test_lifetime_limits(lifetime):
    assert build_password("p", session="abcd1234", lifetime=lifetime).endswith(lifetime)


def test_state_needs_us_and_city_needs_a_country():
    with pytest.raises(ProxyConfigError):
        build_password("p", country="de", state="bavaria")
    with pytest.raises(ProxyConfigError):
        build_password("p", city="paris")


def test_lifetime_without_session_is_an_error():
    with pytest.raises(ProxyConfigError):
        build_password("p", lifetime="10m")


def test_new_session_id_is_eight_alphanumerics():
    ids = {new_session_id() for _ in range(50)}
    assert all(len(i) == 8 and i.isalnum() for i in ids)
    assert len(ids) > 1


def test_env_proxy_url_overrides_everything():
    env = {"PROXY_URL": "http://other:proxy@10.0.0.1:8080", "IPROYAL_USERNAME": "u"}
    assert proxy_url_from_env(env) == "http://other:proxy@10.0.0.1:8080"


def test_env_iproyal_settings():
    env = {
        "IPROYAL_USERNAME": "u",
        "IPROYAL_PASSWORD": "p",
        "IPROYAL_COUNTRY": "gb",
        "IPROYAL_SESSION": "",
        "IPROYAL_LIFETIME": "10m",
    }
    # An empty session means rotating, so the lifetime is dropped.
    assert proxy_url_from_env(env) == "http://u:p_country-gb@geo.iproyal.com:12321"


def test_env_overrides_from_code():
    env = {"IPROYAL_USERNAME": "u", "IPROYAL_PASSWORD": "p", "IPROYAL_COUNTRY": "gb"}
    url = proxy_url_from_env(env, country="us", session="abcd1234", lifetime="30m")
    assert url == "http://u:p_country-us_session-abcd1234_lifetime-30m@geo.iproyal.com:12321"


def test_missing_credentials_explain_what_to_do():
    with pytest.raises(ProxyConfigError, match="Copy .env.example"):
        proxy_url_from_env({})
