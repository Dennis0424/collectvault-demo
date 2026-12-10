"""Verify the local database, gateway, inbox and private Storage bindings."""
import json
import subprocess

for name, target, port in (("db", "5432", "54322"), ("kong", "8000", "54321"), ("inbucket", "8025", "54324")):
    container = f"supabase_{name}_collectvault-phase1"
    output = subprocess.check_output(["docker", "inspect", "-f", "{{json .NetworkSettings.Ports}}", container])
    ports = json.loads(output)
    expected = [{"HostIp": "127.0.0.1", "HostPort": port}]
    published = {target: binds for target, binds in ports.items() if binds}
    if published != {f"{target}/tcp": expected}:
        raise SystemExit(f"{name} has unexpected bindings. Run make services-stop, then make services.")
storage_ports = subprocess.check_output([
    "docker", "inspect", "-f", "{{json .NetworkSettings.Ports}}",
    "supabase_storage_collectvault-phase1",
])
if any(json.loads(storage_ports).values()):
    raise SystemExit("Local Storage must be reachable only through the loopback gateway.")
print("Database, gateway and inbox are bound to loopback. Storage has no published port.")
