"""Evaluate the Azure plan locally with Bicep snapshot; never use Azure APIs."""
from ipaddress import ip_network
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[2]/"infra/a18-outside-foundation.bicep"
SUB = "33333333-3333-4333-8333-333333333333"
RUN = "abcdef012345"
GROUP = "rg-textvideo-r43-outside-" + RUN
END = "2026-12-06T23:49:00Z"


class ScopeTests(unittest.TestCase):
    def evaluate(self, *, group=GROUP, sub=SUB, drop=(), **params):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copyfile(SOURCE, root/SOURCE.name)
            fixture = root/"fixture.bicepparam"
            all_params = dict(runId=RUN, windowEndUtc=END, exactSubscriptionId=SUB,
                              stageOutside=True)
            all_params.update(params)
            fixture.write_text(f"using '{SOURCE.name}'\n" + "\n".join(
                f"param {k} = {json.dumps(v).replace(chr(34), chr(39))}"
                for k,v in all_params.items() if k not in drop))
            result = subprocess.run(
                ["bicep","snapshot",str(fixture),"--mode","overwrite",
                 "--subscription-id",sub,"--resource-group",group,"--location","eastus"],
                capture_output=True,text=True,timeout=30,
            )
            self.assertEqual(result.returncode,0,result.stderr)
            return json.loads((root/"fixture.snapshot.json").read_text())["predictedResources"]

    def test_only_four_owned_resources_without_apps_jobs_or_credentials(self):
        expected = {"Microsoft.Network/publicIPAddresses", "Microsoft.Network/natGateways",
                    "Microsoft.Network/virtualNetworks","Microsoft.App/managedEnvironments"}
        resources=self.evaluate()
        self.assertEqual(len(resources),4)
        self.assertEqual({r["type"] for r in resources},expected)
        for r in resources:
            self.assertTrue(r["id"].startswith(f"/subscriptions/{SUB}/resourceGroups/{GROUP}/"))
            self.assertEqual(r["location"],"eastus")
            self.assertEqual(r["tags"]["a18Run"],RUN)
            self.assertEqual(r["tags"]["windowEndUtc"],END)
            self.assertNotIn("identity",r)

    def test_no_inside_links_or_ingress_and_explicit_only_outbound(self):
        r={item["type"]:item for item in self.evaluate()}
        net=r["Microsoft.Network/virtualNetworks"]
        outside=ip_network(net["properties"]["addressSpace"]["addressPrefixes"][0])
        self.assertFalse(outside.overlaps(ip_network("10.40.0.0/16")))
        self.assertFalse(net["properties"].get("virtualNetworkPeerings"))
        self.assertFalse(net["properties"].get("dhcpOptions"))
        [subnet]=net["properties"]["subnets"]
        props=subnet["properties"]
        self.assertEqual(ip_network(props["addressPrefix"]).prefixlen,27)
        self.assertIs(props["defaultOutboundAccess"],False)
        self.assertNotIn("routeTable",props)
        self.assertNotIn("serviceEndpoints",props)
        self.assertEqual(props["natGateway"]["id"],r["Microsoft.Network/natGateways"]["id"])
        nat=r["Microsoft.Network/natGateways"]
        self.assertEqual(nat["properties"]["publicIpAddresses"],[{"id":r["Microsoft.Network/publicIPAddresses"]["id"]}])
        e=r["Microsoft.App/managedEnvironments"]["properties"]
        self.assertEqual(e["vnetConfiguration"],{"infrastructureSubnetId":net["id"]+"/subnets/snet-cae","internal":True})
        self.assertEqual(e["infrastructureResourceGroup"],GROUP+"-infra")
        self.assertEqual(e["workloadProfiles"],[{"name":"Consumption","workloadProfileType":"Consumption"}])
        self.assertNotIn("ingress",e)

    def test_default_off_creates_nothing(self):
        self.assertEqual(self.evaluate(drop=("stageOutside",)),[])

    def test_dev_inside_platform_and_lookalike_groups_create_nothing(self):
        for group in ("rg-textvideo-dev","rg-textvideo-r4-window",GROUP+"-infra",GROUP+"-typo"):
            with self.subTest(group=group):
                self.assertEqual(self.evaluate(group=group),[])

    def test_different_or_unpinned_subscription_creates_nothing(self):
        self.assertEqual(self.evaluate(sub="44444444-4444-4444-8444-444444444444"),[])
        self.assertEqual(self.evaluate(drop=("exactSubscriptionId",)),[])

    def test_malformed_or_uppercase_run_id_creates_nothing(self):
        for run in ("ABCDEF012345","abcdef01234g"):
            with self.subTest(run=run):
                self.assertEqual(self.evaluate(group="rg-textvideo-r43-outside-"+run,runId=run),[])


if __name__ == "__main__":
    unittest.main()
