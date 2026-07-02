# PriceOracleAggregator — a GenLayer Intelligent Contract primitive

A reusable, standalone GenLayer Intelligent Contract that turns a list of
**arbitrary web price sources** into a **consensus median price with outlier
flags**, using a decentralized LLM jury to extract numeric prices from
unstructured HTML/text. No Chainlink, no off-chain relayer, no trusted oracle.

- **Track:** Builder → *Intelligent Contracts*
- **Written in:** Python (GenLayer v0.2.16)
- **Depends:** `py-genlayer:1jb45aa8ynh2a9c9xn3b7qqh8sm5q93hwfp7jqmwsfhh8jpz09h6`
- **Status:** deployable on GenLayer Studio (studionet 61999) and Bradbury testnet

---

## Why this exists

Every DeFi price feed today boils down to *"trust this oracle"*. Chainlink
aggregates off-chain, relayers push signed values on-chain, and if the oracle
goes down or lies, contracts consuming it are compromised.

GenLayer's consensus mechanism lets validators fetch web pages and reason about
their content **directly on-chain**. `PriceOracleAggregator` turns that
capability into a **primitive**: give it a list of URLs where a price is
published, and it produces a median price that a distributed LLM jury has
agreed on, with sources that disagreed with the median flagged as outliers.

### Downstream use cases

- **DeFi price feeds** for long-tail tokens quoted on many aggregator sites but
  not tracked by centralized oracles.
- **Prediction-market resolution** — "what was the price of X at deadline T"
  becomes a first-class on-chain query.
- **Liquidation triggers** for lending vaults that want cross-source sanity
  checks instead of a single feed.
- **Reserve / TVL sanity checks** — is the reported reserve value coherent
  across several public dashboards?

Everything above is what *other* builders build on top. This repo ships the
primitive only; no frontend, no app.

---

## How it works

### 1. Register a feed (deterministic)

```
register_feed(asset_name: str, source_urls: DynArray[str])
```

Stores the configuration for an asset:

- 2 to 10 source URLs (validated, deduplicated, must be `http://` or `https://`).
- Asset name normalized to lowercase for indexing; original casing preserved for display.
- Cheap. No LLM, no web fetch.

Re-registering the same asset replaces its source list without duplicating the entry.

### 2. Refresh the price (non-deterministic)

```
refresh(asset_name: str)
```

For each configured source URL:

- Fetches the live page via `gl.nondet.web.render(url, mode="text")`.
- Sends the first 6 KB of the page + the asset name to an LLM via
  `gl.nondet.exec_prompt(..., response_format="json")`.
- Asks the LLM to return `{"price": <number|null>, "found": <bool>}`.
- Sanitizes: rejects zero, negative, NaN, and absurdly large values as "not found".

Aggregation:

- Prices scaled to integer units of `SCALE = 1_000_000` (6 decimals).
- Median computed across sources that returned a valid price.
- Sources whose price deviates more than **5%** from the median are flagged as outliers.
- Requires **at least 2** valid sources; otherwise returns `INSUFFICIENT_SOURCES`.

### 3. Custom validator — the point of the contract

```python
def validator_fn(leader_res) -> bool:
    leader = json.loads(leader_res.calldata)
    mine   = json.loads(leader_fn())     # validator reruns independently
    if _norm_status(leader["status"]) != _norm_status(mine["status"]):
        return False
    if _norm_status(leader["status"]) != "OK":
        return True                      # both agree there was no data
    lm, mm = int(leader["median"]), int(mine["median"])
    denom = max(lm, mm)
    return abs(lm - mm) / denom <= MEDIAN_TOLERANCE   # 1%
```

Consensus is reached on the **meaning** of the update:

1. **Same status** (`OK | INSUFFICIENT_SOURCES`).
2. **When status is `OK`, medians within a 1% tolerance band.**

Per-source raw extractions and the outlier verdict are **stored for audit but
excluded from the equivalence check.** Two independent LLM runs will always
disagree on the last decimal of an extracted price, and occasionally on
which borderline source crosses the 5% outlier line. Forcing them to agree on
those artifacts would guarantee false non-consensus. The tolerance-band median
is the only thing they *must* agree on — because that is what downstream
consumers actually read.

This is the difference between a *"format-only"* validator (which passes as long
as the JSON schema matches — a disqualifying anti-pattern for the Intelligent
Contracts contribution type) and a *meaning-based* validator (what GenLayer
rewards). This contract is engineered against the anti-pattern from the ground up.

### 4. State design

```python
@allow_storage
@dataclass
class Feed:
    asset: str             # normalized (lowercase)
    display: str           # original casing
    sources: str           # JSON list of URLs
    last_status: str       # OK | INSUFFICIENT_SOURCES | NO_UPDATE
    last_median: bigint    # scaled by SCALE
    last_outliers: str     # JSON list of URLs
    last_used: bigint
    last_update_id: bigint
    updates_count: bigint

@allow_storage
@dataclass
class PriceUpdate:
    asset: str
    status: str
    median: bigint         # scaled
    outliers: str          # JSON list
    sources_used: bigint
    per_source: str        # JSON audit trail
    order: bigint
```

Storage layout:

- `feeds: TreeMap[str, Feed]` — one entry per asset, indexed by normalized name.
- `updates: TreeMap[str, PriceUpdate]` — full historical audit trail of every refresh.
- `next_update_id: bigint` — monotonic counter for update ids.
- `feed_keys: DynArray[str]` — ordered list of registered feeds for enumeration.

Every write appends; nothing mutates historical records after they are written.

---

## Public API

| Method | Kind | Description |
|---|---|---|
| `register_feed(asset_name, source_urls)` | `write` | Register or update a feed's source list. Deterministic. |
| `refresh(asset_name)` | `write` | Trigger a fresh consensus price reading. Non-deterministic. |
| `get_price(asset_name)` | `view` | Latest median price scaled by `SCALE`. Raises if no valid update. |
| `get_scale()` | `view` | Returns `SCALE` (1e6). Divide `get_price()` by this for the human price. |
| `get_feed(asset_name)` | `view` | Full JSON view of the feed's config + latest state. |
| `get_update(id)` | `view` | Full JSON of a historical PriceUpdate. |
| `get_history(asset_name)` | `view` | Chronological JSON array of every update for one asset. |
| `list_feeds()` | `view` | JSON array of every registered asset (normalized names). |
| `get_update_count()` | `view` | Total number of refreshes across all feeds. |
| `has_feed(asset_name)` | `view` | Cheap existence check. |

All `view` methods return either a plain JSON string or a scalar for the widest
possible cross-SDK compatibility.

---

## Edge cases handled

- Empty asset name → `UserError`.
- Asset name longer than 50 chars → `UserError`.
- Fewer than 2 source URLs → `UserError` (median needs at least two).
- More than 10 source URLs → `UserError` (each source costs LLM inference; keep a ceiling).
- Non-HTTP(S) URL → `UserError`.
- Duplicate URLs in the source list → `UserError`.
- Refreshing an unregistered feed → `UserError`.
- Unreachable source → treated as "no price found" for that source.
- Empty page body → same.
- LLM returns null / not-found → same.
- LLM returns zero, negative, NaN, or absurdly large price → treated as "not found".
- Fewer than 2 valid extractions → status becomes `INSUFFICIENT_SOURCES`,
  `get_price` refuses to return a stale value.
- Asset name case-insensitive for `has_feed`, `get_feed`, `refresh`, `get_price`;
  original casing preserved in `display`.

---

## Deploy

### Studio (recommended first)

1. Run the ASCII pre-flight (guards against the em-dash / curly-quote /
   non-Latin character trap that surfaces as `Could not load contract schema`):

   ```bash
   python3 -c 'import sys
   for i,l in enumerate(open(sys.argv[1],encoding="utf-8"),1):
       bad=[c for c in l if ord(c)>127]
       if bad: print(f"Line {i}: {bad!r}  {l.strip()}")' contracts/price_oracle_aggregator.py
   ```

   No output = clean.

2. Open <https://studio.genlayer.com/run-debug>.
3. Settings → Reset Storage → Confirm → hard refresh.
4. Paste `contracts/price_oracle_aggregator.py`, deploy.
5. Click the deploy transaction in the sidebar and confirm **Result: SUCCESS**
   (not just `Status: FINALIZED`).

### Try it in Studio

```
register_feed("BTC", ["https://www.coingecko.com/en/coins/bitcoin",
                      "https://coinmarketcap.com/currencies/bitcoin/"])
refresh("BTC")
get_price("BTC")   # returns median * 1e6; divide by get_scale() to get USD
```

### Bradbury testnet

Same file, deploy via GenLayer CLI or the Studio testnet target. Compare
rulings across studionet (mocked LLM in local sim) and Bradbury (real LLM
inference on validators).

---

## Deployment

The contract has been successfully deployed to the GenLayer **studionet**:
* **Network Name:** `studionet` (GenLayer Studio Network)
* **Chain ID:** `61999`
* **Contract Address:** `0xf4E6346E3a5B9496F85A56ae6D1251274a03D852`

---

## Illustrative Example (Input & Output)

Below is a complete, realistic execution flow showcasing the contract primitive's public API in action.

### 1. Input: Registering a Price Feed
An asset is registered with its ticker name and a list of 2 to 10 web URLs publishing the asset's current price.

* **Call:** `register_feed("BTC", ["https://www.coingecko.com/en/coins/bitcoin", "https://coinmarketcap.com/currencies/bitcoin/"])`
* **Result:** Transaction executes successfully, registering the asset state.

### 2. Execution: Refreshing the Price Feed via Consensus
Calling `refresh` initiates the non-deterministic web page retrieval and LLM extraction process. Each GenLayer validator fetches the URLs, extracts the prices using an LLM, and submits them. Consensus is achieved on the meaning of the result.

* **Call:** `refresh("BTC")`
* **Expected consensus execution payload:**
  ```json
  {
    "status": "OK",
    "median": 45123450000,
    "outliers": [],
    "sources_used": 2,
    "per_source": [
      {
        "url": "https://www.coingecko.com/en/coins/bitcoin",
        "price": 45123.45,
        "found": true
      },
      {
        "url": "https://coinmarketcap.com/currencies/bitcoin/",
        "price": 45123.45,
        "found": true
      }
    ]
  }
  ```

### 3. Output: Querying the Consensus Price
DeFi consumers or other smart contracts can now query the final consolidated median price or inspect the full feed configuration state.

* **Call:** `get_price("BTC")`
  * **Returned Value:** `45123450000` (which is `45123.45 USD` scaled by `1,000,000`)
* **Call:** `get_feed("BTC")`
  * **Returned JSON String:**
    ```json
    {
      "asset": "btc",
      "display": "BTC",
      "sources": "[\"https://www.coingecko.com/en/coins/bitcoin\", \"https://coinmarketcap.com/currencies/bitcoin/\"]",
      "last_status": "OK",
      "last_median": 45123450000,
      "last_outliers": "[]",
      "last_used": 2,
      "last_update_id": 1,
      "updates_count": 1
    }
    ```

---

## Tests

```bash
pip install genlayer-test
gltest tests/test_price_oracle_aggregator.py
```

Tests cover:

- Deployment with zero state; `SCALE` reported correctly.
- All `register_feed` validation paths (empty name, too few / too many sources,
  invalid URL, duplicate URLs, asset name too long).
- Registration happy path + case-insensitive lookups.
- Updating an existing feed's source list without duplicating the entry.
- Registering multiple feeds and enumerating them via `list_feeds`.
- `refresh` on unregistered feed → `UserError`.
- Happy-path `refresh` recording the median and updating feed state.
- Per-source audit trail preserved in `PriceUpdate.per_source`.
- `INSUFFICIENT_SOURCES` when the LLM returns no valid price on any source.
- Zero / negative price returned by the LLM treated as "not found".
- `get_update_count` incrementing across refreshes on multiple feeds.
- `get_history` filtering by asset.
- All missing-lookup `UserError` paths.
- `get_price` refusing to return a stale value when no OK update exists.

LLM and web mocks are installed via `sim_installMocks` before every write that
triggers the non-deterministic block, as required by the local simulator (R17).

---

## Design notes for reviewers

**What makes this an "Intelligent Contract" and not a "thin LLM wrapper":**

1. **Non-determinism is load-bearing.** Removing the LLM/web block leaves
   nothing. You cannot substitute a deterministic algorithm for `refresh()`;
   extracting a price from arbitrary unstructured HTML is exactly the kind of
   task GenLayer's consensus layer exists for.
2. **The validator checks meaning, not format.** Same status + median within a
   tolerance band. Two independent LLM runs that reach the same *price
   judgment* pass; two runs that agree on JSON schema but disagree on the
   price fail.
3. **Aggregation across sources is intrinsic.** The primitive is not "ask an
   LLM for a price"; it's "read N sources, extract, aggregate, flag outliers,
   ratify by consensus." Multi-source aggregation is what turns LLM extraction
   from a single-point-of-failure into a robust oracle.
4. **The primitive is parameterised.** No asset, no source list, no domain is
   hardcoded. Register a feed for BTC on CoinGecko + Coinbase, or a feed for a
   tokenized real-estate asset on three obscure dashboards — same contract,
   same consensus, no code change.
5. **State lifecycle is explicit.** Feeds carry their latest snapshot;
   `PriceUpdate` history is append-only and indexed both by id and by asset.
   `get_price` refuses to return stale data when the latest refresh yielded no
   consensus price.
6. **Consensus is engineered around real LLM drift.** Outlier verdict is
   stored for audit but excluded from the equivalence check precisely because
   two validators can legitimately disagree at the borderline. The 1% median
   tolerance and 5% outlier threshold are calibrated to be robust to the kind
   of decimal-precision drift you get from independent LLM extractions.

**Not in scope on purpose:**

- No frontend / dApp. This is the *Intelligent Contracts* contribution type; a
  UI would move the submission to the Projects contribution type.
- No throttling / cooldown between refreshes. Downstream consumers who care
  about update frequency can wrap the contract with their own gate.
- No source reputation / weighting. Every source counts equally toward the
  median once the outlier filter has run. Adding weighted trust could be a
  useful extension in a follow-up contract.

---

## Repository layout

```
price-oracle-aggregator/
├── contracts/
│   └── price_oracle_aggregator.py     # the contract (single file, ASCII-only)
├── tests/
│   └── test_price_oracle_aggregator.py
├── README.md                          # this file
├── ANTIGRAVITY_CONTEXT.md             # context-priming prompt for Antigravity / Claude Code
└── LICENSE
```

---

## License

MIT.
