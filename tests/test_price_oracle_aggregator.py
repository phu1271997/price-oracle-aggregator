"""Tests for PriceOracleAggregator using gltest.

Run with:
    pip install genlayer-test
    gltest tests/test_price_oracle_aggregator.py

LLM + web mocks are installed via sim_installMocks BEFORE any write that
triggers the non-deterministic block, per R17. Passing the mock params
as a bare dict (not wrapped in a list) is required, otherwise zero mocks
are installed and non-det calls fail with opaque state errors.
"""

import json
import pytest
from gltest import get_contract_factory


@pytest.fixture
def client(gl_client):
    return gl_client


# ---- Mock helpers ------------------------------------------------------


def _install_mocks(client, price: float, found: bool = True,
                   web_body: str = "Mock market page: BTC price 45000.00 USD") -> None:
    """Install LLM + web mocks that return the given price for every source."""
    payload = {"price": price, "found": found}
    client.provider.make_request(
        method="sim_installMocks",
        params={
            "llm_mocks": {".*": json.dumps(payload)},
            "web_mocks": {".*": {"status": 200, "body": web_body}},
        },
    )


def _install_no_data_mocks(client) -> None:
    """Install mocks that simulate every source returning no price."""
    client.provider.make_request(
        method="sim_installMocks",
        params={
            "llm_mocks": {".*": json.dumps({"price": None, "found": False})},
            "web_mocks": {".*": {"status": 200, "body": "no relevant price here"}},
        },
    )


def _deploy():
    factory = get_contract_factory("Contract")
    return factory.deploy(args=[])


SOURCES_2 = [
    "https://coingecko.example.com/btc",
    "https://coinbase.example.com/btc",
]

SOURCES_3 = [
    "https://coingecko.example.com/btc",
    "https://coinbase.example.com/btc",
    "https://kraken.example.com/btc",
]


# ---- Deployment --------------------------------------------------------


def test_deploys_with_zero_state():
    contract = _deploy()
    assert contract.get_update_count().call() == 0
    assert contract.get_scale().call() == 1_000_000
    assert json.loads(contract.list_feeds().call()) == []


# ---- register_feed: validation -----------------------------------------


def test_rejects_empty_asset_name():
    contract = _deploy()
    with pytest.raises(Exception, match="asset_name"):
        contract.register_feed(args=["", SOURCES_2]).transact()
    with pytest.raises(Exception, match="asset_name"):
        contract.register_feed(args=["   ", SOURCES_2]).transact()


def test_rejects_too_few_sources():
    contract = _deploy()
    with pytest.raises(Exception, match="at least 2"):
        contract.register_feed(args=["BTC", ["https://one.example.com"]]).transact()
    with pytest.raises(Exception, match="at least 2"):
        contract.register_feed(args=["BTC", []]).transact()


def test_rejects_too_many_sources():
    contract = _deploy()
    urls = [f"https://example.com/{i}" for i in range(11)]
    with pytest.raises(Exception, match="max 10"):
        contract.register_feed(args=["BTC", urls]).transact()


def test_rejects_invalid_urls():
    contract = _deploy()
    for bad in [
        ["https://ok.com", "ftp://nope.com"],
        ["https://ok.com", "not a url"],
        ["https://ok.com", ""],
    ]:
        with pytest.raises(Exception, match="invalid URL"):
            contract.register_feed(args=["BTC", bad]).transact()


def test_rejects_duplicate_urls():
    contract = _deploy()
    with pytest.raises(Exception, match="unique"):
        contract.register_feed(args=["BTC", ["https://a.com", "https://a.com"]]).transact()


def test_rejects_asset_name_too_long():
    contract = _deploy()
    with pytest.raises(Exception, match="too long"):
        contract.register_feed(args=["x" * 51, SOURCES_2]).transact()


# ---- register_feed: happy path -----------------------------------------


def test_registers_new_feed():
    contract = _deploy()
    contract.register_feed(args=["BTC", SOURCES_2]).transact()

    assert contract.has_feed(args=["BTC"]).call() is True
    assert contract.has_feed(args=["btc"]).call() is True  # case-insensitive
    assert contract.has_feed(args=["ETH"]).call() is False

    feed = json.loads(contract.get_feed(args=["BTC"]).call())
    assert feed["asset"] == "btc"
    assert feed["display"] == "BTC"
    assert feed["sources"] == SOURCES_2
    assert feed["last_status"] == "NO_UPDATE"
    assert feed["last_median_scaled"] == 0
    assert feed["updates_count"] == 0
    assert feed["scale"] == 1_000_000

    assert json.loads(contract.list_feeds().call()) == ["btc"]


def test_register_updates_existing_feed_sources():
    contract = _deploy()
    contract.register_feed(args=["BTC", SOURCES_2]).transact()
    contract.register_feed(args=["BTC", SOURCES_3]).transact()

    feed = json.loads(contract.get_feed(args=["BTC"]).call())
    assert feed["sources"] == SOURCES_3
    # only one entry in list_feeds even after re-registration
    assert json.loads(contract.list_feeds().call()) == ["btc"]


def test_registers_multiple_feeds():
    contract = _deploy()
    contract.register_feed(args=["BTC", SOURCES_2]).transact()
    contract.register_feed(args=["ETH", SOURCES_2]).transact()
    contract.register_feed(args=["SOL", SOURCES_3]).transact()

    feeds = json.loads(contract.list_feeds().call())
    assert set(feeds) == {"btc", "eth", "sol"}


# ---- refresh: validation -----------------------------------------------


def test_refresh_unregistered_feed_raises():
    contract = _deploy()
    with pytest.raises(Exception, match="not registered"):
        contract.refresh(args=["BTC"]).transact()


# ---- refresh: happy path (OK status) -----------------------------------


def test_refresh_ok_records_median(client):
    _install_mocks(client, price=45123.45)
    contract = _deploy()
    contract.register_feed(args=["BTC", SOURCES_3]).transact()

    contract.refresh(args=["BTC"]).transact()

    feed = json.loads(contract.get_feed(args=["BTC"]).call())
    assert feed["last_status"] == "OK"
    # scaled by 1e6
    assert feed["last_median_scaled"] == int(round(45123.45 * 1_000_000))
    assert feed["last_sources_used"] == 3
    assert feed["last_outliers"] == []
    assert feed["updates_count"] == 1

    # get_price returns scaled median
    assert contract.get_price(args=["BTC"]).call() == int(round(45123.45 * 1_000_000))


def test_refresh_records_per_source_audit_trail(client):
    _install_mocks(client, price=100.0)
    contract = _deploy()
    contract.register_feed(args=["ETH", SOURCES_3]).transact()
    contract.refresh(args=["ETH"]).transact()

    update = json.loads(contract.get_update(args=["0"]).call())
    assert update["status"] == "OK"
    assert update["median_scaled"] == 100_000_000
    assert update["sources_used"] == 3
    # per_source captured for audit; sorted by URL
    per_src = update["per_source"]
    assert len(per_src) == 3
    for entry in per_src:
        assert entry["found"] is True
        assert entry["price"] == 100_000_000


def test_get_update_count_increments(client):
    _install_mocks(client, price=1.0)
    contract = _deploy()
    contract.register_feed(args=["A", SOURCES_2]).transact()
    contract.register_feed(args=["B", SOURCES_2]).transact()

    assert contract.get_update_count().call() == 0
    contract.refresh(args=["A"]).transact()
    assert contract.get_update_count().call() == 1
    contract.refresh(args=["B"]).transact()
    assert contract.get_update_count().call() == 2
    contract.refresh(args=["A"]).transact()
    assert contract.get_update_count().call() == 3


# ---- refresh: INSUFFICIENT_SOURCES path --------------------------------


def test_refresh_insufficient_sources_when_no_prices(client):
    _install_no_data_mocks(client)
    contract = _deploy()
    contract.register_feed(args=["BTC", SOURCES_3]).transact()
    contract.refresh(args=["BTC"]).transact()

    feed = json.loads(contract.get_feed(args=["BTC"]).call())
    assert feed["last_status"] == "INSUFFICIENT_SOURCES"
    assert feed["last_median_scaled"] == 0
    assert feed["last_sources_used"] == 0
    assert feed["updates_count"] == 1

    # get_price refuses to return a stale/invalid price
    with pytest.raises(Exception, match="no valid price"):
        contract.get_price(args=["BTC"]).call()


# ---- refresh: sanitization of LLM output -------------------------------


def test_refresh_rejects_zero_price(client):
    _install_mocks(client, price=0.0, found=True)
    contract = _deploy()
    contract.register_feed(args=["BTC", SOURCES_3]).transact()
    contract.refresh(args=["BTC"]).transact()

    feed = json.loads(contract.get_feed(args=["BTC"]).call())
    # 0 or negative price is treated as "not found"
    assert feed["last_status"] == "INSUFFICIENT_SOURCES"


def test_refresh_rejects_negative_price(client):
    _install_mocks(client, price=-45.0, found=True)
    contract = _deploy()
    contract.register_feed(args=["BTC", SOURCES_3]).transact()
    contract.refresh(args=["BTC"]).transact()

    feed = json.loads(contract.get_feed(args=["BTC"]).call())
    assert feed["last_status"] == "INSUFFICIENT_SOURCES"


# ---- History -----------------------------------------------------------


def test_get_history_filters_by_asset(client):
    _install_mocks(client, price=1.0)
    contract = _deploy()
    contract.register_feed(args=["A", SOURCES_2]).transact()
    contract.register_feed(args=["B", SOURCES_2]).transact()

    contract.refresh(args=["A"]).transact()
    contract.refresh(args=["B"]).transact()
    contract.refresh(args=["A"]).transact()

    hist_a = json.loads(contract.get_history(args=["A"]).call())
    hist_b = json.loads(contract.get_history(args=["B"]).call())
    assert len(hist_a) == 2
    assert len(hist_b) == 1
    for u in hist_a:
        assert u["asset"] == "a"
    for u in hist_b:
        assert u["asset"] == "b"


# ---- Missing lookups ---------------------------------------------------


def test_get_feed_unknown_raises():
    contract = _deploy()
    with pytest.raises(Exception, match="not registered"):
        contract.get_feed(args=["NOPE"]).call()


def test_get_price_no_update_yet_raises():
    contract = _deploy()
    contract.register_feed(args=["BTC", SOURCES_2]).transact()
    with pytest.raises(Exception, match="no valid price"):
        contract.get_price(args=["BTC"]).call()


def test_get_update_unknown_id_raises():
    contract = _deploy()
    with pytest.raises(Exception, match="not found"):
        contract.get_update(args=["999"]).call()


# ---- Case-insensitive asset handling -----------------------------------


def test_asset_name_is_case_insensitive_for_lookups(client):
    _install_mocks(client, price=1.0)
    contract = _deploy()
    contract.register_feed(args=["BTC", SOURCES_2]).transact()
    contract.refresh(args=["btc"]).transact()   # different case
    assert contract.has_feed(args=["BtC"]).call() is True

    feed = json.loads(contract.get_feed(args=["BTC"]).call())
    assert feed["asset"] == "btc"
    assert feed["display"] == "BTC"
    assert feed["last_status"] == "OK"
