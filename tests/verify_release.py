#!/usr/bin/env python3
"""Exercise the pinned release's Cursor hooks in disposable homes; no installation.

Usage: python3 tests/verify_release.py --package pilot.tar.gz --installer installer.sh --node /path/to/node
"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile

spec = importlib.util.spec_from_file_location("pilot_setup", Path(__file__).parents[1] / "bin/pilot_setup.py")
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)


def verify(package, installer, node):
    for name, path in (("pilot.tar.gz", package), ("installer.sh", installer)):
        assert setup.digest(path.read_bytes()) == setup.ASSETS[name][1], f"Checksum mismatch: {name}"
    agent_ids = setup.packaged_agent_ids(package)
    checks = []
    with tempfile.TemporaryDirectory(prefix="agent-activity-release-") as temporary:
        root = Path(temporary).resolve()
        with tarfile.open(package, "r:gz") as archive:
            version = archive.extractfile("loongsuite-pilot/VERSION").read().decode()
            assert f"version={setup.VERSION}\n" in version
            for member in archive:
                path = Path(member.name)
                if not str(path).startswith("loongsuite-pilot/assets/hooks/") or not member.isfile():
                    continue
                assert ".." not in path.parts and not path.is_absolute()
                target = root / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.extractfile(member).read())
        processor = root / "loongsuite-pilot/assets/hooks/cursor-hook-processor.mjs"
        for variant, cursor_version in (("cursor", "1.7.0"), ("cursor-cli", "2026.11.17")):
            for capture in (False, True):
                home = root / f"{variant}-{capture}"
                home.mkdir()
                data = home / ".loongsuite-pilot"
                data.mkdir()
                cfg = setup.Setup(home=home, env={"HOME": str(home)}).seed_config(agent_ids)
                cfg["agents"][variant].update(enabled=True, captureMessageContent=capture)
                (data / "config.json").write_text(json.dumps(cfg))
                env = {"HOME": str(home), "USERPROFILE": str(home), "PATH": os.environ.get("PATH", ""),
                       "LOONGSUITE_PILOT_DATA_DIR": str(data), "AGENT_DATA_COLLECTION_CONFIG": str(data / "config.json"),
                       "LOONGSUITE_CURSOR_RAW_TRACE": "1"}
                marker = "PRIVATE_RELEASE_PROBE_" + variant

                def send(event, **fields):
                    result = subprocess.run([node, str(processor)], env=env, text=True, capture_output=True,
                                            timeout=20, input=json.dumps({"hook_event_name": event,
                                            "conversation_id": "release-probe", "cursor_version": cursor_version, **fields}))
                    assert result.returncode == 0, result.stderr
                    assert result.stdout.strip() == "{}", result.stdout

                send("beforeSubmitPrompt", prompt=marker + "_prompt")
                send("preToolUse", tool_name="read", tool_use_id="probe-call", tool_input={"file": marker + "_argument"})
                send("postToolUse", tool_name="read", tool_use_id="probe-call", tool_output=marker + "_result")
                send("afterAgentResponse", text=marker + "_reply", output_tokens=9)
                journal = (data / "state/cursor/event-journal.jsonl").read_text()
                assert (marker in journal) == capture
                assert "probe-call" in journal and '"output_tokens":9' in journal
                raw = data / "logs/cursor/raw/cursor-raw-trace.jsonl"
                assert raw.exists() == capture
                if capture:
                    assert marker in raw.read_text()
                send("stop", status="completed")
                history_files = list((data / "logs/cursor/history").glob("*"))
                history = "".join(p.read_text() for p in history_files if p.is_file())
                assert '"gen_ai.usage.output_tokens":9' in history and "probe-call" in history
                assert (marker in history) == capture
                if not capture:
                    for path in data.rglob("*.jsonl"):
                        assert marker not in path.read_text(), f"Content leaked into {path.relative_to(data)}"
                checks.append({"agent": variant, "capture": capture, "journalPolicy": "passed",
                               "rawTracePolicy": "passed", "historyPolicy": "passed", "usagePreserved": True})
    return {"version": setup.VERSION, "checksumsVerified": True, "packagedAgents": len(agent_ids), "checks": checks}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--installer", type=Path, required=True)
    parser.add_argument("--node", required=True)
    args = parser.parse_args()
    print(json.dumps(verify(args.package, args.installer, args.node), indent=2))
