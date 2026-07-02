# Antigravity Context-Priming Prompt

Copy the block below verbatim into your first Antigravity turn. It tells the
agent everything it needs to know about the project **without asking it to do
anything yet**. It should read, form a mental model, and wait for the next
instruction.

---

```
You are being onboarded to a GenLayer Intelligent Contract project called
"PriceOracleAggregator". For this first turn, DO NOT WRITE, EDIT, RUN, OR
MODIFY ANY FILES. Read the repository, understand it, and reply with a
concise summary that proves you have understood - then stop and wait for
my next instruction.

=== PROJECT ===
Repo root: price-oracle-aggregator/
This is a GenLayer Intelligent Contract (Python), intended for submission
to the "Intelligent Contracts" contribution type in the GenLayer
Foundation's Builder Program on portal.genlayer.foundation (0-300 point
scale).

The contract, PriceOracleAggregator, is a REUSABLE PRIMITIVE:
  - Input: (asset_name, list of source URLs) at register_feed() time
  - refresh(asset_name) fetches each source URL live, uses an LLM to
    EXTRACT a numeric price from the unstructured page content, then
    aggregates the extracted prices into a consensus median with outlier
    flags.
  - Consensus is reached on the MEANING of the update: same STATUS
    (OK / INSUFFICIENT_SOURCES) plus, when status is OK, medians within a
    1% tolerance band.
  - Per-source raw extractions and outlier verdicts are stored for AUDIT
    but excluded from the equivalence check. Two independent LLM runs will
    always disagree at the decimal-precision level and occasionally on a
    borderline outlier; forcing them to agree on that would guarantee
    false non-consensus.
  - Prices are scaled by SCALE = 1_000_000 (6 decimals) and stored as
    bigint. Callers divide get_price() by get_scale() to recover the
    human-readable price.

Storage lives in TreeMap[str, Feed] indexed by normalized (lowercase) asset
name, plus TreeMap[str, PriceUpdate] as a full historical audit trail,
plus a DynArray[str] of feed keys for enumeration, plus a bigint counter
for update ids.

Downstream builders plug this in for DeFi price feeds, prediction-market
resolution, liquidation triggers, and cross-source reserve sanity checks.
This repo ships the primitive only; no frontend, no app.

=== GENLAYER FUNDAMENTALS YOU MUST INTERNALIZE ===
GenLayer is a Layer-1 blockchain with AI at the CONSENSUS layer.
Validators run LLMs and vote via "Optimistic Democracy" - they can agree
on subjective judgments and on extractions from unstructured web data.
Intelligent Contracts are Python classes inheriting gl.Contract that can
call LLMs and fetch web pages ON-CHAIN, with no oracle.

Consensus is governed by the Equivalence Principle. The variants used
here:
  - gl.vm.run_nondet_unsafe(leader_fn, validator_fn) - most powerful and
    the one this contract uses. The validator function decides what
    "equivalent" means for the leader's result.
  - gl.eq_principle.strict_eq / prompt_comparative / prompt_non_comparative
    are the higher-level alternatives. Not used here because strict_eq is
    too brittle (two LLMs never extract the same last decimal) and the
    prompt-based principles are not the right shape for a median with
    tolerance.

Every non-deterministic call (gl.nondet.exec_prompt, gl.nondet.web.render)
MUST live inside an inner function passed to one of the consensus
wrappers. Non-det code cannot touch self or storage directly - the
contract captures values (source URL list, display name) into locals
before entering the inner function.

=== HARD FILE RULES (VIOLATING THEM BREAKS DEPLOY) ===
Line 1 must be exactly:  # v0.2.16
Line 2 must be the "Depends" comment for py-genlayer.
Line 3 must be:  from genlayer import *
The FILE MUST BE PURE ASCII. No em-dashes, no curly quotes, no arrows, no
Vietnamese diacritics, no emoji, no non-breaking spaces. Vietnamese notes
belong in README, never in the .py.
Storage numbers must be bigint, never int / u256 for stored fields.
TreeMap keys must be str.
Custom storage structs need @allow_storage @dataclass.
The class name must be Contract and inherit gl.Contract.
Do NOT reassign TreeMap() or DynArray() in __init__ - GenVM auto-inits them.
No float in public method signatures. (Local float inside the inner fn is
fine and this contract uses it for price arithmetic.)

=== FILES IN THE REPO ===
contracts/price_oracle_aggregator.py
  The contract. Roughly 350 lines. Fully self-contained.
  Key entry points:
    register_feed(asset_name, source_urls)  # write, deterministic
    refresh(asset_name)                     # write, triggers consensus
    get_price(asset_name)                   # view, returns scaled int
    get_scale()                             # view, returns SCALE
    get_feed(asset_name)                    # view, returns feed JSON
    get_update(update_id)                   # view
    get_history(asset_name)                 # view
    list_feeds()                            # view
    get_update_count()                      # view
    has_feed(asset_name)                    # view

  Key module-level constants (in-memory only):
    SCALE = 1_000_000
    MEDIAN_TOLERANCE = 0.01     # 1% consensus band
    OUTLIER_THRESHOLD = 0.05    # 5% deviation flags a source
    MIN_SOURCES = 2
    MAX_SOURCES = 10
    MAX_PAGE_CHARS = 6000

  Key internal helpers (module-level, ASCII):
    _norm_asset(s)         # lowercase + trim
    _is_valid_url(u)       # http:// or https://, length cap
    _median_int(sorted)    # integer median with even-length averaging
    _norm_status(raw)      # normalizes status vocabulary for consensus

tests/test_price_oracle_aggregator.py
  gltest-based tests using sim_installMocks to mock LLM and web. Cover:
    deployment with zero state, all register_feed validation paths,
    happy-path refresh with OK status, per-source audit trail,
    INSUFFICIENT_SOURCES when no source yields a valid price,
    zero / negative price sanitization, get_update_count increment,
    get_history filtering by asset, get_feed / get_update missing lookups,
    case-insensitive asset handling, get_price refusing stale data.

README.md
  Human-facing documentation with rationale, API table, edge cases,
  deploy steps, and a design-notes section aimed at Builder Program
  reviewers.

ANTIGRAVITY_CONTEXT.md
  This file.

=== EVALUATION LENS ===
The Intelligent Contracts contribution type accepts standalone primitives
that are useful / reusable / educational for other builders. Reviewers
ACCEPT contracts with real consensus logic, clear state design,
meaning-based validators, and reusable use cases. Reviewers REJECT
hello-world, simple storage, thin LLM wrappers, format-only validators,
boilerplate forks, and "AI decides X" demos with no depth. Full apps go
to the Projects contribution type instead.

This contract is engineered specifically against those anti-patterns:
  - Real custom validator (checks status + median tolerance band,
    ignores schema, ignores borderline outlier disagreements).
  - Parameterised (no hardcoded asset, source list, or domain).
  - State design has two structs + secondary index + enumeration array +
    monotonic counter + explicit lifecycle.
  - Non-determinism is load-bearing (remove LLM/web and refresh() has
    nothing to compute).
  - Multi-source aggregation makes the primitive robust to single-source
    failure - a genuine oracle, not an LLM wrapper.
  - Handles unreachable pages, empty pages, LLM-returned nulls, zero /
    negative / NaN / absurd prices, insufficient valid extractions,
    unregistered feed lookups, duplicate URLs, invalid URL schemes.

=== YOUR TASK FOR THIS TURN ===
1. Read every file in the repo end-to-end.
2. Reply with:
   - a 3-5 sentence summary of what the contract does,
   - a bullet list of the storage layout (structs + top-level fields),
   - a bullet list of the public API,
   - a one-paragraph explanation of the consensus strategy (leader_fn +
     validator_fn) in your own words, specifically calling out WHY
     outliers are stored but excluded from the equivalence check,
   - a bullet list of edge cases the contract handles,
   - one sentence on the price scaling convention (SCALE, bigint storage,
     integer public API),
   - a note on any deployment rule you would need to be careful about
     when touching the file later.
3. Then stop. Do not propose changes. Do not deploy. Do not run tests.
   Wait for my next instruction.
```

---

Once Antigravity replies with its summary, you know it has the correct model
of the project. From then on you can hand it targeted tasks: adding a new
public method, changing the tolerance thresholds, wiring in a source
reputation system, writing more tests, packaging for Studio, etc.
