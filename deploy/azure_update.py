"""Use Azure's VM agent for the existing deployment without changing its network."""
import argparse
import base64
import gzip
import json
import logging
import re
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
BASES = ("86c7b42", "5485e14", "eaa6c4e", "d72e343", "d9ffda9", "b967c90")
sys.path.insert(0, str(ROOT))
from deploy.update_service import MODULES, fingerprint


def encode(data):
    return base64.b64encode(data).decode("ascii")


def build():
    manifest = {}
    # Source-only public checkouts may not contain earlier private commits.
    bases = [ref for ref in (*BASES, "v1.3.0") if subprocess.run(
        ["git", "rev-parse", "--quiet", "--verify", ref + "^{commit}"], cwd=ROOT,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0]
    for name in MODULES:
        previous = []
        for base in bases:
            if name == "invites.py" and base in BASES[:2]:
                previous.append(None)
            else:
                previous.append(fingerprint(subprocess.check_output(["git", "show", f"{base}:{name}"], cwd=ROOT)))
        data = (ROOT / name).read_bytes()
        compile(data, name, "exec")
        manifest[name] = {"content": encode(data), "previous": previous}
    return manifest


def script(manifest):
    payload = encode(gzip.compress(json.dumps(manifest).encode()))
    helper = (ROOT / "deploy/update_service.py").read_text("utf-8")
    return ["set -eu", f"python3 - '{payload}' <<'PY'", *helper.splitlines(), "PY"]


def response_lines(vm, group, name, lines):
    from azure.mgmt.compute.models import RunCommandInput
    request = RunCommandInput(command_id="RunShellScript", script=lines)
    response = vm.begin_run_command(group, name, request).result(timeout=300)
    output = []
    for status in response.value or []:
        if "stdout" in (status.code or "").lower() or "[stdout]" in (status.message or ""):
            output.extend((status.message or "").splitlines())
    return output


def execute(vm, group, name, lines, expected):
    output = response_lines(vm, group, name, lines)
    for line in output:
        if re.fullmatch(r"WATCH-ERROR [A-Za-z]+ [0-9]+", line):
            print(line, flush=True)
    for marker in expected:
        if marker in output:
            return marker
    raise RuntimeError("No verified acknowledgement")


def diagnose(vm, group, name):
    manifest = build()
    checks = {key: [*v["previous"], fingerprint(base64.b64decode(v["content"]))] for key, v in manifest.items()}
    probe = r"""
import hashlib,json,sys,ssl,socket
from pathlib import Path
print('WATCH-PYTHON', sys.version_info.major, sys.version_info.minor)
for key, values in checks.items():
    p = Path(key)
    digest = hashlib.sha256(p.read_bytes().replace(b'\r\n', b'\n')).hexdigest() if p.is_file() else None
    print('WATCH-MODULE', key, values.index(digest) if digest in values else 'different', p.stat().st_uid if p.is_file() else 0)
try:
    with socket.create_connection(('smtp.gmail.com',465),timeout=10) as sock:
        with ssl.create_default_context().wrap_socket(sock,server_hostname='smtp.gmail.com') as tls:
            print('WATCH-SMTP', 'ready' if tls.recv(250).startswith(b'220') else 'unknown')
except OSError:
    print('WATCH-SMTP unavailable')
"""
    lines = ["set -eu", "cd /opt/mercari-watch", "python3 - <<'PY'", f"checks = {checks!r}",
             *probe.splitlines(), "PY", "systemctl is-enabled --quiet mercari-watch.service",
             "systemctl is-active --quiet mercari-watch.service caddy", "echo WATCH-READY"]
    output = response_lines(vm, group, name, lines)
    for line in output:
        if re.fullmatch(r"WATCH-(MODULE (server|store|monitor|invites)\.py (different|\d) \d+|PYTHON \d \d+|SMTP (ready|unavailable|unknown)|READY)", line):
            print(line, flush=True)
    if "WATCH-READY" not in output:
        raise RuntimeError("Diagnostics incomplete")


def schedule(credential, ctx, disable=False):
    from azure.core.pipeline.policies import BearerTokenCredentialPolicy
    from azure.core import PipelineClient
    from azure.core.rest import HttpRequest
    resource = ctx["scheduleResourceId"]
    expected = ctx["vmResourceId"].split("/providers/")[0] + "/providers/Microsoft.DevTestLab/schedules/shutdown-computevm-" + ctx["name"]
    if resource.lower() != expected.lower():
        raise ValueError("Schedule identifier mismatch")
    url = "https://management.azure.com" + resource + "?api-version=2018-09-15"
    with PipelineClient("https://management.azure.com", policies=[
        BearerTokenCredentialPolicy(credential, "https://management.azure.com/.default")]) as arm:
        def read():
            response = arm.send_request(HttpRequest("GET", url))
            response.raise_for_status()
            data = response.json()
            p = data["properties"]
            if (p["targetResourceId"].lower() != ctx["vmResourceId"].lower()
                    or p["taskType"] != "ComputeVmShutdownTask"):
                raise ValueError("Wrong schedule target")
            print("Verified shutdown schedule", p["status"] if p["status"] in ("Enabled", "Disabled") else "other",
                  "UTC" if p.get("timeZoneId") == "UTC" else "other zone",
                  int(p["dailyRecurrence"]["time"]), flush=True)
            return data
        data = read()
        if disable and data["properties"]["status"] == "Enabled":
            p = data["properties"]
            if p.get("timeZoneId") != "UTC" or p["dailyRecurrence"]["time"] != "1153":
                raise ValueError("Schedule changed")
            body = {k: data[k] for k in ("location", "tags") if k in data}
            body["properties"] = {k: p[k] for k in ("targetResourceId", "taskType", "dailyRecurrence",
                                                    "notificationSettings", "timeZoneId")}
            body["properties"]["status"] = "Disabled"
            arm.send_request(HttpRequest("PUT", url, json=body)).raise_for_status()
            if read()["properties"]["status"] != "Disabled":
                raise RuntimeError("Schedule not verified")


def login(ctx):
    from azure.identity import AuthenticationRecord, InteractiveBrowserCredential, TokenCachePersistenceOptions
    profile = ROOT.parent / "PRIVATE" / "azure-login.json"
    record = AuthenticationRecord.deserialize(profile.read_text("utf-8")) if profile.exists() else None
    credential = InteractiveBrowserCredential(tenant_id=ctx["tenantId"], timeout=900,
        cache_persistence_options=TokenCachePersistenceOptions(name="MercariWatchOps"),
        authentication_record=record, disable_automatic_authentication=True)
    if not record:
        print("Waiting for Microsoft sign-in", flush=True)
        record = credential.authenticate(scopes=["https://management.azure.com/.default"])
        profile.write_text(record.serialize(), encoding="utf-8")
    return credential


def manage(args):
    from azure.mgmt.compute import ComputeManagementClient
    import invites

    ctx = json.loads((ROOT.parent / "PRIVATE/azure.json").read_text("utf-8-sig"))
    group, name, subscription = ctx["resourceGroupName"], ctx["name"], ctx["subscriptionId"]
    resource = f"/subscriptions/{subscription}/resourceGroups/{group}/providers/Microsoft.Compute/virtualMachines/{name}"
    if ctx["vmResourceId"].lower() != resource.lower():
        raise ValueError("Check maintenance profile")
    if args.action == "update":
        lines = script(build())
    with login(ctx) as credential:
        with ComputeManagementClient(credential, subscription) as client:
            vm = client.virtual_machines
            status = vm.instance_view(group, name)
            if not any(s.code == "PowerState/running" for s in status.statuses or []):
                raise RuntimeError("VM is not running")
            print("Azure VM is running", flush=True)
            if args.action == "diagnose":
                try:
                    schedule(credential, ctx)
                except Exception as exc:
                    print("Schedule check failed", type(exc).__name__, getattr(exc, "status_code", ""), flush=True)
                return diagnose(vm, group, name)
            if args.action == "disable-shutdown":
                return schedule(credential, ctx, disable=True)
            if args.action == "check":
                return
            if args.action == "update":
                preflight = ["set -eu", "systemctl is-active --quiet mercari-watch.service caddy",
                             "cd /opt/mercari-watch", "test -s /var/lib/mercari-watch/watch.db",
                             ".venv/bin/python -c 'import aiohttp, mercapi, tomllib'", "echo WATCH-READY"]
                print(execute(vm, group, name, preflight, ["WATCH-READY"]), flush=True)
                print(execute(vm, group, name, lines, ["WATCH-UPDATE-installed", "WATCH-UPDATE-already-current"]))
                return

            def register(request):
                data = json.dumps(request)
                commands = ["set -eu", "cd /opt/mercari-watch",
                            "runuser -u mercari-watch -- .venv/bin/python invites.py administer <<'JSON'",
                            data, "JSON", "echo WATCH-REGISTERED"]
                execute(vm, group, name, commands, ["WATCH-REGISTERED"])

            if not invites.NAME.fullmatch(args.alias):
                raise ValueError("Invalid alias")
            if args.action == "issue":
                origin = (ROOT.parent / "PRIVATE/connection.txt").read_text("utf-8-sig").splitlines()[1].strip()
                path = invites.package(ROOT/"dist/v1.2.1/MercariWatch.exe", ROOT/"dist/friends", origin,
                                       args.alias, None, None, register=register)
                print("Private archive ready:", path.name)
            else:
                register({"name": args.alias, "action": "revoke"})
                print("Subscription revoked")


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ["issue", "revoke"]:
        commands.add_parser(action).add_argument("alias")
    for action in ["check", "update", "validate", "diagnose", "disable-shutdown"]:
        commands.add_parser(action)
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)
    try:
        if args.action == "validate":
            print("Local package only, size in bytes:", len("\n".join(script(build())).encode()))
        else:
            manage(args)
    except Exception as exc:
        print("Operation not confirmed:", type(exc).__name__, getattr(exc, "status_code", ""))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
