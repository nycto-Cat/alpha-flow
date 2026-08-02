"""Tests for canonical expression normalization."""

from __future__ import annotations

import unittest

from server.research.expr_canonical import canonical_hash, canonicalize_expression


class CanonicalExpressionTests(unittest.TestCase):
    def test_whitespace_equivalence(self) -> None:
        a = canonicalize_expression("Mean($close,5)")
        b = canonicalize_expression("Mean($close, 5)")
        self.assertEqual(a, b)
        self.assertEqual(canonical_hash(a), canonical_hash(b))

    def test_numeric_equivalence(self) -> None:
        a = canonicalize_expression("Mean($close,5.0)")
        b = canonicalize_expression("Mean($close,5)")
        self.assertEqual(a, b)

    def test_commutative_add(self) -> None:
        a = canonicalize_expression("Add($close,$volume)")
        b = canonicalize_expression("Add($volume,$close)")
        self.assertEqual(a, b)

    def test_non_commutative_ref_unchanged(self) -> None:
        a = canonicalize_expression("Ref($close,5)")
        b = canonicalize_expression("Ref($close,10)")
        self.assertNotEqual(a, b)


if __name__ == "__main__":
    unittest.main()
