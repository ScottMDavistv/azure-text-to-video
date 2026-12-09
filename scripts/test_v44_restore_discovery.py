import unittest

from test_v44_hosted_restore import PREFIX, encoded, plan_dict
from v44_hosted_restore import RestoreHeld
from v44_restore_discovery import next_page, requests_for_plan


class RestoreDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.reads = requests_for_plan(*encoded())
        self.listing = next(read for read in self.reads if read.name == "list-executions")
        self.valid = self.listing.url + "&%24skiptoken=opaque%2Bvalue"

    def test_exact_approved_read_paths(self):
        self.assertEqual(len(self.reads), 16)
        self.assertTrue(all(read.path.startswith(PREFIX) for read in self.reads))
        self.assertEqual({read.name for read in self.reads}, {
            "list-apps", "list-jobs", "get-app", "list-revisions", "get-revision",
            "get-job", "list-executions",
        })
        self.assertTrue(all(read.url.endswith("?api-version=2025-07-01") for read in self.reads))
        with self.assertRaises(RestoreHeld):
            requests_for_plan(encoded()[0], "0" * 64)

    def test_additional_group_discovered_from_explicit_pin(self):
        plan = plan_dict()
        plan["worker_ids"][0] = plan["worker_ids"][0].replace("rg-test/", "rg-worker/")
        self.assertEqual(sum(read.name == "list-apps" for read in requests_for_plan(*encoded(plan))), 2)

    def test_only_exact_page_and_clean_end(self):
        self.assertEqual(next_page(self.listing, self.valid, set()), self.valid)
        self.assertIsNone(next_page(self.listing, None, {self.valid}))

    def test_continuation_drift_holds(self):
        for bad in (self.valid.replace("management.azure.com", "management.azure.com.evil.test"),
                    self.valid.replace("management.azure.com", "foo@management.azure.com"),
                    self.valid.replace("management.azure.com", "management.azure.com:443"),
                    self.valid.replace("https:", "http:"),
                    self.valid.replace("rg-test", "rg-prod"),
                    self.valid.replace("executions", "other"),
                    self.valid.replace("2025-07-01", "2025-01-01"),
                    self.valid.replace("opaque%2Bvalue", ""),
                    self.valid.replace("opaque%2Bvalue", "%00"),
                    self.valid + "&api-version=wrong", self.valid + "#", ""):
            with self.subTest(bad=bad), self.assertRaises(RestoreHeld):
                next_page(self.listing, bad, set())

    def test_repeated_overlong_and_nonlisting_pagination_holds(self):
        for seen in ({self.valid}, {str(index) for index in range(128)}):
            with self.assertRaises(RestoreHeld):
                next_page(self.listing, self.valid, seen)
        with self.assertRaises(RestoreHeld):
            next_page(next(read for read in self.reads if not read.paged), self.valid, set())
