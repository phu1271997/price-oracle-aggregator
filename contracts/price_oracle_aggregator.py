# v0.2.16
# { "Depends": "py-genlayer:1jb45aa8ynh2a9c9xn3b7qqh8sm5q93hwfp7jqmwsfhh8jpz09h6" }
from genlayer import *

import json
import typing
from dataclasses import dataclass

# PriceOracleAggregator - a reusable GenLayer primitive.
#
# Given (asset_name, list of source URLs), this contract lets a decentralized
# LLM jury read each source page LIVE, extract a numeric price from the
# unstructured HTML/text, and aggregate the extracted prices into a
# consensus median with outlier flags - no Chainlink, no off-chain relayer,
# no trusted oracle. The LLM does what a human would do: read a coin
# tracker page and find the current price.
#
# Consensus is reached on the MEANING of the update:
#   1. The same STATUS (OK / INSUFFICIENT_SOURCES)
#   2. When status is OK: medians within a 1% tolerance band
#
# Per-source extractions and outlier flags are stored for audit but are
# NOT part of the equivalence check. Two LLMs will always disagree on the
# exact last digit and occasionally on a borderline outlier; forcing them
# to agree on those would guarantee false non-consensus. The tolerance-band
# median is the MEANING they must agree on.
#
# Prices are scaled by SCALE (1e6) and stored as bigint. Public methods
# take and return integers in scaled form; callers divide by SCALE (or
# call get_scale()) to recover the human-readable price.
#
# Downstream primitive uses:
#   - DeFi price feeds for tokens quoted across many aggregator sites
#   - Prediction-market resolution (asset price at deadline)
#   - Liquidation trigger oracles for lending vaults
#   - Reserve / TVL sanity checks with cross-source outlier flagging
#
# This contract is deliberately generic. It hardcodes no asset, no source
# list, and no domain. All configuration is per-feed, supplied at
# register_feed() time by the caller.


# --- Module-level constants (in-memory only, not persisted state) --------

SCALE = 1_000_000          # price = stored_int / SCALE
MEDIAN_TOLERANCE = 0.01    # validator agrees if median within +/- 1% of leader
OUTLIER_THRESHOLD = 0.05   # a source is an outlier if > 5% from the median
MIN_SOURCES = 2
MAX_SOURCES = 10
MAX_PAGE_CHARS = 6000
MAX_ASSET_NAME = 50
MAX_URL_LEN = 500


# --- Persisted structs ---------------------------------------------------


@allow_storage
@dataclass
class Feed:
    asset: str             # normalized (lowercase, trimmed)
    display: str           # original casing supplied by caller
    sources: str           # JSON-encoded list of source URLs
    last_status: str       # OK | INSUFFICIENT_SOURCES | NO_UPDATE
    last_median: bigint    # scaled by SCALE, 0 when no valid data
    last_outliers: str     # JSON-encoded list of URLs flagged as outliers
    last_used: bigint      # number of sources counted in the median
    last_update_id: bigint # id into `updates`; 0 when none
    updates_count: bigint  # total historical refreshes


@allow_storage
@dataclass
class PriceUpdate:
    asset: str
    status: str
    median: bigint         # scaled
    outliers: str          # JSON list of URLs
    sources_used: bigint
    per_source: str        # JSON list of {url, price_scaled, found}
    order: bigint


# --- Pure helpers (no storage, no nondet) --------------------------------


def _norm_asset(s: str) -> str:
    return (s or "").strip().lower()


def _is_valid_url(u: str) -> bool:
    if not u or len(u) > MAX_URL_LEN:
        return False
    return u.startswith("http://") or u.startswith("https://")


def _median_int(sorted_prices: list) -> int:
    """Median of a sorted list of ints. Even-length list averages the two middles (floor)."""
    n = len(sorted_prices)
    if n == 0:
        return 0
    mid = n // 2
    if n % 2 == 1:
        return int(sorted_prices[mid])
    return int((sorted_prices[mid - 1] + sorted_prices[mid]) // 2)


def _norm_status(raw: typing.Any) -> str:
    v = str(raw or "").strip().upper()
    if "OK" in v:
        return "OK"
    if "INSUF" in v or "NONE" in v or "EMPTY" in v:
        return "INSUFFICIENT_SOURCES"
    return "INSUFFICIENT_SOURCES"


# --- The contract --------------------------------------------------------


class Contract(gl.Contract):
    __gl_allow_storage__ = True
    __gl_contract__ = True

    # normalized asset -> Feed config
    feeds: TreeMap[str, Feed]
    # update id (stringified counter) -> PriceUpdate
    updates: TreeMap[str, PriceUpdate]
    # id of the next PriceUpdate to write
    next_update_id: bigint
    # ordered list of registered feed keys, for enumeration
    feed_keys: DynArray[str]

    def __init__(self):
        self.next_update_id = bigint(0)

    # --- WRITE: register or update a feed's source configuration ---------

    @gl.public.write
    def register_feed(self, asset_name: str, source_urls: DynArray[str]) -> None:
        """Register a new feed or replace the source list of an existing one.

        Deterministic (no LLM / no web). Cheap. Does NOT trigger a price
        refresh - call refresh(asset_name) for that.
        """
        if asset_name is None or not asset_name.strip():
            raise gl.vm.UserError("asset_name must not be empty")
        display = asset_name.strip()
        norm = _norm_asset(asset_name)
        if len(norm) > MAX_ASSET_NAME:
            raise gl.vm.UserError("asset_name too long (max 50 chars)")

        urls = []
        for u in source_urls:
            urls.append(str(u).strip())

        if len(urls) < MIN_SOURCES:
            raise gl.vm.UserError("need at least 2 source URLs")
        if len(urls) > MAX_SOURCES:
            raise gl.vm.UserError("too many source URLs (max 10)")
        for u in urls:
            if not _is_valid_url(u):
                raise gl.vm.UserError("invalid URL: must start with http:// or https://")
        if len(set(urls)) != len(urls):
            raise gl.vm.UserError("source URLs must be unique")

        sources_json = json.dumps(urls)

        if norm in self.feeds:
            existing = self.feeds[norm]
            self.feeds[norm] = Feed(
                asset=norm,
                display=display,
                sources=sources_json,
                last_status=existing.last_status,
                last_median=existing.last_median,
                last_outliers=existing.last_outliers,
                last_used=existing.last_used,
                last_update_id=existing.last_update_id,
                updates_count=existing.updates_count,
            )
        else:
            self.feeds[norm] = Feed(
                asset=norm,
                display=display,
                sources=sources_json,
                last_status="NO_UPDATE",
                last_median=bigint(0),
                last_outliers="[]",
                last_used=bigint(0),
                last_update_id=bigint(0),
                updates_count=bigint(0),
            )
            self.feed_keys.append(norm)

    # --- WRITE: trigger a fresh consensus price reading ------------------

    @gl.public.write
    def refresh(self, asset_name: str) -> None:
        """Fetch every source, extract a price via LLM, and record the median.

        Non-deterministic. Consensus is reached on (status, median-within-tolerance).
        Outlier verdict is recorded but NOT part of the equivalence check.
        """
        norm = _norm_asset(asset_name)
        if norm not in self.feeds:
            raise gl.vm.UserError("feed not registered")

        # Capture values into locals BEFORE the inner function - the
        # non-deterministic block must not touch `self` or storage.
        feed_snapshot = self.feeds[norm]
        urls = json.loads(feed_snapshot.sources)
        asset_display = feed_snapshot.display

        def leader_fn():
            per_source = []
            for url in urls:
                try:
                    page = gl.nondet.web.render(url, mode="text")
                    evidence = (page or "")[:MAX_PAGE_CHARS]
                except Exception:
                    per_source.append({"url": url, "price": None, "found": False})
                    continue

                if not evidence.strip():
                    per_source.append({"url": url, "price": None, "found": False})
                    continue

                prompt = (
                    "You are a numeric price extractor. Read the page content "
                    "below and find the CURRENT price of the asset in question. "
                    "Return the price as a plain number in the quoted fiat "
                    "(usually USD), without currency symbols, thousands "
                    "separators, or units.\n\n"
                    "ASSET: " + asset_display + "\n\n"
                    "PAGE CONTENT (may be truncated):\n"
                    "---\n" + evidence + "\n---\n\n"
                    "Rules:\n"
                    "  - Return a number ONLY if a price for this asset is "
                    "clearly stated on the page.\n"
                    "  - If several prices are shown, return the one most "
                    "prominently labeled as the current spot / market price.\n"
                    "  - If no price for this asset is visible, return null.\n"
                    "  - Do NOT guess, extrapolate, or use out-of-band "
                    "knowledge. When unsure, return null.\n\n"
                    "Respond ONLY as JSON:\n"
                    '{"price": <number or null>, "found": <true or false>}'
                )

                try:
                    res = gl.nondet.exec_prompt(prompt, response_format="json")
                except Exception:
                    per_source.append({"url": url, "price": None, "found": False})
                    continue

                raw_price = res.get("price")
                found = bool(res.get("found", False))

                if raw_price is None or not found:
                    per_source.append({"url": url, "price": None, "found": False})
                    continue

                try:
                    px = float(raw_price)
                except Exception:
                    per_source.append({"url": url, "price": None, "found": False})
                    continue

                # Reject non-positive and non-finite values (px != px catches NaN).
                if px <= 0 or px != px or px > 1e18:
                    per_source.append({"url": url, "price": None, "found": False})
                    continue

                scaled = int(round(px * SCALE))
                per_source.append({"url": url, "price": scaled, "found": True})

            # Deterministic ordering for storage.
            per_source_sorted = sorted(per_source, key=lambda x: x["url"])

            valid_prices = sorted(
                [p["price"] for p in per_source_sorted if p["found"] and p["price"] is not None]
            )

            if len(valid_prices) < MIN_SOURCES:
                return json.dumps(
                    {
                        "status": "INSUFFICIENT_SOURCES",
                        "median": 0,
                        "outliers": [],
                        "sources_used": len(valid_prices),
                        "per_source": per_source_sorted,
                    },
                    sort_keys=True,
                )

            median = _median_int(valid_prices)

            outliers = []
            if median > 0:
                for p in per_source_sorted:
                    if not (p["found"] and p["price"] is not None):
                        continue
                    dev = abs(int(p["price"]) - median) / median
                    if dev > OUTLIER_THRESHOLD:
                        outliers.append(p["url"])
            outliers = sorted(outliers)

            return json.dumps(
                {
                    "status": "OK",
                    "median": median,
                    "outliers": outliers,
                    "sources_used": len(valid_prices),
                    "per_source": per_source_sorted,
                },
                sort_keys=True,
            )

        def validator_fn(leader_res: typing.Any) -> bool:
            # Consensus rule: same MEANING, not same wording.
            #   1. Same status.
            #   2. When status is OK, medians agree within MEDIAN_TOLERANCE.
            # Per-source raw extractions and outlier verdict are stored for
            # audit but excluded from the equivalence check - borderline
            # cases would otherwise cause false non-consensus.
            if not isinstance(leader_res, gl.vm.Return):
                return False
            try:
                leader = json.loads(leader_res.calldata)
            except Exception:
                return False
            try:
                mine = json.loads(leader_fn())
            except Exception:
                return False

            if _norm_status(leader.get("status")) != _norm_status(mine.get("status")):
                return False
            if _norm_status(leader.get("status")) != "OK":
                return True

            lm = int(leader.get("median", 0))
            mm = int(mine.get("median", 0))
            if lm == 0 or mm == 0:
                return lm == mm
            denom = max(lm, mm)
            if abs(lm - mm) / denom > MEDIAN_TOLERANCE:
                return False
            return True

        raw = gl.vm.run_nondet_unsafe(leader_fn, validator_fn)
        p = json.loads(raw)

        # --- Deterministic state update from the consensus payload -------

        uid = str(self.next_update_id)
        status = _norm_status(p.get("status"))
        median_val = int(p.get("median", 0))
        if median_val < 0:
            median_val = 0
        outliers_str = json.dumps(p.get("outliers", []))[:1500]
        per_source_str = json.dumps(p.get("per_source", []))[:4000]
        sources_used = int(p.get("sources_used", 0))
        if sources_used < 0:
            sources_used = 0

        self.updates[uid] = PriceUpdate(
            asset=norm,
            status=status,
            median=bigint(median_val),
            outliers=outliers_str,
            sources_used=bigint(sources_used),
            per_source=per_source_str,
            order=self.next_update_id,
        )

        old = self.feeds[norm]
        self.feeds[norm] = Feed(
            asset=old.asset,
            display=old.display,
            sources=old.sources,
            last_status=status,
            last_median=bigint(median_val),
            last_outliers=outliers_str,
            last_used=bigint(sources_used),
            last_update_id=self.next_update_id,
            updates_count=old.updates_count + bigint(1),
        )

        self.next_update_id = self.next_update_id + bigint(1)

    # --- VIEWS -----------------------------------------------------------

    @gl.public.view
    def get_feed(self, asset_name: str) -> str:
        norm = _norm_asset(asset_name)
        if norm not in self.feeds:
            raise gl.vm.UserError("feed not registered")
        f = self.feeds[norm]
        return json.dumps(
            {
                "asset": f.asset,
                "display": f.display,
                "sources": json.loads(f.sources),
                "last_status": f.last_status,
                "last_median_scaled": int(f.last_median),
                "last_outliers": json.loads(f.last_outliers),
                "last_sources_used": int(f.last_used),
                "last_update_id": int(f.last_update_id),
                "updates_count": int(f.updates_count),
                "scale": SCALE,
            }
        )

    @gl.public.view
    def get_price(self, asset_name: str) -> int:
        """Latest median price scaled by SCALE (1e6). Raises if no valid update yet."""
        norm = _norm_asset(asset_name)
        if norm not in self.feeds:
            raise gl.vm.UserError("feed not registered")
        f = self.feeds[norm]
        if f.last_status != "OK":
            raise gl.vm.UserError("no valid price update yet for this feed")
        return int(f.last_median)

    @gl.public.view
    def get_scale(self) -> int:
        return SCALE

    @gl.public.view
    def get_update(self, update_id: str) -> str:
        if update_id not in self.updates:
            raise gl.vm.UserError("update not found")
        u = self.updates[update_id]
        return json.dumps(
            {
                "id": update_id,
                "asset": u.asset,
                "status": u.status,
                "median_scaled": int(u.median),
                "outliers": json.loads(u.outliers),
                "sources_used": int(u.sources_used),
                "per_source": json.loads(u.per_source),
                "order": int(u.order),
            }
        )

    @gl.public.view
    def get_history(self, asset_name: str) -> str:
        norm = _norm_asset(asset_name)
        out = []
        for i in range(int(self.next_update_id)):
            uid = str(i)
            if uid in self.updates:
                u = self.updates[uid]
                if u.asset == norm:
                    out.append(json.loads(self.get_update(uid)))
        return json.dumps(out)

    @gl.public.view
    def list_feeds(self) -> str:
        out = []
        for k in self.feed_keys:
            key_str = str(k)
            if key_str in self.feeds:
                out.append(key_str)
        return json.dumps(out)

    @gl.public.view
    def get_update_count(self) -> int:
        return int(self.next_update_id)

    @gl.public.view
    def has_feed(self, asset_name: str) -> bool:
        norm = _norm_asset(asset_name)
        return norm in self.feeds
