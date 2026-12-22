"""Build an Azure custom deployment template without secrets or local data."""
import base64
import gzip
import io
import json
from pathlib import Path
import tarfile

ROOT = Path(__file__).resolve().parents[1]
FILES = ["invites.py", "monitor.py", "rules.py", "server.py", "source.py", "store.py", "watch.toml", "requirements.txt"]
NAME = "mercari-watch"


def payload():
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w") as tar:
        for path in FILES:
            tar.add(ROOT / path, arcname=path)
    encoded = base64.b64encode(gzip.compress(packed.getvalue())).decode()
    script = (ROOT / "deploy" / "bootstrap.sh").read_text(encoding="utf-8").replace("__FILES__", encoded)
    assert len(script.encode()) < 64000
    return script


def ref(kind, name=NAME):
    return f"resourceId('Microsoft.Network/{kind}', '{name}')"


def resource(kind, properties, depends=()):
    return {"type": "Microsoft.Network/" + kind, "apiVersion": "2024-05-01",
            "name": NAME, "location": "japaneast", "properties": properties,
            "dependsOn": [f"[{ref(parent)}]" for parent in depends]}


def template():
    domain = "[concat('mw-', uniqueString(resourceGroup().id))]"
    fqdn = "[concat(variables('label'), '.japaneast.cloudapp.azure.com')]"
    ip = resource("publicIPAddresses", {"publicIPAllocationMethod": "Static",
        "publicIPAddressVersion": "IPv4", "dnsSettings": {"domainNameLabel": "[variables('label')]"}})
    ip["sku"] = {"name": "Standard"}
    network = resource("virtualNetworks", {"addressSpace": {"addressPrefixes": ["10.29.0.0/16"]},
        "subnets": [{"name":"default","properties":{"addressPrefix":"10.29.0.0/24"}}]})
    rules = []
    for port, source in [("443","Internet"), ("80","Internet"), ("22","[parameters('adminCidr')]")]:
        rules.append({"name": "allow-" + port, "properties": {"access": "Allow",
                      "protocol": "Tcp", "direction": "Inbound", "priority": 100+len(rules),
                      "sourcePortRange": "*", "sourceAddressPrefix": source,
                      "destinationAddressPrefix": "*", "destinationPortRange": port}})
    firewall = resource("networkSecurityGroups", {"securityRules": rules})
    nic = resource("networkInterfaces", {
        "networkSecurityGroup": {"id": "[" + ref("networkSecurityGroups") + "]"},
        "ipConfigurations": [{"name":"primary","properties":{
            "privateIPAllocationMethod":"Dynamic","publicIPAddress":{"id":"["+ref("publicIPAddresses")+"]"},
            "subnet":{"id":"[concat("+ref("virtualNetworks")+", '/subnets/default')]"}}}]},
        ("publicIPAddresses","networkSecurityGroups","virtualNetworks"))
    vm = {"type":"Microsoft.Compute/virtualMachines", "apiVersion":"2024-07-01",
        "name":NAME,"location":"japaneast","dependsOn":["["+ref("networkInterfaces")+"]"],
        "properties":{"hardwareProfile":{"vmSize":"Standard_B2ts_v2"},
            "storageProfile":{"imageReference":{"publisher":"Canonical","offer":"ubuntu-24_04-lts",
                "sku":"server","version":"latest"},
                "osDisk":{"createOption":"FromImage","diskSizeGB":32,"deleteOption":"Delete",
                          "managedDisk":{"storageAccountType":"StandardSSD_LRS"}}},
            "osProfile":{"computerName":NAME,"adminUsername":"watchadmin",
                "linuxConfiguration":{"disablePasswordAuthentication":True,"ssh":{"publicKeys":[{
                   "path":"/home/watchadmin/.ssh/authorized_keys","keyData":"[parameters('sshPublicKey')]" }]}},
                "customData":"[base64(replace(variables('setup'), '__FQDN__', variables('fqdn')))]"},
            "networkProfile":{"networkInterfaces":[{"id":"["+ref("networkInterfaces")+"]",
                                                   "properties":{"deleteOption":"Delete"}}]}}}
    vm_id = f"[resourceId('Microsoft.Compute/virtualMachines', '{NAME}')]"
    shutdown = {
        "type": "Microsoft.DevTestLab/schedules",
        "apiVersion": "2018-09-15",
        "name": "shutdown-computevm-" + NAME,
        "location": vm["location"],
        "dependsOn": [vm_id],
        "properties": {
            "targetResourceId": vm_id,
            "taskType": "ComputeVmShutdownTask",
            "status": "Enabled",
            "timeZoneId": "UTC",
            "dailyRecurrence": {"time": "[parameters('shutdownUtc')]"},
            "notificationSettings": {"status": "Disabled", "timeInMinutes": 30},
        },
    }
    return {"$schema":"https://schema.management.azure.com/schemas/2019-04-01/deploymentTemplate.json#",
            "contentVersion":"1.0.0.0","parameters":{
                "shutdownUtc": {"type": "string", "defaultValue": "[utcNow('HHmm')]",
                                "metadata": {"description": "每日自动关机时间（UTC，HHmm），默认在部署后约 24 小时首次执行"}},
                "sshPublicKey":{"type":"string","minLength":50,"metadata":{"description":"SSH 公钥"}},
                "adminCidr":{"type":"string","metadata":{"description":"仅允许管理员公网 IPv4/32 访问 SSH"}}},
            "variables":{"label":domain,"fqdn":fqdn,"setup":payload()},
            "resources":[ip,network,firewall,nic,vm,shutdown],
            "outputs":{"server":{"type":"string","value":"[concat('https://', variables('fqdn'))]"}}}


if __name__ == "__main__":
    output = ROOT / "dist" / "azure.json"
    output.parent.mkdir(exist_ok=True)
    output.write_text(json.dumps(template(), ensure_ascii=False, indent=2), encoding="utf-8")
    print(output, output.stat().st_size)
