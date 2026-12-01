"""Check only the declared deterministic fixture regression suite."""
import argparse
import json
from pathlib import Path
from agent_harness.evals.contracts import load_dataset
from agent_harness.evals.gate import gate_failures

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("report", type=Path)
parser.add_argument("--dataset", type=Path, required=True)
parser.add_argument("--trials", type=int, default=2, choices=range(1, 21))
args = parser.parse_args()
report = json.loads(args.report.read_text(encoding="utf-8"))
dataset = load_dataset(args.dataset)
errors = gate_failures(report, dataset, trials_per_case=args.trials)
print(json.dumps({
    "passed": not errors,
    "failures": errors,
    "scope": "fixed synthetic integration suite",
}, indent=2))
raise SystemExit(bool(errors))
