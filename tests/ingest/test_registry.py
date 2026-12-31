"""Contract tests for the adapter registries."""

import unittest

from statement_ingester.discovery import Discoverer
from statement_ingester.providers import DOCUMENT_TYPES, PROVIDERS


class RegistryTests(unittest.TestCase):
    def test_every_provider_has_a_document_type(self):
        self.assertEqual(set(DOCUMENT_TYPES.values()), set(PROVIDERS.values()))

    def test_document_type_names_are_kebab_case_and_start_with_the_provider(self):
        for doc_type, cls in DOCUMENT_TYPES.items():
            self.assertRegex(doc_type, r"^[a-z0-9]+(-[a-z0-9]+)+$")
            self.assertTrue(doc_type.startswith(cls.name), f"{doc_type} vs {cls.name}")

    def test_every_discoverer_can_classify_and_sort(self):
        for cls in PROVIDERS.values():
            self.assertIsInstance(cls.discoverer, Discoverer, cls.name)


if __name__ == "__main__":
    unittest.main()
