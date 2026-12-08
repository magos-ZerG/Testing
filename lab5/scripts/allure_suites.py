#!/usr/bin/env python3
"""Groups behave results in Allure "Suites": LR5 -> feature -> scenario.

allure-behave labels only the feature, so in the combined CI report (LR2 stages + LR5)
the scenarios would otherwise be listed loose at the top level.
"""

import json
import sys
from pathlib import Path

PARENT_SUITE = "ЛР5 · BDD аутентификация"


def main(results_dir: str) -> None:
    changed = 0
    for path in Path(results_dir).glob("*-result.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        labels = data.setdefault("labels", [])
        names = {label["name"] for label in labels}
        feature = next((label["value"] for label in labels if label["name"] == "feature"), None)
        if feature is None or "parentSuite" in names:
            continue
        labels += [{"name": "parentSuite", "value": PARENT_SUITE}, {"name": "suite", "value": feature}]
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        changed += 1
    print(f"Allure suites: grouped {changed} behave results under '{PARENT_SUITE}'")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "lab5/reports/allure-results")
