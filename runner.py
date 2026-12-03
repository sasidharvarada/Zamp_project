"""Run the solution end to end with no manual steps.

    python runner.py                          # uses ./data, prints a summary
    python runner.py path/to/data_dir         # any dataset in the kit's format
    python runner.py data --out result.json   # also save the matches

It calls solve(data_dir, prices, llm) exactly as the official scorer does. The LLM is used
only if llm.py is present and OPENROUTER_API_KEY is set; otherwise the engine runs on its
rules alone. If run.py and an answers file are present, it also prints the official score.
"""

from __future__ import annotations

import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from solve import solve  # noqa: E402

DEFAULT_PRICES = {"correct_match": 500, "wrong_match": -2000, "review": -100,
                  "review_was_right_bonus": 300, "llm_inr_multiplier": 100}


def make_llm():
    """The kit's LLM client when available (it is the only allowed way to call a model)."""
    if not os.environ.get("OPENROUTER_API_KEY"):
        return None
    try:
        from llm import LLM
    except ImportError:
        return None
    return LLM(cache_path=os.path.join(HERE, ".llm_cache.jsonl"))


def main() -> None:
    args = sys.argv[1:]
    out = None
    if "--out" in args:
        i = args.index("--out")
        out = args[i + 1] if i + 1 < len(args) else "result.json"
        del args[i:i + 2]
    data_dir = os.path.abspath(args[0]) if args else os.path.join(HERE, "data")
    if not os.path.isdir(data_dir):
        sys.exit(f"data folder not found: {data_dir}")
    llm = make_llm()
    t0 = time.perf_counter()
    result = solve(data_dir, dict(DEFAULT_PRICES), llm)
    elapsed = time.perf_counter() - t0
    if out:
        with open(out, "w") as f:
            json.dump(result, f, indent=1)
    print(f"{len(result['matches'])} matches, {len(result['needs_review'])} for review "
          f"in {elapsed:.1f}s (LLM {'on' if llm else 'off'})" + (f" -> {out}" if out else ""))
    answers = os.path.join(HERE, "answers_dev.json")
    if os.path.isfile(answers) and os.path.isfile(os.path.join(HERE, "run.py")):
        from run import score
        with open(answers) as f:
            summary, _, _ = score(result, json.load(f), DEFAULT_PRICES, getattr(llm, "spent_usd", 0.0))
        print(json.dumps(summary))


if __name__ == "__main__":
    main()
