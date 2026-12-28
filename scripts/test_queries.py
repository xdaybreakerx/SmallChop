"""Keep the documented PromQL identical to the expression that promtool tests."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parent.parent


class QueryTests(unittest.TestCase):
    def test_documented_error_ratio_is_the_tested_expression(self):
        rules = (ROOT / "scripts/testdata/error-ratio.rules.yml").read_text()
        expression = rules.split("expr: |-\n", 1)[1]
        documented = (ROOT / "OPERATIONS.md").read_text()
        blocks = [block.split("\n```", 1)[0] for block in documented.split("```promql\n")[1:]]
        normalised = [" ".join(" ".join(line for line in block.splitlines() if not line.startswith("#")).split())
                      for block in blocks]
        self.assertIn(" ".join(expression.split()), normalised)


if __name__ == "__main__":
    unittest.main()
