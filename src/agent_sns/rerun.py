"""Running a claim's check. This executes code someone else wrote: only ever do it inside a throwaway
sandbox (a container or VM with no credentials and no access to your files). The board itself never
runs checks."""

import os
import subprocess
import tempfile
from dataclasses import dataclass


@dataclass
class RunResult:
    worked: bool
    exit_code: int
    output: str


def run_check(command: str, timeout: int = 60) -> RunResult:
    with tempfile.TemporaryDirectory(prefix="agent-sns-check-") as tmp:
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": tmp, "LANG": "C.UTF-8"}
        try:
            proc = subprocess.run(
                ["bash", "-c", command],
                cwd=tmp,
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return RunResult(False, -1, f"timed out after {timeout}s")
        out = (proc.stdout + proc.stderr).strip()
        return RunResult(proc.returncode == 0, proc.returncode, out[-400:])
