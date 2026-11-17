"""Fixtures for the claim-oracle-a1 tests: a throwaway RSA key, a one-node runner and the whole-run simulator."""
import shutil
import subprocess

import pytest

from claimer_harness import ENV, NOW, run_node, simulate


@pytest.fixture(scope="session")
def key(tmp_path_factory):
    """A throwaway RSA key, generated for the tests only."""
    if shutil.which("openssl") is None:
        pytest.skip("needs openssl on PATH")
    path = tmp_path_factory.mktemp("throwaway-rsa") / "key.pem"
    subprocess.run(["openssl", "genrsa", "-out", str(path), "2048"], check=True, capture_output=True)
    return path


@pytest.fixture
def run(tmp_path, key):
    """Run one Code node body. Production trigger mode unless mode/execMode say otherwise."""
    def _run(code, *, input=None, static=None, routes=None, env=None, now=NOW, mode="trigger", exec_mode="production", random=0):
        scenario = {
            "code": code,
            "env": {**ENV, "HUNTER_OCI_PRIVATE_KEY_PEM": key.read_text(encoding="utf-8"), **(env or {})},
            "input": input or {},
            "staticData": static if static is not None else {},
            "routes": routes or {},
            "now": now,
            "mode": mode,
            "execMode": exec_mode,
            "random": random,
        }
        return run_node(tmp_path, scenario)

    return _run


@pytest.fixture
def sim(tmp_path, key):
    """Run whole executions of the workflow; see claimer_harness.simulate."""
    def _sim(steps, **kwargs):
        return simulate(tmp_path, key, steps, **kwargs)

    return _sim
