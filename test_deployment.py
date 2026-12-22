"""Check the fresh VM configuration without connecting to Azure."""
import unittest

from deploy.build import template


class Deployment(unittest.TestCase):
    def test_fresh_monitor_does_not_schedule_daily_shutdown(self):
        resources = template()["resources"]
        self.assertTrue(any(r["type"] == "Microsoft.Compute/virtualMachines" for r in resources))
        for resource in resources:
            props = resource["properties"]
            if props.get("taskType") == "ComputeVmShutdownTask":
                self.assertEqual(props["status"], "Disabled")
