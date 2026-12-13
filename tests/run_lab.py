"""Cross-platform entry point for offline SIP video tests. Requires Docker Compose."""
import argparse
import os
from pathlib import Path
import subprocess
import uuid


ROOT = Path(__file__).resolve().parents[1]
SUITES = ("unit", "control", "standard", "matrix", "loopback", "manual", "cameras", "repeat", "soak", "soak-hd")
PROJECT = "tg2sip-qa-" + uuid.uuid4().hex[:8]


def compose(*args, check=True, **kwargs):
    return subprocess.run([
        "docker", "compose", "-p", PROJECT, "-f", "compose.test.yml",
        "-f", "compose.gateway.yml", "--profile", "cameras", *args,
    ], cwd=ROOT, check=check, **kwargs)


def run(suite):
    os.environ["LAB_MODULE"] = "loopback" if suite in ("loopback", "manual") else "receiver"
    os.environ["LAB_SUITE"] = suite
    if suite == "unit":
        compose("run", "--rm", "--no-deps", "gateway", "python", "-m", "unittest", "-v",
                "lab.test_sip_video", "lab.test_video_ports")
    elif suite == "control":
        compose("run", "--rm", "test-runner")
    else:
        if suite == "cameras":
            compose("up", "-d", "rtsp", "camera")
        compose("up", "-d", "--force-recreate", "gateway")
        compose("run", "--rm", "--no-deps", "test-runner", "python3", "-u", "/test/gateway_call.py")
        logs = compose("logs", "--no-log-prefix", "gateway", capture_output=True)
        lines = logs.stdout.decode(errors="replace").splitlines()
        if suite == "repeat":
            ports = [int(line.split("recvonly port=")[1]) for line in lines if "SIP video recvonly port=" in line]
            if ports != list(range(4200, 4300, 2)) * 2:
                raise RuntimeError(f"Unexpected video port rotation: {ports}")
        for line in lines:
            if line.startswith(("sample ", "stats ", "peak ", "RTC ", "First ", "camera-", "reverse-")):
                print(line)
            if "Traceback (most recent call last)" in line:
                raise RuntimeError("Unexpected gateway exception")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suites", choices=SUITES, nargs="+")
    suites = parser.parse_args().suites
    try:
        compose("build")
        for suite in suites:
            print(f"Running {suite}", flush=True)
            run(suite)
            print(f"PASS {suite}", flush=True)
    except Exception:
        compose("logs", "--tail", "60", check=False)
        raise
    finally:
        compose("down", "--rmi", "local")


if __name__ == "__main__":
    main()
