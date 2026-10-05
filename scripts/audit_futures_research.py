"""Audit a frozen search without reranking or altering its original results."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from paper_trading.research_audit import audit_day_only_trades


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("experiment", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    manifest = json.loads((args.experiment / "manifest.json").read_text(encoding="utf-8"))
    if manifest["risk"]["holding_policy"] != "day_only":
        raise ValueError("This audit only applies to day_only research")
    raw = (args.experiment / "results.json").read_bytes()
    result = json.loads(raw)
    rows = result["training"] + result["validation"] + result["historical_test"] + sum(result["stress"].values(), [])
    audits = [{"candidate_id": row["candidate_id"], "segment": row["segment"], "scenario": row["scenario"],
               **audit_day_only_trades(row["trades"])} for row in rows]
    output = {"raw_results_sha256": hashlib.sha256(raw).hexdigest(),
              "replay_count": len(rows), "affected_replays": sum(not r["session_check_passed"] for r in audits),
              "audits": audits, "raw_results_modified": False, "selection_modified": False}
    with args.out.open("x", encoding="utf-8") as stream:
        json.dump(output, stream, ensure_ascii=False, indent=2, allow_nan=False)
    print(json.dumps({"replays": len(rows), "affected": output["affected_replays"], "output": str(args.out)}))


if __name__ == "__main__":
    main()
