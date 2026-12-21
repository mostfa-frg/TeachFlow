"""Run the reproducible TeachFlow AI evaluation and write the results files.

Usage (from the repo root):
    python scripts/evaluate_ai.py                    # offline retrieval, guardrail and workflow checks
    python scripts/evaluate_ai.py --live             # also call the configured LLM provider
    python scripts/evaluate_ai.py --no-write         # print the summary only

The offline run never calls an LLM. Retrieval metrics are measured over an
in-memory Qdrant collection using the configured embedding backend, and the
report records which backend was actually used. Live generation results are
only reported when a provider is configured and --live is passed.
"""
import argparse
import json
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "backend"))

from app.ai.evaluation import render_markdown, run_evaluation  # noqa: E402


def summary(report: dict) -> dict:
    retrieval = report["retrieval"]
    return {
        "environment": report["environment"],
        "retrieval": {
            "embedding": retrieval["embedding"],
            "variants": {
                name: {
                    "metrics": variant["metrics"],
                    "latency_ms": variant["latency_ms"],
                    "reranker": variant.get("reranker"),
                }
                for name, variant in retrieval["variants"].items()
            },
        },
        "guardrails": report["guardrails"]["summary"],
        "workflows": report["workflows"]["summary"],
        "generation": (
            report["generation"].get("summary")
            if report["generation"].get("status") == "completed"
            else report["generation"]
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Call the configured LLM provider for generation cases.")
    parser.add_argument("--output", default=str(root / "docs" / "evaluation-results.json"))
    parser.add_argument("--markdown", default=str(root / "docs" / "evaluation-results.md"))
    parser.add_argument("--no-write", action="store_true", help="Do not write result files.")
    args = parser.parse_args()
    report = run_evaluation(live=args.live)
    if not args.no_write:
        Path(args.output).write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        Path(args.markdown).write_text(render_markdown(report), encoding="utf-8")
    print(json.dumps(summary(report), indent=2, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
