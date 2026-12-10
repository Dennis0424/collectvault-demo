"""Run a disposable, loopback-only CollectVault test stack from locally present Docker images.

The stack is independent of the project's Supabase CLI stack: it uses its own container names, network,
ports, generated keys and database. It never reads or writes `supabase/signing_keys.json`, never pulls
images and never contacts a hosted service. Secrets stay in a private state directory outside the project.

    python -m scripts.disposable_stack up            # prints the state directory
    python -m scripts.disposable_stack api-start --state-dir DIR
    set -a; . DIR/stack.env; set +a                  # test environment, no output
    python -m scripts.disposable_stack down --state-dir DIR
"""

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from secrets import token_urlsafe
from uuid import uuid4

import httpx
import jwt
import psycopg
from cryptography.hazmat.primitives.asymmetric import ec
from psycopg import sql

from scripts.bootstrap_local_db import MIGRATOR, RUNTIME, provision_role

BACKEND = Path(__file__).resolve().parents[1]
IMAGES = {
    "db": "public.ecr.aws/supabase/postgres:17.12.0.006",
    "auth": "public.ecr.aws/supabase/gotrue:v2.199.0",
    "rest": "public.ecr.aws/supabase/postgrest:v16.6",
    "storage": "public.ecr.aws/supabase/storage-api:v1.103.0",
    "mail": "public.ecr.aws/supabase/mailpit:v1.31.3",
    "kong": "public.ecr.aws/supabase/kong:2.8.1",
}
BUCKET = "collectvault-listing-photos"
WEB_ORIGIN = "http://127.0.0.1:3000"


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def docker(*args: str, check: bool = True, capture: bool = True) -> str:
    result = subprocess.run(["docker", *args], check=False, capture_output=capture, text=True)
    if check and result.returncode:
        # Docker errors can echo environment values. Report only the failing subcommand.
        raise SystemExit(f"docker {args[0]} failed with exit code {result.returncode}.")
    return result.stdout if capture else ""


def private_file(path: Path, content: str):
    with open(os.open(path, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600), "w") as handle:
        handle.write(content)


def signing_material():
    private_key = ec.generate_private_key(ec.SECP256R1())
    kid = str(uuid4())
    private_jwk = jwt.algorithms.ECAlgorithm.to_jwk(private_key, as_dict=True)
    private_jwk.update(kid=kid, use="sig", alg="ES256", key_ops=["sign", "verify"], ext=True)
    public_jwk = {key: value for key, value in private_jwk.items() if key != "d"} | {"key_ops": ["verify"]}

    def api_key(role: str) -> str:
        claims = {"iss": "collectvault-disposable", "role": role, "iat": int(time.time()), "exp": int(time.time()) + 86400 * 30}
        return jwt.encode(claims, private_key, algorithm="ES256", headers={"kid": kid})

    return private_jwk, {"keys": [public_jwk]}, api_key("anon"), api_key("service_role")


def wait_for(description: str, probe, timeout: float = 120):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if probe():
                return
        except (OSError, psycopg.Error, httpx.HTTPError):
            pass
        time.sleep(1)
    raise SystemExit(f"Timed out waiting for {description}.")


def kong_config(prefix: str) -> str:
    services = (("auth", 9999, "/auth/v1/"), ("rest", 3000, "/rest/v1/"), ("storage", 5000, "/storage/v1/"))
    lines = ['_format_version: "2.1"', "services:"]
    for name, port, path in services:
        lines += [
            f"  - name: {name}",
            f"    url: http://{prefix}-{name}:{port}/",
            "    routes:",
            f"      - name: {name}",
            "        strip_path: true",
            f"        paths: [{path}]",
        ]
    return "\n".join(lines) + "\n"


def up(args) -> None:
    for image in IMAGES.values():
        if not docker("images", "-q", image).strip():
            raise SystemExit(f"Image {image} is not present locally. This harness never pulls images.")
    prefix = args.prefix or f"cvstack-{uuid4().hex[:8]}"
    state = Path(args.state_dir or tempfile.mkdtemp(prefix=f"{prefix}-"))
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(state, 0o700)
    ports = {name: free_port() for name in ("db", "kong", "mail", "api")}
    secrets = {
        "postgres": token_urlsafe(24), "services": token_urlsafe(24),
        "migrator": token_urlsafe(24), "runtime": token_urlsafe(24), "jwt": token_urlsafe(48),
    }
    private_jwk, jwks, anon_key, service_key = signing_material()
    gateway = f"http://127.0.0.1:{ports['kong']}"
    network = f"{prefix}-net"
    names = {name: f"{prefix}-{name}" for name in IMAGES}
    record = {"prefix": prefix, "network": network, "containers": list(names.values()), "ports": ports}
    private_file(state / "state.json", json.dumps(record, indent=2))
    private_file(state / "kong.yml", kong_config(prefix))
    os.chmod(state / "kong.yml", 0o644)

    docker("network", "create", "--opt", "com.docker.network.bridge.host_binding_ipv4=127.0.0.1", network)
    common = ["run", "-d", "--rm", "--pull", "never", "--network", network]

    def run(name: str, env: dict[str, str], *extra: str, command: tuple[str, ...] = ()):
        env_file = state / f"{name}.env"
        private_file(env_file, "".join(f"{key}={value}\n" for key, value in env.items()))
        docker(*common, "--name", names[name], "--env-file", str(env_file), *extra, IMAGES[name], *command)

    run("db", {"POSTGRES_PASSWORD": secrets["postgres"], "JWT_SECRET": secrets["jwt"], "JWT_EXP": "3600"},
        "-p", f"127.0.0.1:{ports['db']}:5432", command=("postgres", "-D", "/etc/postgresql"))
    admin = f"postgresql://supabase_admin:{secrets['postgres']}@127.0.0.1:{ports['db']}/postgres"

    def database_ready():
        with psycopg.connect(admin, connect_timeout=3) as connection:
            return connection.execute("SELECT count(*) FROM pg_roles WHERE rolname='supabase_storage_admin'").fetchone()[0] == 1

    wait_for("PostgreSQL initialisation", database_ready, 180)
    time.sleep(3)  # The image restarts PostgreSQL after its init scripts.
    wait_for("PostgreSQL restart", database_ready, 60)
    with psycopg.connect(admin, autocommit=True, connect_timeout=3) as connection:
        for role in ("authenticator", "supabase_auth_admin", "supabase_storage_admin"):
            verifier = connection.pgconn.encrypt_password(secrets["services"].encode(), role.encode(), b"scram-sha-256")
            connection.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(role), sql.Literal(verifier.decode())))
        for role, password in ((MIGRATOR, secrets["migrator"]), (RUNTIME, secrets["runtime"])):
            provision_role(connection, role, password)
        connection.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS collectvault AUTHORIZATION {}").format(sql.Identifier(MIGRATOR)))
        connection.execute(sql.SQL("GRANT CONNECT ON DATABASE postgres TO {}, {}").format(
            sql.Identifier(MIGRATOR), sql.Identifier(RUNTIME)))

    internal_db = f"{names['db']}:5432/postgres"
    run("mail", {"MP_SMTP_DISABLE_RDNS": "true"}, "-p", f"127.0.0.1:{ports['mail']}:8025")
    run("auth", {
        "API_EXTERNAL_URL": f"{gateway}/auth/v1",
        "GOTRUE_API_HOST": "0.0.0.0", "GOTRUE_API_PORT": "9999",
        "GOTRUE_DB_DRIVER": "postgres",
        "GOTRUE_DB_DATABASE_URL": f"postgresql://supabase_auth_admin:{secrets['services']}@{internal_db}",
        "GOTRUE_SITE_URL": WEB_ORIGIN, "GOTRUE_URI_ALLOW_LIST": f"{WEB_ORIGIN}/auth/callback",
        "GOTRUE_DISABLE_SIGNUP": str(args.signup_disabled).lower(), "GOTRUE_JWT_ADMIN_ROLES": "service_role",
        "GOTRUE_JWT_AUD": "authenticated", "GOTRUE_JWT_DEFAULT_GROUP_NAME": "authenticated",
        "GOTRUE_JWT_EXP": "3600", "GOTRUE_JWT_SECRET": secrets["jwt"],
        "GOTRUE_JWT_KEYS": json.dumps([private_jwk]), "GOTRUE_JWT_VALID_METHODS": "HS256,RS256,ES256",
        "GOTRUE_JWT_ISSUER": f"{gateway}/auth/v1",
        "GOTRUE_EXTERNAL_EMAIL_ENABLED": "true", "GOTRUE_MAILER_AUTOCONFIRM": "false",
        "GOTRUE_MAILER_URLPATHS_CONFIRMATION": f"{gateway}/auth/v1/verify",
        "GOTRUE_SMTP_HOST": names["mail"], "GOTRUE_SMTP_PORT": "1025",
        "GOTRUE_SMTP_ADMIN_EMAIL": "admin@example.com", "GOTRUE_SMTP_SENDER_NAME": "Admin",
        "GOTRUE_SMTP_MAX_FREQUENCY": "1s", "GOTRUE_RATE_LIMIT_EMAIL_SENT": "360000",
        "GOTRUE_RATE_LIMIT_VERIFY": "3600", "GOTRUE_RATE_LIMIT_TOKEN_REFRESH": "3600",
        "GOTRUE_PASSWORD_MIN_LENGTH": "8", "GOTRUE_EXTERNAL_PHONE_ENABLED": "false",
    }, command=("auth",))
    run("rest", {
        "PGRST_DB_URI": f"postgresql://authenticator:{secrets['services']}@{internal_db}",
        "PGRST_DB_SCHEMAS": "public", "PGRST_DB_EXTRA_SEARCH_PATH": "public,extensions",
        "PGRST_DB_ANON_ROLE": "anon", "PGRST_JWT_SECRET": json.dumps(jwks), "PGRST_DB_MAX_ROWS": "1000",
    })
    run("storage", {
        "ANON_KEY": anon_key, "SERVICE_KEY": service_key, "AUTH_JWT_SECRET": secrets["jwt"],
        "JWT_JWKS": json.dumps(jwks),
        "DATABASE_URL": f"postgresql://supabase_storage_admin:{secrets['services']}@{internal_db}",
        "FILE_SIZE_LIMIT": "52428800", "STORAGE_BACKEND": "file", "STORAGE_FILE_BACKEND_PATH": "/mnt",
        "TENANT_ID": "stub", "STORAGE_S3_REGION": "local", "STORAGE_S3_BUCKET": "stub",
        "IMAGE_TRANSFORMATION_ENABLED": "false", "S3_PROTOCOL_ENABLED": "false", "VECTOR_ENABLED": "false",
        "UPLOAD_SIGNED_URL_EXPIRATION_TIME": "7200",
    })
    run("kong", {
        "KONG_DATABASE": "off", "KONG_DECLARATIVE_CONFIG": "/home/kong/kong.yml",
        "KONG_DNS_ORDER": "LAST,A,CNAME", "KONG_PLUGINS": "request-transformer,cors",
        "KONG_NGINX_PROXY_PROXY_BUFFER_SIZE": "160k", "KONG_NGINX_PROXY_PROXY_BUFFERS": "64 160k",
    }, "-v", f"{state / 'kong.yml'}:/home/kong/kong.yml:ro", "-p", f"127.0.0.1:{ports['kong']}:8000")

    with httpx.Client(timeout=5, trust_env=False) as http:
        wait_for("Auth", lambda: http.get(f"{gateway}/auth/v1/health").status_code == 200)
        wait_for("signing keys", lambda: http.get(f"{gateway}/auth/v1/.well-known/jwks.json").json()["keys"])
        wait_for("Data API", lambda: http.get(f"{gateway}/rest/v1/").status_code in (200, 401, 404))
        storage_headers = {"apikey": service_key, "Authorization": f"Bearer {service_key}"}
        wait_for("Storage", lambda: http.get(f"{gateway}/storage/v1/bucket", headers=storage_headers).status_code == 200)
        created = http.post(f"{gateway}/storage/v1/bucket", headers=storage_headers, json={
            "id": BUCKET, "name": BUCKET, "public": False, "allowed_mime_types": ["image/jpeg"],
        })
        if created.status_code not in (200, 201):
            raise SystemExit(f"Bucket creation returned HTTP {created.status_code}.")

    database = f"127.0.0.1:{ports['db']}/postgres"
    environment = {
        "COLLECTVAULT_DATABASE_URL": f"postgresql://{RUNTIME}:{secrets['runtime']}@{database}",
        "COLLECTVAULT_MIGRATION_DATABASE_URL": f"postgresql://{MIGRATOR}:{secrets['migrator']}@{database}",
        "COLLECTVAULT_LOCAL_DB_PORT": str(ports["db"]),
        "COLLECTVAULT_SUPABASE_URL": gateway,
        "COLLECTVAULT_SUPABASE_PUBLIC_KEY": anon_key,
        "COLLECTVAULT_SUPABASE_SERVICE_ROLE_KEY": service_key,
        "COLLECTVAULT_WEB_ORIGIN": WEB_ORIGIN,
        "COLLECTVAULT_CURSOR_SECRET": token_urlsafe(32),
        "COLLECTVAULT_TEST_API_URL": f"http://127.0.0.1:{ports['api']}",
        "COLLECTVAULT_TEST_AUTH_URL": gateway,
        "COLLECTVAULT_TEST_MAIL_URL": f"http://127.0.0.1:{ports['mail']}",
        "COLLECTVAULT_TEST_DB_ADMIN_URL": admin,
    }
    private_file(state / "stack.env", "".join(f"{key}='{value}'\n" for key, value in environment.items()))
    print(json.dumps({"state_dir": str(state), "prefix": prefix, "ports": ports}))


def load_state(directory: str) -> tuple[Path, dict, dict[str, str]]:
    state = Path(directory)
    record = json.loads((state / "state.json").read_text())
    environment = {}
    for line in (state / "stack.env").read_text().splitlines():
        key, _, value = line.partition("=")
        environment[key] = value.strip("'")
    return state, record, environment


def api_start(args) -> None:
    state, record, environment = load_state(args.state_dir)
    log = open(os.open(state / "api.log", os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600), "a")
    env = {key: value for key, value in os.environ.items() if not key.startswith("COLLECTVAULT_")}
    env |= {key: value for key, value in environment.items() if key != "COLLECTVAULT_MIGRATION_DATABASE_URL"}
    process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(record["ports"]["api"]), "--no-access-log"],
        cwd=BACKEND, env=env, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True,
    )
    (state / "api.pid").write_text(str(process.pid))
    with httpx.Client(timeout=2, trust_env=False) as http:
        wait_for("the disposable API", lambda: http.get(
            f"http://127.0.0.1:{record['ports']['api']}/health/ready").status_code == 200, 60)
    print(json.dumps({"api": f"http://127.0.0.1:{record['ports']['api']}", "pid": process.pid}))


def api_stop(args) -> None:
    state = Path(args.state_dir)
    pid_file = state / "api.pid"
    if pid_file.exists():
        try:
            os.killpg(int(pid_file.read_text()), signal.SIGTERM)
        except ProcessLookupError:
            pass
        pid_file.unlink()


def down(args) -> None:
    api_stop(args)
    _, record, _ = load_state(args.state_dir)
    for container in record["containers"]:
        docker("rm", "-f", "-v", container, check=False)
    docker("network", "rm", record["network"], check=False)
    print(json.dumps({"removed": record["containers"], "network": record["network"]}))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    start = commands.add_parser("up")
    start.add_argument("--state-dir")
    start.add_argument("--prefix")
    start.add_argument("--signup-disabled", action="store_true", help="Close public Auth sign-up for hosted setup tests.")
    for name in ("api-start", "api-stop", "down"):
        commands.add_parser(name).add_argument("--state-dir", required=True)
    args = parser.parse_args()
    {"up": up, "api-start": api_start, "api-stop": api_stop, "down": down}[args.command](args)


if __name__ == "__main__":
    main()
