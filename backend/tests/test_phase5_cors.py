"""Pure-Python unit tests for Phase 5A CORS_ORIGINS configuration parsing."""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.core.cors import DEFAULT_CORS_ORIGINS, parse_cors_origins  # noqa: E402


class CorsOriginsParsingTests(unittest.TestCase):
    def test_defaults_when_unset_or_blank(self) -> None:
        self.assertEqual(parse_cors_origins(None), list(DEFAULT_CORS_ORIGINS))
        self.assertEqual(parse_cors_origins(""), list(DEFAULT_CORS_ORIGINS))
        self.assertEqual(parse_cors_origins("   ,  "), list(DEFAULT_CORS_ORIGINS))

    def test_comma_separated_normalizes_whitespace_trailing_slash_and_dedupes(self) -> None:
        parsed = parse_cors_origins(
            " http://localhost:3000/ , https://app.reconcileiq.dev/ , http://localhost:3000 "
        )
        self.assertEqual(
            parsed,
            ["http://localhost:3000", "https://app.reconcileiq.dev"],
        )

    def test_json_array_format_is_supported(self) -> None:
        parsed = parse_cors_origins('["http://localhost:3000", "http://127.0.0.1:3000/"]')
        self.assertEqual(parsed, ["http://localhost:3000", "http://127.0.0.1:3000"])

    def test_rejects_wildcard_origin_when_credentials_enabled(self) -> None:
        with self.assertRaises(ValueError):
            parse_cors_origins("*")
        with self.assertRaises(ValueError):
            parse_cors_origins("http://localhost:3000,*")


if __name__ == "__main__":
    unittest.main()
