"""Packaging checks: Dockerfile/compose/TrueNAS YAML shape + entrypoint behaviour."""
import os
import re
import subprocess
import tomllib
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
ENTRY = ROOT / "docker" / "entrypoint.sh"


# ------------------------------------------------------------------ entrypoint

def _run_entry(args, env_extra, path_prefix=None):
    env = os.environ.copy()
    env.update(env_extra)
    if path_prefix:
        env["PATH"] = f"{path_prefix}:{env['PATH']}"
    return subprocess.run(["sh", str(ENTRY), *args], env=env, capture_output=True, text=True, timeout=30)


def test_entrypoint_non_root_runs_command_directly(tmp_path):
    if os.geteuid() == 0:
        pytest.skip("running as root: the entrypoint would drop privileges instead")
    res = _run_entry(
        ["python3", "-c", "import os,sys; print('arg=' + sys.argv[1]); print('uid=' + str(os.getuid()))", "hello"],
        {"UNLIST_DATA_DIR": str(tmp_path / "data"), "PUID": "1234", "PGID": "1234"},
    )
    assert res.returncode == 0, res.stderr
    assert "arg=hello" in res.stdout
    assert f"uid={os.getuid()}" in res.stdout


def test_entrypoint_root_chowns_then_drops_to_puid(tmp_path):
    shim = tmp_path / "bin"
    shim.mkdir()
    log = tmp_path / "calls.log"
    (shim / "id").write_text("#!/bin/sh\necho 0\n")
    (shim / "chown").write_text(f'#!/bin/sh\necho "chown $*" >> "{log}"\nexit 0\n')
    # fake setpriv: log its invocation, skip the --options, run the rest
    (shim / "setpriv").write_text(
        f'#!/bin/sh\necho "setpriv $*" >> "{log}"\n'
        'while [ "${1#--}" != "$1" ]; do shift; done\nexec "$@"\n'
    )
    for f in shim.iterdir():
        f.chmod(0o755)
    data = tmp_path / "data"
    res = _run_entry(
        ["python3", "-c", "import os,sys; print('HOME=' + os.environ.get('HOME', '')); print('cmd=' + sys.argv[1])", "serve"],
        {"UNLIST_DATA_DIR": str(data), "PUID": "568", "PGID": "568"},
        path_prefix=str(shim),
    )
    assert res.returncode == 0, res.stderr
    calls = log.read_text()
    assert f"chown -R 568:568 {data}" in calls
    assert "setpriv --reuid=568 --regid=568 --clear-groups env HOME=" in calls
    assert f"HOME={data}" in res.stdout and "cmd=serve" in res.stdout
    assert data.is_dir()


def test_entrypoint_root_puid_zero_stays_root(tmp_path):
    shim = tmp_path / "bin"
    shim.mkdir()
    (shim / "id").write_text("#!/bin/sh\necho 0\n")
    (shim / "chown").write_text("#!/bin/sh\nexit 0\n")
    for f in shim.iterdir():
        f.chmod(0o755)
    res = _run_entry(
        ["python3", "-c", "print('ran')"],
        {"UNLIST_DATA_DIR": str(tmp_path / "data"), "PUID": "0", "PGID": "0"},
        path_prefix=str(shim),
    )
    assert res.returncode == 0, res.stderr
    assert "ran" in res.stdout  # no setpriv shim present: would have failed if it tried to drop


def test_entrypoint_does_not_leak_a_shell_trap_or_background_process():
    text = ENTRY.read_text()
    assert text.startswith("#!/bin/sh")
    assert 'exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups' in text
    assert "UNLIST_DATA_DIR:-/data" in text


# ---------------------------------------------------------------- docker files

def test_dockerfile_is_self_consistent():
    text = (ROOT / "Dockerfile").read_text()
    assert "FROM python:3.12-slim-bookworm" in text
    assert "tzdata" in text and "util-linux" in text  # TZ + setpriv
    assert "COPY pyproject.toml README.md ./" in text
    assert "COPY unlist ./unlist" in text
    assert "COPY docker/entrypoint.sh /usr/local/bin/unlist-entrypoint" in text
    assert 'pip install --no-cache-dir ".[net]"' in text  # net extra = curl_cffi for verification
    assert 'VOLUME ["/data"]' in text and "EXPOSE 8787" in text
    assert 'ENTRYPOINT ["unlist-entrypoint"]' in text
    assert 'CMD ["unlist", "serve", "--host", "0.0.0.0", "--port", "8787"]' in text
    assert "HEALTHCHECK" in text and "http://127.0.0.1:8787/healthz" in text
    assert "ENV UNLIST_HOST=0.0.0.0" in text  # in-container listen; loopback-only is the host publish's job
    assert "USER " not in text  # the entrypoint drops privileges after chowning /data
    # no build-time secret or host-specific path
    assert "/home/" not in text


def test_dockerignore_keeps_what_the_build_needs():
    lines = {ln.strip() for ln in (ROOT / ".dockerignore").read_text().splitlines() if ln.strip() and not ln.startswith("#")}
    needed = {"pyproject.toml", "README.md", "unlist", "docker/entrypoint.sh"}
    for entry in lines:
        for n in needed:
            assert not (n == entry or n.startswith(entry.rstrip("/") + "/")), f"{entry} would exclude {n}"
    assert "docs" in lines and "tests" in lines and ".venv" in lines


def test_compose_files_parse_and_match_the_image_contract():
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    svc = compose["services"]["unlist"]
    assert svc["build"] == "." and svc["image"] == "unlist:0.1.9"
    assert svc["volumes"] == ["unlist-data:/data"]
    assert any(":8787" in p for p in svc["ports"])
    assert svc["environment"]["UNLIST_DATA_DIR"] == "/data"
    assert "PUID" in svc["environment"] and "PGID" in svc["environment"] and "TZ" in svc["environment"]


def test_truenas_compose_is_a_pull_only_custom_app():
    text = (ROOT / "deploy" / "truenas-compose.yaml").read_text()
    data = yaml.safe_load(text)
    svc = data["services"]["unlist"]
    assert "build" not in svc, "TrueNAS custom apps cannot build images"
    assert "container_name" not in svc
    assert svc["image"] == "ghcr.io/sirdich/unlist:0.1.9"  # pinned release, pullable registry image
    assert svc["volumes"] == ["/mnt/tank/apps/unlist:/data"]
    assert svc["environment"] == ["UNLIST_DATA_DIR=/data", "TZ=America/Los_Angeles", "PUID=568", "PGID=568",
                                 "UNLIST_ALLOWED_HOSTS="]
    assert svc["ports"] == ["127.0.0.1:8787:8787"]  # loopback publish; LAN needs UNLIST_ALLOWED_HOSTS + token
    assert svc["restart"] == "unless-stopped"
    assert "Install via YAML" in text


def _render_compose(text, env):
    """Substitute compose ${VAR:-default} expressions the way Compose would."""
    return re.sub(
        r"\$\{([A-Z_][A-Z0-9_]*)(?::-([^}]*))?\}",
        lambda m: env.get(m.group(1), m.group(2) or ""),
        text,
    )


def _parse_env_example(text):
    env = {}
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            env[key.strip()] = value.strip()
    return env


def test_dockge_compose_is_valid_for_a_dockge_stack():
    raw = (ROOT / "deploy" / "dockge-compose.yaml").read_text()
    body = "\n".join(ln for ln in raw.splitlines() if not ln.lstrip().startswith("#"))
    refs = set(re.findall(r"\$\{([A-Z_][A-Z0-9_]*)", body))
    env = _parse_env_example((ROOT / "deploy" / "dockge.env.example").read_text())
    assert refs <= set(env), f"undocumented compose variables: {sorted(refs - set(env))}"
    assert set(env) == {"UNLIST_DATA_PATH", "TZ", "PUID", "PGID", "UNLIST_PORT", "UNLIST_BIND_IP", "UNLIST_TAG",
                        "OLLAMA_API_KEY", "OLLAMA_MODEL", "UNLIST_ALLOWED_HOSTS", "UNLIST_API_TOKEN"}

    # No .env at all: the defaults track :latest and pull it on every Deploy.
    svc = yaml.safe_load(_render_compose(raw, {}))["services"]["unlist"]
    assert svc["image"] == "ghcr.io/sirdich/unlist:latest"
    assert svc["pull_policy"] == "always"  # docker compose up (Dockge "Deploy") pulls first
    assert svc["container_name"] == "unlist" and svc["restart"] == "unless-stopped"
    assert svc["ports"] == ["127.0.0.1:8787:8787"]  # loopback by default, never 0.0.0.0
    assert svc["volumes"] == ["/mnt/tank/apps/unlist:/data"]
    assert svc["environment"] == ["UNLIST_DATA_DIR=/data", "TZ=UTC", "PUID=568", "PGID=568", "OLLAMA_API_KEY=", "OLLAMA_MODEL=",
                                 "UNLIST_ALLOWED_HOSTS="]
    assert "build" not in svc

    # The sample .env overrides every knob without changing the stack shape.
    env.update({"UNLIST_DATA_PATH": "/mnt/vault/apps/unlist", "UNLIST_BIND_IP": "127.0.0.1",
                "UNLIST_PORT": "8087", "UNLIST_TAG": "0.1.9", "TZ": "Europe/Paris"})
    svc = yaml.safe_load(_render_compose(raw, env))["services"]["unlist"]
    assert svc["image"] == "ghcr.io/sirdich/unlist:0.1.9"  # pinning a release still pulls it on Deploy
    assert svc["pull_policy"] == "always"
    assert svc["ports"] == ["127.0.0.1:8087:8787"]
    assert svc["volumes"] == ["/mnt/vault/apps/unlist:/data"]
    assert "TZ=Europe/Paris" in svc["environment"]
    # the compose still lives in the deploy/ directory of the repo, and the
    # deployment docs point at both Dockge files
    deployment = (ROOT / "docs" / "deployment.md").read_text()
    assert "deploy/dockge-compose.yaml" in deployment and "deploy/dockge.env.example" in deployment
    assert "Option B — Dockge" in deployment


def test_version_strings_are_consistent_across_packaging_and_docs():
    """A release bump must update code, packaging files and the README together."""
    import unlist

    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    assert version == unlist.__version__

    dockerfile = (ROOT / "Dockerfile").read_text()
    assert f"ARG UNLIST_VERSION={version}" in dockerfile
    assert f"unlist:{version}" in dockerfile  # build/run header comments

    makefile = (ROOT / "Makefile").read_text()
    assert f"IMAGE ?= unlist:{version}" in makefile and f"VERSION ?= {version}" in makefile

    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    assert compose["services"]["unlist"]["image"] == f"unlist:{version}"

    truenas = yaml.safe_load((ROOT / "deploy" / "truenas-compose.yaml").read_text())
    assert truenas["services"]["unlist"]["image"] == f"ghcr.io/sirdich/unlist:{version}"

    # the Dockge stack tracks :latest; the env example documents the pin
    dockge_env = _parse_env_example((ROOT / "deploy" / "dockge.env.example").read_text())
    assert dockge_env["UNLIST_TAG"] == "latest"

    deployment = (ROOT / "docs" / "deployment.md").read_text()
    assert f"ghcr.io/sirdich/unlist:{version}" in deployment and f"docker build -t unlist:{version} ." in deployment
    assert "pull_policy: always" in deployment

    # no stale release string on any packaging/doc surface
    for rel in ("Dockerfile", "Makefile", "docker-compose.yml", "deploy/truenas-compose.yaml",
                "deploy/dockge-compose.yaml", "deploy/dockge.env.example", "README.md"):
        text = (ROOT / rel).read_text()
        for old in ("0.1.0", "0.1.1", "0.1.2", "0.1.3", "0.1.4", "0.1.5", "0.1.6", "0.1.7", "0.1.8"):
            assert old not in text, f"{rel} still mentions the old version {old}"


def test_github_workflow_publishes_multi_arch_image_to_ghcr():
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "docker-publish.yml").read_text())
    # PyYAML parses the bare key `on` as boolean True
    triggers = wf.get("on") or wf.get(True)
    assert "push" in triggers and "pull_request" in triggers
    assert wf["permissions"]["packages"] == "write"
    jobs = wf["jobs"]
    assert jobs["build"]["needs"] == "test"
    lint = [s for s in jobs["test"]["steps"] if "ruff check" in str(s.get("run", ""))]
    assert lint, "the test job must run ruff check before pytest"
    build = [s for s in jobs["build"]["steps"] if s.get("uses", "").startswith("docker/build-push-action")][0]
    assert "linux/amd64,linux/arm64" in build["with"]["platforms"]
    assert "ghcr.io" in str(jobs["build"]["steps"])
