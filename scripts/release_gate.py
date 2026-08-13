import argparse
import json

from pico.evaluation.release_gate import evaluate_release_gate_file


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("artifact")
    parser.add_argument("--minimum-pass-rate", type=float, default=1.0)
    parser.add_argument("--minimum-verifier-pass-rate", type=float, default=1.0)
    args = parser.parse_args()
    result = evaluate_release_gate_file(
        args.artifact,
        minimum_pass_rate=args.minimum_pass_rate,
        minimum_verifier_pass_rate=args.minimum_verifier_pass_rate,
    )
    print(json.dumps(result.to_dict(), indent=2, sort_keys=True))
    raise SystemExit(0 if result.passed else 1)


if __name__ == "__main__":
    main()
