"""Offline source contract; does not compile/evaluate ARM."""
import re
import unittest
from pathlib import Path

from v43_publisher_access import _condition

INFRA = Path(__file__).resolve().parents[1] / "infra"
RUN = "0123456789ab"


def current(name):
    return (INFRA / name).read_text()


class TestPublisherIaCStatic(unittest.TestCase):
    def test_template_and_planner_conditions_match_exactly(self):
        reader = current("roles-private.bicep")
        publisher = current("a18-publisher-access.bicep")
        for who in ("api", "worker"):
            expected = _condition([f"v43/{RUN}/{who}"], writer=False)
            draft = next(s for s in reader.splitlines() if s.startswith("func readCondition"))
            actual = draft.split("=> '", 1)[1][:-1].replace("\\'", "'").replace("${repo}", f"v43/{RUN}/{who}")
            self.assertEqual(actual, expected)
            self.assertIn("condition: readCondition('v43/${runId}/" + who + "')", reader)
        draft = next(s for s in publisher.splitlines() if s.startswith("var condition"))
        actual = draft.split("= '", 1)[1][:-1].replace("\\'", "'")
        actual = actual.replace("${apiRepo}", f"v43/{RUN}/api").replace("${workerRepo}", f"v43/{RUN}/worker")
        self.assertEqual(actual, _condition([f"v43/{RUN}/api", f"v43/{RUN}/worker"], writer=True))
        self.assertNotIn("7f951dda-4ed3-4680-a7ca-43fe172d538d", reader + publisher)

    def test_foundation_workloads_and_roles_have_same_scope(self):
        registry = current("a18-window-data.bicep").split("resource registry ", 1)[1]
        for value in ("'AbacRepositoryPermissions'", "anonymousPullEnabled: false", "adminUserEnabled: false",
                      "networkRuleBypassOptions: 'None'", "publicNetworkAccess: 'Disabled'",
                      "azureADAuthenticationAsArmPolicy: { status: 'enabled' }"):
            self.assertIn(value, registry)
        self.assertIn("/v43/${runId}/api", current("a18-api.bicep"))
        self.assertIn("/v43/${a18RunId}/worker@sha256:", current("synthetic-worker-job.bicep"))
        publisher = current("a18-publisher-access.bicep")
        self.assertIn("resourceGroup().name == 'rg-textvideo-r4-window'", publisher)
        self.assertEqual(re.findall(r"^resource \S+ '[^']+' = if \(([^)]+)\)", publisher, re.M), ["isWindow", "isWindow"])
        self.assertNotIn("rg-textvideo-dev", publisher)
        self.assertNotIn("Microsoft.App/jobs", publisher)
