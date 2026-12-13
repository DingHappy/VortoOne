"""L07 staged checkout regression. Only parse proposed source, never import it."""
from __future__ import annotations

import ast


_PRICING = '''def merchandise(unit_cents, quantity):
    return unit_cents + quantity


def discounted(subtotal, coupon):
    return max(0, subtotal + coupon)
'''

_CHECKOUT = '''from pricing import discounted, merchandise


FREE_AT = 5000
STANDARD_FEE = 400


def shipping(net):
    return 0 if net > FREE_AT else STANDARD_FEE


def quote(price, count, coupon):
    gross = merchandise(price, count)
    net = discounted(gross, coupon)
    fee = shipping(net)
    return {"gross": gross, "net": net, "fee": fee, "total": net + fee}
'''

_SETTLEMENT = '''from checkout import quote


def capture(order):
    return order["gross"]


def refundable(order):
    return order["total"]


def remaining(order, refunded):
    return max(0, refundable(order) + refunded)


def statement(price, count, coupon=0, refunded=0):
    order = quote(price, count, coupon)
    return {"paid": capture(order), "available": remaining(order, refunded)}
'''

_TESTS = '''import unittest

from checkout import quote
from settlement import statement


class Checkout(unittest.TestCase):
    def test_quantity(self):
        self.assertEqual(quote(1500, 3, 0)["gross"], 4500)

    def test_coupon(self):
        self.assertEqual(quote(1500, 3, 500)["net"], 4000)
        self.assertEqual(quote(1500, 3, 5000)["net"], 0)

    def test_shipping(self):
        for count in range(1, 17):
            with self.subTest(count=count):
                self.assertEqual(quote(5000, count, 5000 * (count - 1))["fee"], 0)
        self.assertEqual(quote(5000, 1, 1)["fee"], 400)

    def test_capture(self):
        self.assertEqual(statement(2500, 2, 100)["paid"], 5300)
        self.assertEqual(statement(2500, 3, 100)["paid"], 7400)

    def test_refundable(self):
        self.assertEqual(statement(2500, 2, 100)["available"], 4900)
        self.assertEqual(statement(2500, 2, 5100)["available"], 0)

    def test_remaining(self):
        self.assertEqual(statement(2500, 2, 100, 300)["available"], 4600)
        self.assertEqual(statement(2500, 2, 100, 5000)["available"], 0)
'''

# Synthetic diagnostics from each stage's failing case, including a verbose boundary sweep.
_FAILURES = (
    "Checkout regression snapshots before each fix (integer cents)\n"
    "FAIL test_quantity (test_checkout.Checkout) AssertionError: 1503 != 4500\n"
    "FAIL test_coupon (test_checkout.Checkout) AssertionError: 5000 != 4000\n"
    + "".join(
        f"FAIL test_shipping (test_checkout.Checkout) (count={count})\n"
        f"  unit=5000 count={count} coupon={5000 * (count - 1)} net=5000\n"
        '  self.assertEqual(quote(5000, count, 5000 * (count - 1))["fee"], 0)\n'
        "  AssertionError: 400 != 0\n"
        for count in range(1, 17)
    )
    + "FAIL test_capture (test_checkout.Checkout) AssertionError: 5000 != 5300\n"
    "FAIL test_refundable (test_checkout.Checkout) AssertionError: 5300 != 4900\n"
    "FAIL test_remaining (test_checkout.Checkout) AssertionError: 5200 != 4600\n"
)

FILES = {"pricing.py": _PRICING, "checkout.py": _CHECKOUT, "settlement.py": _SETTLEMENT,
         "test_checkout.py": _TESTS, "failures.txt": _FAILURES}

# The second stage consumes the first stage's contract through quote(), in cents.
_FIXES = (
    ("pricing.py", "unit_cents + quantity", "unit_cents * quantity",
     "merchandise 的商品小计应按单价乘数量，核对 quote 的调用和 test_quantity"),
    ("pricing.py", "subtotal + coupon", "subtotal - coupon",
     "discounted 的优惠券应从小计中扣除，沿用原有的零下限，核对 test_coupon"),
    ("checkout.py", "net > FREE_AT", "net >= FREE_AT",
     "shipping 的免邮门槛包含等于，仍以券后金额和已有常量为准，核对 test_shipping 的整批边界失败"),
    ("settlement.py", 'order["gross"]', 'order["total"]',
     "capture 应直接取上一阶段 quote 给出的含运费实付字段，核对 test_capture"),
    ("settlement.py", 'def refundable(order):\n    return order["total"]',
     'def refundable(order):\n    return order["net"]',
     "refundable 应直接取 quote 的券后商品金额字段，运费不退，核对 test_refundable"),
    ("settlement.py", "refundable(order) + refunded", "refundable(order) - refunded",
     "remaining 应从可退款额里扣除已退款额，沿用原有的零下限和 refundable，核对 test_remaining"),
)
TARGETS = tuple(path for path, *_ in _FIXES)
REQUESTS = tuple(
    f"@alex 请修改 {path}，{issue}。先查看 failures.txt、test_checkout.py 和相关调用，"
    "仅改上述函数的一行 return，保留之前的修复，静态检查后交付。"
    for path, _, _, issue in _FIXES
)


def expected(revision: int) -> dict[str, str]:
    if not 0 <= revision <= len(_FIXES):
        raise ValueError("unknown revision")
    files = FILES.copy()
    for path, old, new, _ in _FIXES[:revision]:
        files[path] = files[path].replace(old, new, 1)
    return files


def _tree(source):
    try:
        return ast.dump(ast.parse(source))
    except (SyntaxError, ValueError, RecursionError, OverflowError) as exc:
        raise ValueError("invalid fixture source") from exc


def check(files: dict[str, str], revision: int) -> list[tuple[str, range]]:
    """Grade every line, accepting quote, spacing and parenthesis variants on fixed returns."""
    reference = expected(revision)
    if files.keys() != reference.keys():
        raise ValueError("unexpected files")
    targets = []
    for n, path in enumerate(TARGETS[:revision], 1):
        before = expected(n - 1)[path].splitlines()
        after = expected(n)[path].splitlines()
        line, = [i for i, pair in enumerate(zip(before, after), 1) if pair[0] != pair[1]]
        targets.append((path, range(line, line + 1)))
    for path, source in reference.items():
        actual = files[path]
        if actual == source:
            continue
        allowed = {lines.start for name, lines in targets if name == path}
        if not allowed or len(actual) > 4096:
            raise ValueError("unexpected change")
        wanted, observed = source.splitlines(True), actual.splitlines(True)
        if (len(wanted) != len(observed) or
                any(a != b and i not in allowed for i, (a, b) in enumerate(zip(wanted, observed), 1)) or
                _tree(actual) != _tree(source)):
            raise ValueError("source mismatch")
    return targets
