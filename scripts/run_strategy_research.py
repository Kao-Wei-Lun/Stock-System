"""Run frozen-config chronological paper research from an exported JSON dataset."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from paper_trading.research import evaluate_chronological
from paper_trading.cost_model import CostModel, get_product_spec
from paper_trading.risk_engine import RiskConfig
from paper_trading.strategy_engine import StrategyConfig


def main():
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    parser = argparse.ArgumentParser(description="固定版本的時間順序期貨研究；不下單、不改資料庫")
    parser.add_argument("input", type=Path, help="含 tx_bars、product_bars 及設定的 JSON")
    parser.add_argument("--out-dir", type=Path, default=Path("log/strategy_research"))
    args = parser.parse_args()
    source = json.loads(args.input.read_text(encoding="utf-8-sig"))
    result = evaluate_chronological(source["tx_bars"], source["product_bars"],
        risk_config=RiskConfig.from_dict(source.get("risk_config", {})),
        strategy_config=StrategyConfig.from_dict(source.get("strategy_config", {})),
        cost_model=CostModel.from_dict(source.get("cost_model", {})),
        product=get_product_spec(source.get("product_symbol", "TMF")))
    args.out_dir.mkdir(parents=True, exist_ok=True)
    path = args.out_dir / f"{result['experiment_id']}.json"
    if not path.exists():
        path.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    print(path)


if __name__ == "__main__":
    main()
