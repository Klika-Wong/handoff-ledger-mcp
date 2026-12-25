"""Offline tests for opt-in background service lifecycle and crash/reboot recovery (#11)."""
from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import plistlib
import tempfile
import time
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from handoff_ledger_mcp import Exchange, cli, schedules, service
from handoff_ledger_mcp.peers import Listener


def _route(topic="north", host="codex", limit=2):
    return dict(
        topic=topic,
        host=host,
        model="local",
        brief="operator-review-instruction-xyz",
        limit=limit,
        follow_up=False,
        context="shared",
    )


def _plan(*routes, calls=2, ttl=120):
    return dict(calls=calls, chars=200000, parallel=2, ttl=ttl, routes=list(routes))


def _crash_after_stage(ex, spec, ident, idle):
    original = Listener._stage

    def interrupt(worker, revision, reply):
        original(worker, revision, reply)
        os._exit(73)

    with patch.object(Listener, "_stage", interrupt):
        schedules.supervise(
            ex,
            spec,
            ident,
            factory=lambda *_: lambda _: "saved across reboot",
            idle=idle,
            lease=5,
        )


def _crash_before_stage(ex, spec, ident, idle):
    def interrupt(*_):
        def run(_packet):
            os._exit(74)
        return run

    schedules.supervise(ex, spec, ident, factory=interrupt, idle=idle, lease=5)


class ServiceLifecycleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="hl-service-test-")
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.project = base / "project"
        self.project.mkdir()
        self.home = base / "home"
        self.unit_dir = base / "autostart-units"
        self.ex = Exchange(self.project)
        self.spec = _plan(_route())
        self.plan_path = base / "plan.json"
        self.plan_path.write_text(json.dumps(self.spec), encoding="utf-8")
        self.approval = schedules.authorize(self.ex, self.spec)

    def _emit(self, topic="north", revision=0, body="ready"):
        return self.ex.task_handoff(topic, body, revision, "tester", [])

    def _run_cli(self, *argv: str) -> tuple[int, str]:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli.main(list(argv))
        return code, buf.getvalue()

    def test_opt_in_only_no_startup_side_effects(self):
        code, _ = self._run_cli("--home", str(self.home), "--project", str(self.project), "init")
        self.assertEqual(code, 0)
        code, _ = self._run_cli("--home", str(self.home), "--project", str(self.project), "status")
        self.assertEqual(code, 0)
        self.assertFalse((self.home / "services").exists())
        self.assertFalse(self.unit_dir.exists())

        installed = service.install(
            self.ex,
            name="nightly",
            plan_path=self.plan_path,
            approval=self.approval,
            home=self.home,
            autostart=False,
            unit_dir=self.unit_dir,
        )
        self.assertTrue(installed["installed"])
        self.assertFalse(installed["autostart"])
        self.assertIsNone(installed["unit_path"])
        self.assertFalse(installed["unit_exists"])
        self.assertTrue(Path(installed["staged_unit_path"]).is_file())
        self.assertFalse(self.unit_dir.exists())

    def test_portable_unit_generation_and_disable_remove_all_platforms(self):
        for idx, plat in enumerate(("linux", "macos", "windows")):
            spec = _plan(_route(topic=f"topic-{idx}"))
            plan_file = self.plan_path.parent / f"plan-{plat}.json"
            plan_file.write_text(json.dumps(spec), encoding="utf-8")
            approval = schedules.authorize(self.ex, spec)
            name = f"svc-{plat}"
            info = service.install(
                self.ex,
                name=name,
                plan_path=plan_file,
                approval=approval,
                home=self.home,
                autostart=True,
                platform=plat,
                unit_dir=self.unit_dir,
            )
            self.assertTrue(info["autostart"])
            self.assertTrue(info["unit_exists"])
            unit_file = Path(info["unit_path"])
            self.assertTrue(unit_file.is_file())
            content = unit_file.read_text(encoding="utf-8")
            self.assertIn("unit_commands", info)
            self.assertIn("disable", info["unit_commands"])
            self.assertIn("remove", info["unit_commands"])

            if plat == "linux":
                self.assertIn("[Unit]", content)
                self.assertIn("ExecStart=", content)
                self.assertIn("service run --name svc-linux", content)
                self.assertIn("systemctl --user disable", info["unit_commands"]["disable"])
            elif plat == "macos":
                parsed = plistlib.loads(content.encode("utf-8"))
                self.assertEqual(parsed["Label"], f"io.github.klika-wong.handoff-ledger.{name}")
                self.assertTrue(parsed["RunAtLoad"])
                self.assertIn("run", parsed["ProgramArguments"])
                self.assertIn("launchctl bootout", info["unit_commands"]["disable"])
            else:
                root = ET.fromstring(content)
                self.assertTrue(root.tag.endswith("Task"))
                self.assertIn("MultipleInstancesPolicy", content)
                self.assertIn("IgnoreNew", content)
                self.assertIn("schtasks /Delete", info["unit_commands"]["remove"])

            disabled = service.disable(name, home=self.home)
            self.assertFalse(disabled["autostart"])
            self.assertTrue(disabled["unit_removed"])
            self.assertFalse(unit_file.exists())

            removed = service.remove(name, home=self.home)
            self.assertTrue(removed["removed"])
            self.assertFalse((self.home / "services" / name).exists())

    def test_real_background_process_start_status_stop_restart_remove(self):
        service.install(
            self.ex,
            name="bg-worker",
            plan_path=self.plan_path,
            approval=self.approval,
            home=self.home,
            lease=5,
            restarts=1,
        )
        self.addCleanup(
            lambda: service.remove("bg-worker", home=self.home)
            if (self.home / "services" / "bg-worker").exists()
            else None
        )
        started = service.start("bg-worker", home=self.home, wait_seconds=8.0)
        self.assertTrue(started["running"])
        self.assertIsInstance(started["pid"], int)
        self.assertFalse(started["stale_pid"])
        self.assertEqual(started["project"], str(self.ex.project))
        self.assertEqual(started["schedule"]["state"], "active")
        self.assertEqual(started["schedule"]["remaining_calls"], 2)
        self.assertNotIn("operator-review-instruction-xyz", json.dumps(started))

        # Single-worker ownership: second start and second runner both fail while running.
        with self.assertRaisesRegex(ValueError, "already running"):
            service.start("bg-worker", home=self.home)
        with self.assertRaisesRegex(ValueError, "already running"):
            service.run_service("bg-worker", home=self.home, use_guard=False)
        with self.assertRaisesRegex(ValueError, "already bound"):
            service.install(
                self.ex,
                name="duplicate-worker",
                plan_path=self.plan_path,
                approval=self.approval,
                home=self.home,
            )

        restarted = service.restart("bg-worker", home=self.home, timeout=10.0, wait_seconds=8.0)
        self.assertTrue(restarted["running"])
        self.assertIsInstance(restarted["pid"], int)
        self.assertNotEqual(restarted["pid"], started["pid"])
        self.assertEqual(restarted["project"], str(self.ex.project))
        self.assertEqual(restarted["schedule"]["remaining_calls"], 2)

        stopped = service.stop("bg-worker", home=self.home, timeout=10.0)
        self.assertTrue(stopped["stopped"])
        self.assertFalse(stopped["running"])
        self.assertIsNone(stopped["pid"])
        # Stopping the service preserves the approval instead of silently revoking it.
        self.assertEqual(stopped["schedule"]["state"], "active")

        removed = service.remove("bg-worker", home=self.home, revoke=True)
        self.assertTrue(removed["removed"])
        self.assertTrue(removed["revoked"])
        self.assertEqual(schedules.control(self.ex, self.approval)["state"], "revoked")

    def test_staged_reply_recovery_across_crash_and_host_reboot(self):
        service.install(
            self.ex,
            name="recover-staged",
            plan_path=self.plan_path,
            approval=self.approval,
            home=self.home,
            idle=2,
            lease=5,
            restarts=1,
        )
        self._emit()
        # Simulate a worker that staged its reply and crashed before committing (restarts=0).
        with self.assertRaisesRegex(ValueError, "worker restart limit reached"):
            schedules.guard(
                self.ex,
                self.spec,
                self.approval,
                idle=3,
                restarts=0,
                child=_crash_after_stage,
            )

        # Simulate stale PID left behind in state.json after a host reboot.
        state_file = self.home / "services" / "recover-staged" / "state.json"
        state_file.write_text(json.dumps({"pid": 999999, "run_id": "pre-reboot"}), encoding="utf-8")

        st = service.status("recover-staged", home=self.home)
        self.assertFalse(st["running"])
        self.assertTrue(st["stale_pid"])
        self.assertEqual(st["schedule"]["jobs"], {"staged": 1})
        self.assertEqual(st["schedule"]["used"], 1)
        self.assertEqual(st["schedule"]["remaining_calls"], 1)

        calls = []

        def forbidden(*_):
            calls.append(1)
            raise AssertionError("provider must not be called again for staged reply")

        result = service.run_service(
            "recover-staged",
            home=self.home,
            factory=forbidden,
            use_guard=False,
        )
        self.assertEqual(calls, [])
        self.assertEqual(result["used"], 1)
        self.assertEqual(result["jobs"], {"done": 1})
        self.assertEqual(self.ex.task_handoff("north")["summary"], "ready\nsaved across reboot")

    def test_no_blind_replay_after_uncertain_outcome(self):
        service.install(
            self.ex,
            name="uncertain-guard",
            plan_path=self.plan_path,
            approval=self.approval,
            home=self.home,
            idle=2,
            lease=5,
            restarts=0,
        )
        self._emit()
        # Crash mid-inference before staging so delivery remains `running` in SQLite.
        with self.assertRaisesRegex(ValueError, "worker restart limit reached"):
            schedules.guard(
                self.ex,
                self.spec,
                self.approval,
                idle=3,
                restarts=0,
                child=_crash_before_stage,
            )

        calls = []

        def forbidden(*_):
            calls.append(1)
            raise AssertionError("uncertain delivery must never be replayed blindly")

        # First recovery transitions the orphaned running job to `uncertain` with zero model calls.
        first = service.run_service(
            "uncertain-guard",
            home=self.home,
            factory=forbidden,
            use_guard=False,
        )
        self.assertEqual(calls, [])
        self.assertEqual(first["jobs"], {"uncertain": 1})
        self.assertEqual(self.ex.task_handoff("north")["revision"], 1)

        # Subsequent restart refuses to launch until operator inspects uncertain outcome.
        with self.assertRaisesRegex(ValueError, "uncertain delivery"):
            service.start("uncertain-guard", home=self.home)
        with self.assertRaisesRegex(ValueError, "uncertain delivery"):
            service.run_service("uncertain-guard", home=self.home, factory=forbidden, use_guard=False)
        self.assertEqual(calls, [])

    def test_zero_model_calls_after_revocation_expiry_and_plan_tamper(self):
        service.install(
            self.ex,
            name="guarded",
            plan_path=self.plan_path,
            approval=self.approval,
            home=self.home,
            idle=2,
            lease=5,
        )
        self._emit()

        # Tampering with plan.json after install blocks launch.
        tampered = _plan(_route(limit=1))
        self.plan_path.write_text(json.dumps(tampered), encoding="utf-8")
        self.assertFalse(service.status("guarded", home=self.home)["plan_matches"])
        with self.assertRaisesRegex(ValueError, "plan file changed"):
            service.start("guarded", home=self.home)
        self.plan_path.write_text(json.dumps(self.spec), encoding="utf-8")
        self.assertTrue(service.status("guarded", home=self.home)["plan_matches"])

        # Expired schedule refuses to run with zero model calls.
        calls = []

        def forbidden(*_):
            calls.append(1)
            raise AssertionError("must not call model")

        with patch("time.time", return_value=time.time() + 300):
            self.assertEqual(service.status("guarded", home=self.home)["schedule"]["state"], "expired")
            with self.assertRaisesRegex(ValueError, "expired"):
                service.run_service("guarded", home=self.home, factory=forbidden, use_guard=False)
        self.assertEqual(calls, [])

        # Revoked schedule refuses both start() and run_service() with zero model calls.
        schedules.control(self.ex, self.approval, "revoke")
        self.assertEqual(service.status("guarded", home=self.home)["schedule"]["state"], "revoked")
        with self.assertRaisesRegex(ValueError, "revoked"):
            service.start("guarded", home=self.home)
        with self.assertRaisesRegex(ValueError, "revoked"):
            service.run_service("guarded", home=self.home, factory=forbidden, use_guard=False)
        self.assertEqual(calls, [])

        # Transient `hl listen` approvals are rejected at install time.
        transient_spec = _plan(_route(topic="ephemeral"))
        transient_plan = self.plan_path.parent / "transient.json"
        transient_plan.write_text(json.dumps(transient_spec), encoding="utf-8")
        transient_id = schedules.authorize(self.ex, transient_spec, transient=True)
        with self.assertRaisesRegex(ValueError, "transient"):
            service.install(
                self.ex,
                name="ephemeral-svc",
                plan_path=transient_plan,
                approval=transient_id,
                home=self.home,
            )

    def test_cli_service_json_roundtrip(self):
        code, out = self._run_cli(
            "--home", str(self.home),
            "--project", str(self.project),
            "service", "install",
            "--name", "cli-svc",
            "--plan", str(self.plan_path),
            "--approval", self.approval,
            "--autostart",
            "--unit-dir", str(self.unit_dir),
        )
        self.assertEqual(code, 0)
        installed = json.loads(out)
        self.assertEqual(installed["name"], "cli-svc")
        self.assertTrue(installed["unit_exists"])

        code, out = self._run_cli("--home", str(self.home), "service", "status")
        self.assertEqual(code, 0)
        listed = json.loads(out)
        self.assertEqual([item["name"] for item in listed["services"]], ["cli-svc"])

        code, out = self._run_cli("--home", str(self.home), "service", "disable", "--name", "cli-svc")
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["unit_removed"])

        code, out = self._run_cli("--home", str(self.home), "service", "remove", "--name", "cli-svc")
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["removed"])

    def test_invalid_service_names_and_symlink_rejection(self):
        for bad in ("", "BadName", "../escape", "con", "nul", "a/b"):
            with self.assertRaises(ValueError):
                service.validate_service_name(bad)
        link_plan = self.plan_path.parent / "link-plan.json"
        try:
            link_plan.symlink_to(self.plan_path)
        except OSError:
            return
        with self.assertRaisesRegex(ValueError, "symlinks"):
            service.install(
                self.ex,
                name="linked-plan",
                plan_path=link_plan,
                approval=self.approval,
                home=self.home,
            )


if __name__ == "__main__":
    unittest.main()
