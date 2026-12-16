from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib.util
import io
import json
import re
import stat
import sys
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import test_vnext_eidos_v3 as fixtures


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.EidosV3Test()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.fixture.install()
        self.root = self.fixture.root
        name = "workflow_tool_" + str(id(self))
        spec = importlib.util.spec_from_file_location(
            name, self.root / ".agents/tools/eidos.py"
        )
        self.tool = importlib.util.module_from_spec(spec)
        sys.modules[name] = self.tool
        self.addCleanup(sys.modules.pop, name, None)
        spec.loader.exec_module(self.tool)

    def request(self, **changes):
        return {
            "slug": "small-change",
            "title": "Clarify parser contract",
            "owner": "member:a",
            "stage": "S01",
            "write_scope": ["src/parser"],
            "risk": "R1",
            "actor": "agent:test",
            "intent": "Make empty input deterministic.",
            "completion_criteria": "Empty input returns no rows.",
            "verification_plan": "Run parser boundary tests.",
            **changes,
        }

    def call(self, operation, payload):
        with (
            mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))),
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            code = self.tool._command_work(
                argparse.Namespace(root=self.root, operation=operation, input="-")
            )
        return code, json.loads(output.getvalue())

    def start(self):
        code, result = self.call("start", self.request())
        self.assertEqual(code, 0, result)
        return result["data"]

    def finish_request(self, started, **changes):
        return {
            "work_id": started["work_id"],
            "claim_id": started["claim_id"],
            "actor": "agent:test",
            "status": "done",
            "result": "Empty input now returns no rows.",
            "evidence": "Parser boundary tests passed.",
            **changes,
        }

    def test_lifecycle_retry_and_closed_bytes(self):
        index = self.fixture.index_identity(self.root)
        started = self.start()
        target = self.root / started["path"]
        initial = target.read_bytes()
        created_at = re.search(rb"(?m)^created_at: (\S+)$", initial).group(1).decode()
        expected_stamp = created_at[:19].translate(str.maketrans("", "", "-T:"))
        self.assertRegex(
            started["work_id"], rf"^W-{expected_stamp}-m-a-[a-f0-9]{{12}}-"
        )
        self.assertIn(started["path"], self.tool._load_claims(self.root)[0]["paths"])
        with mock.patch.object(self.tool, "_now", return_value="2099-01-01T00:00:00Z"):
            self.assertEqual(self.call("start", self.request())[1]["data"], started)
        self.assertEqual(initial, target.read_bytes())
        request = self.finish_request(started)
        code, result = self.call("finish", request)
        self.assertEqual(code, 0, result)
        finished = target.read_bytes()
        self.assertEqual(self.call("finish", request)[0], 0)
        self.assertEqual(finished, target.read_bytes())
        self.assertEqual(
            self.call("finish", {**request, "result": "Different result."})[0], 2
        )
        self.assertEqual(finished, target.read_bytes())
        self.assertEqual(self.tool._load_claims(self.root)[0]["status"], "released")
        self.assertEqual(index, self.fixture.index_identity(self.root))

    def test_short_work_and_optional_follow_up(self):
        started = self.start()
        target = self.root / started["path"]
        before = target.read_bytes()
        self.assertEqual(before.split(b"## Deviation and Next\n")[1].strip(), b"none")
        for invalid in (
            "",
            None,
            "none",
            "Details\n## Evidence\ninjected",
            "   ## Evidence\ninjected",
            "Details\u2028## Evidence\ninjected",
        ):
            request = self.finish_request(started, deviation_and_next=invalid)
            code, result = self.call("finish", request)
            self.assertEqual(code, 2, result)
            self.assertEqual(result["error"]["code"], "work_input")
            self.assertEqual(before, target.read_bytes())
        follow_up = "- Residual risk: Retry is untested.\n- Next: Check retries."
        request = self.finish_request(started, deviation_and_next=follow_up)
        for _ in range(2):
            code, result = self.call("finish", request)
            self.assertEqual(code, 0, result)
        self.assertEqual(
            target.read_text(encoding="utf-8")
            .split("## Deviation and Next\n")[1]
            .strip(),
            follow_up,
        )

    def test_detailed_work_preserves_existing_follow_up(self):
        for n, extra in enumerate(({}, {"deviation_and_next": "Additional note."})):
            code, result = self.call("start", self.request(risk="R2", slug=f"case-{n}"))
            self.assertEqual(code, 0, result)
            started = result["data"]
            path = self.root / started["path"]
            text = path.read_bytes()
            self.assertIn(b"- Plan deviation: none", text)
            path.write_bytes(
                text.replace(
                    b"- Residual risk: none", b"- Residual risk: Existing note."
                ).replace(b"## Deviation and Next", b"##  Deviation and Next  ")
            )
            code, result = self.call("finish", self.finish_request(started, **extra))
            self.assertEqual(code, 0, result)
            final = path.read_bytes()
            self.assertIn(b"- Residual risk: Existing note.", final)
            self.assertEqual(b"Additional note." in final, bool(extra))

    def test_busy_lock_retries_only_acquisition_and_never_breaks_the_lock(self):
        lock = self.root / ".git/eidos/claims.lock"
        lock.parent.mkdir(exist_ok=True)
        lock.write_bytes(b"another owner")
        with mock.patch.object(self.tool.time, "sleep") as pause:
            code, result = self.call("start", self.request())
        self.assertEqual((code, result["error"]["code"]), (2, "claim_store_busy"))
        self.assertEqual(
            pause.call_args_list, [mock.call(0.25), mock.call(0.5), mock.call(1)]
        )
        self.assertEqual(lock.read_bytes(), b"another owner")
        self.assertEqual(self.tool.inspect_project(self.root).work, [])
        with mock.patch.object(
            self.tool.time, "sleep", side_effect=lambda _: lock.unlink()
        ) as pause:
            started = self.start()
        pause.assert_called_once_with(0.25)
        lock.write_bytes(b"another owner")
        target = self.root / started["path"]

        def edit_and_unlock(_):
            target.write_bytes(target.read_bytes() + b"\nKeep this change.\n")
            lock.unlink()

        with mock.patch.object(self.tool.time, "sleep", side_effect=edit_and_unlock):
            code, result = self.call("finish", self.finish_request(started))
        self.assertEqual((code, result["error"]["code"]), (2, "work_changed"))
        self.assertIn(b"Keep this change.", target.read_bytes())
        self.assertIn(b"status: in_progress", target.read_bytes())
        self.assertFalse(lock.exists())
        self.assertEqual(self.call("finish", self.finish_request(started))[0], 0)

    def test_work_validation_reports_offending_work_and_diagnostic(self):
        other = self.fixture.create_work(slug="malformed")
        other.write_bytes(
            other.read_bytes().replace(
                b"Work record created.", b"Work record created.\n- bad"
            )
        )
        code, result = self.call("start", self.request())
        self.assertEqual((code, result["error"]["code"]), (2, "validation_failed"))
        self.assertIn(other.stem, result["error"]["message"])
        self.assertIn("validate --json", result["error"]["message"])
        self.assertIn("work_progress", result["error"]["message"])

    def test_guard_hashes_metadata_and_rejects_unsafe_files_before_reading(self):
        model = self.tool.inspect_project(self.root)
        relative = ".agents/eidos/work/notes.md"
        path = model.root / relative
        path.write_bytes(b"retained note")
        state = path.stat()
        guards = self.tool._work_guards(model, model.root)
        self.assertEqual(
            guards[relative],
            {
                "sha256": hashlib.sha256(b"retained note").hexdigest(),
                "mode": stat.S_IMODE(state.st_mode),
                "mtime_ns": state.st_mtime_ns,
            },
        )
        path.write_bytes(b"changed note")
        self.assertNotEqual(
            guards[relative]["sha256"],
            self.tool._work_guards(model, model.root)[relative]["sha256"],
        )

        # Check Win32 reparse and POSIX file types on every host, even where
        # the current account cannot create links or special files.
        lstat = Path.lstat
        read = Path.read_bytes

        def read_guarded(item):
            self.assertNotEqual(item, path)
            return read(item)

        for mode, attributes in (
            (stat.S_IFLNK, 0),
            (stat.S_IFIFO, 0),
            (stat.S_IFDIR, stat.FILE_ATTRIBUTE_REPARSE_POINT),
            (stat.S_IFREG, stat.FILE_ATTRIBUTE_REPARSE_POINT),
        ):
            unsafe = SimpleNamespace(st_mode=mode, st_file_attributes=attributes)
            with (
                self.subTest(mode=mode, attributes=attributes),
                mock.patch.object(
                    Path, "lstat", lambda item: unsafe if item == path else lstat(item)
                ),
                mock.patch.object(Path, "read_bytes", read_guarded),
                self.assertRaises(self.tool.EidosError) as raised,
            ):
                self.tool._work_guards(model, model.root)
            self.assertEqual(raised.exception.code, "work_path")

    def test_guard_rejects_real_symbolic_link(self):
        model = self.tool.inspect_project(self.root)
        link = model.root / ".agents/eidos/work/other.md"
        target = model.root / "other.md"
        target.write_bytes(b"do not follow")
        try:
            link.symlink_to(target)
        except OSError:
            self.skipTest("symbolic link creation unavailable")
        with self.assertRaises(self.tool.EidosError) as raised:
            self.tool._work_guards(model, model.root)
        self.assertEqual(raised.exception.code, "work_path")
        self.assertEqual(target.read_bytes(), b"do not follow")

    def test_timestamp_parent_dependency_and_claim_references_survive_finish(self):
        parent = self.start()
        request = self.request(
            slug="linked-child",
            write_scope=["src/child"],
            parent=parent["work_id"],
            depends_on=[parent["work_id"]],
        )
        code, response = self.call("start", request)
        self.assertEqual(code, 0, response)
        child = response["data"]
        self.assertRegex(child["work_id"], r"^W-\d{14}-m-a-[a-f0-9]{12}-")
        model = self.tool.inspect_project(self.root)
        self.assertFalse(model.errors)
        item = next(item for item in model.work if item["work_id"] == child["work_id"])
        self.assertEqual(item["parent_work_id"], parent["work_id"])
        self.assertEqual(item["depends_on"], parent["work_id"])
        claims = {
            claim["work_id"]: claim for claim in self.tool._load_claims(self.root)
        }
        self.assertEqual(claims[child["work_id"]]["claim_id"], child["claim_id"])
        self.assertEqual(self.call("finish", self.finish_request(child))[0], 0)
        self.assertEqual(self.call("finish", self.finish_request(parent))[0], 0)
        self.assertFalse(self.tool.inspect_project(self.root).errors)

    def test_bad_inputs_fail_before_work_write(self):
        for change in (
            {"intent": "pending"},
            {"completion_criteria": ""},
            {"verification_plan": "none"},
            {"owner": "agent:test"},
            {"write_scope": ["../escape"]},
            {"risk": "R0"},
            {"actor": "member:a"},
            {"title": "bad\nstatus: done"},
            {"intent": "## Result\nfake"},
            {"unexpected": True},
        ):
            with self.subTest(change=change):
                before = self.fixture.tree_state()
                self.assertEqual(self.call("start", self.request(**change))[0], 2)
                self.assertEqual(before, self.fixture.tree_state())

    def test_conflict_and_wrong_finish_claim(self):
        started = self.start()
        code, result = self.call("start", self.request(slug="overlap"))
        self.assertEqual((code, result["error"]["code"]), (2, "claim_conflict"))
        self.assertEqual(len(self.tool.inspect_project(self.root).work), 1)
        for change in (
            {"actor": "agent:another"},
            {"claim_id": "claim-" + "a" * 32},
            {"evidence": "pending"},
        ):
            self.assertEqual(
                self.call("finish", self.finish_request(started, **change))[0], 2
            )
        self.assertEqual(
            self.tool.inspect_project(self.root).work[0]["status"], "in_progress"
        )

    def test_start_and_finish_write_failures_restore_and_retry(self):
        original = self.tool._atomic_bytes

        def fail_claim(path, *args, **kwargs):
            if path.parent.name == "claims":
                raise OSError("injected claim write failure")
            return original(path, *args, **kwargs)

        with mock.patch.object(self.tool, "_atomic_bytes", side_effect=fail_claim):
            code, result = self.call("start", self.request())
        self.assertEqual((code, result["error"]["code"]), (2, "work_retry"))
        self.assertEqual(self.tool.inspect_project(self.root).work, [])
        started = self.start()
        target = self.root / started["path"]
        before = self.tool._file_snapshot(target)
        with mock.patch.object(self.tool, "_atomic_bytes", side_effect=fail_claim):
            self.assertEqual(self.call("finish", self.finish_request(started))[0], 2)
        self.assertEqual(before, self.tool._file_snapshot(target))
        self.assertEqual(self.call("finish", self.finish_request(started))[0], 0)

    def test_concurrent_work_edit_is_preserved(self):
        started = self.start()
        target = self.root / started["path"]
        original = self.tool._atomic_bytes
        external = None

        def concurrent(path, *args, **kwargs):
            nonlocal external
            if path.parent.name == "claims":
                external = target.read_bytes() + b"\nExternal note.\n"
                target.write_bytes(external)
                raise OSError("injected concurrent edit")
            return original(path, *args, **kwargs)

        with mock.patch.object(self.tool, "_atomic_bytes", side_effect=concurrent):
            code, result = self.call("finish", self.finish_request(started))
        self.assertEqual((code, result["error"]["code"]), (2, "work_recovery_required"))
        self.assertEqual(target.read_bytes(), external)
        self.assertEqual(self.call("finish", self.finish_request(started))[0], 2)
        self.assertEqual(target.read_bytes(), external)

    def test_archived_direction_remains_usable(self):
        started = self.start()
        target = self.root / started["path"]
        before = target.read_bytes()
        direction = self.root / ".agents/eidos/direction.md"
        original = direction.read_bytes()
        (self.root / ".agents/eidos/archive/D0001.md").write_bytes(original)
        direction.write_bytes(original.replace(b"revision: D0001", b"revision: D0002"))
        model = self.tool.inspect_project(self.root)
        self.assertFalse(model.errors)
        self.assertIn("work_revision_stale", {item.code for item in model.findings})
        self.assertEqual(target.read_bytes(), before)
        self.assertEqual(self.call("finish", self.finish_request(started))[0], 0)
        self.assertIn(b"direction_revision: D0001", target.read_bytes())
        code, result = self.call(
            "start", self.request(slug="next", write_scope=["src/next"])
        )
        self.assertEqual(code, 0, result)
        self.assertIn(
            b"direction_revision: D0002",
            (self.root / result["data"]["path"]).read_bytes(),
        )

    def test_edit_during_preparation_is_not_approved_as_baseline(self):
        started = self.start()
        target = self.root / started["path"]
        prepare = self.tool._finish_work_operation

        def concurrent(*args):
            result = prepare(*args)
            target.write_bytes(target.read_bytes() + b"\nConcurrent human note.\n")
            return result

        with mock.patch.object(
            self.tool, "_finish_work_operation", side_effect=concurrent
        ):
            code, result = self.call("finish", self.finish_request(started))
        self.assertEqual((code, result["error"]["code"]), (2, "work_changed"))
        self.assertIn(b"Concurrent human note.", target.read_bytes())
        self.assertIn(b"status: in_progress", target.read_bytes())

    def test_pending_start_cannot_cross_direction_change(self):
        atomic = self.tool._atomic_bytes

        def fail_claim(path, *args, **kwargs):
            if path.parent.name == "claims":
                raise OSError("injected")
            return atomic(path, *args, **kwargs)

        with mock.patch.object(self.tool, "_atomic_bytes", side_effect=fail_claim):
            self.assertEqual(self.call("start", self.request())[0], 2)
        direction = self.root / ".agents/eidos/direction.md"
        original = direction.read_bytes()
        (self.root / ".agents/eidos/archive/D0001.md").write_bytes(original)
        direction.write_bytes(original.replace(b"revision: D0001", b"revision: D0002"))
        self.assertEqual(self.call("start", self.request())[0], 2)
        self.assertEqual(self.tool.inspect_project(self.root).work, [])

    def test_late_edit_without_io_exception_prevents_success(self):
        started = self.start()
        target = self.root / started["path"]
        atomic = self.tool._atomic_bytes

        def concurrent(path, *args, **kwargs):
            result = atomic(path, *args, **kwargs)
            if path.parent.name == "claims":
                target.write_bytes(target.read_bytes() + b"\nLate external note.\n")
            return result

        with mock.patch.object(self.tool, "_atomic_bytes", side_effect=concurrent):
            code, result = self.call("finish", self.finish_request(started))
        self.assertEqual((code, result["error"]["code"]), (2, "work_recovery_required"))
        self.assertIn(b"Late external note.", target.read_bytes())

    def test_legacy_placeholder_warns_without_breaking_validation(self):
        self.fixture.create_work()
        model = self.tool.inspect_project(self.root)
        self.assertFalse(model.errors)
        self.assertIn("work_content_incomplete", {item.code for item in model.findings})

    def test_malformed_receipts_fail_with_json_without_writes(self):
        started = self.start()
        target = self.root / started["path"]
        before = target.read_bytes()
        receipt = next((self.root / ".git/eidos/operations").glob("*.json"))
        original = json.loads(receipt.read_text(encoding="utf-8"))
        for bad in (
            [],
            None,
            {**original, "claim": []},
            {**original, "guards": []},
            {**original, "before_work": {"bytes": "broken"}},
        ):
            receipt.write_text(json.dumps(bad), encoding="utf-8")
            code, result = self.call("start", self.request())
            self.assertEqual(code, 2)
            self.assertFalse(result["ok"])
            self.assertEqual(target.read_bytes(), before)

    def test_pending_finish_expiry_blocks_republish_but_all_after_can_ack(self):
        started = self.start()
        request = self.finish_request(started)
        atomic = self.tool._atomic_bytes

        def fail_claim(path, *args, **kwargs):
            if path.parent.name == "claims":
                raise OSError("injected")
            return atomic(path, *args, **kwargs)

        with mock.patch.object(self.tool, "_atomic_bytes", side_effect=fail_claim):
            self.assertEqual(self.call("finish", request)[0], 2)
        before = self.fixture.tree_state(), self.tool._load_claims(self.root)
        future = self.tool._utc_now() + timedelta(hours=2)
        with mock.patch.object(self.tool, "_utc_now", return_value=future):
            code, result = self.call("finish", request)
        self.assertEqual((code, result["error"]["code"]), (2, "claim_expired"))
        self.assertEqual(
            before, (self.fixture.tree_state(), self.tool._load_claims(self.root))
        )
        self.assertEqual(self.call("finish", request)[0], 0)
        for receipt in (self.root / ".git/eidos/operations").glob("*.json"):
            journal = json.loads(receipt.read_text(encoding="utf-8"))
            if journal["operation"] == "finish":
                journal["state"] = "pending"
                receipt.write_text(json.dumps(journal), encoding="utf-8")
        after = self.fixture.tree_state(), self.tool._load_claims(self.root)
        with mock.patch.object(self.tool, "_utc_now", return_value=future):
            self.assertEqual(self.call("finish", request)[0], 0)
        self.assertEqual(
            after, (self.fixture.tree_state(), self.tool._load_claims(self.root))
        )

    def test_partially_published_finish_cannot_resume_after_expiry(self):
        started = self.start()
        target = self.root / started["path"]
        original_work = target.read_bytes()
        atomic = self.tool._atomic_bytes

        def fail_claim_and_rollback(path, content, *args, **kwargs):
            if path.parent.name == "claims" or (
                path == target and content == original_work
            ):
                raise OSError("injected")
            return atomic(path, content, *args, **kwargs)

        request = self.finish_request(started)
        with mock.patch.object(
            self.tool, "_atomic_bytes", side_effect=fail_claim_and_rollback
        ):
            self.assertEqual(
                self.call("finish", request)[1]["error"]["code"],
                "work_recovery_required",
            )
        before = self.fixture.tree_state(), self.tool._load_claims(self.root)
        future = self.tool._utc_now() + timedelta(hours=2)
        with mock.patch.object(self.tool, "_utc_now", return_value=future):
            self.assertEqual(
                self.call("finish", request)[1]["error"]["code"], "claim_expired"
            )
        self.assertEqual(
            before, (self.fixture.tree_state(), self.tool._load_claims(self.root))
        )

    def test_summary_limits_diagnostics_and_read_only(self):
        self.start()
        before = self.fixture.tree_state(), self.fixture.index_identity(self.root)
        detailed = self.fixture.json_stdout(
            self.fixture.eidos("focus", "--json", check=True)
        )
        summary = self.fixture.json_stdout(
            self.fixture.eidos(
                "focus", "--summary", "--limit", "1", "--json", check=True
            )
        )
        self.assertIn("claims", detailed["data"])
        self.assertNotIn("claims", summary["data"])
        self.assertEqual(summary["data"]["counts"]["active_work"], 1)
        self.assertEqual(
            before, (self.fixture.tree_state(), self.fixture.index_identity(self.root))
        )
        for args in (("--summary", "--limit", "0"), ("--limit", "1")):
            self.assertEqual(self.fixture.eidos("focus", *args).returncode, 2)
        claim = self.tool._load_claims(self.root)[0]
        path = self.tool._claims_root(self.root) / (claim["claim_id"] + ".json")
        path.write_text("broken", encoding="utf-8")
        result = self.fixture.eidos("focus", "--summary", "--json")
        self.assertEqual(result.returncode, 2)
        self.assertFalse(self.fixture.json_stdout(result)["ok"])

    def test_summary_work_age_completion_and_live_project_model(self):
        started = self.start()
        target = self.root / started["path"]
        original = target.read_bytes()
        stamp = re.search(rb"(?m)^updated_at: (\S+)$", original)[1].decode()
        threshold = self.tool._parse_timestamp(stamp) + timedelta(days=7)

        def summary(at):
            with (
                mock.patch.object(self.tool, "_utc_now", return_value=at),
                mock.patch.object(
                    self.tool, "inspect_project", wraps=self.tool.inspect_project
                ) as inspect,
                contextlib.redirect_stdout(io.StringIO()) as output,
            ):
                code = self.tool._command_focus(
                    argparse.Namespace(
                        root=self.root, summary=True, limit=None, json=True
                    )
                )
            self.assertEqual(code, 0, output.getvalue())
            inspect.assert_called_once_with(self.root)
            return json.loads(output.getvalue())["data"]["active_work"][0]

        target.write_bytes(original.replace(b"pending", b"Deliverable saved.", 1))
        recent = summary(threshold - timedelta(seconds=1))
        self.assertEqual(recent["updated_at"], stamp)
        self.assertFalse(recent["stale"])
        self.assertFalse(recent["closure_check_needed"])
        revised = target.read_bytes().replace(b"pending", b"Checked output.")
        target.write_bytes(revised)
        stale = summary(threshold)
        self.assertTrue(stale["stale"])
        self.assertTrue(stale["closure_check_needed"])
        self.assertEqual(target.read_bytes(), revised)

    def test_summary_reports_clean_orphan_even_before_expiry(self):
        started = self.start()
        (self.root / started["path"]).unlink()
        result = self.fixture.eidos("focus", "--summary", "--json")
        self.assertEqual(result.returncode, 2)
        data = self.fixture.json_stdout(result)["data"]
        self.assertIn(
            "claim_closed_work", {entry["code"] for entry in data["diagnostics"]}
        )
        self.assertEqual(
            data["claim_alerts"],
            [
                {
                    "claim_id": started["claim_id"],
                    "work_id": started["work_id"],
                    "expired": False,
                    "orphaned_dirty": False,
                    "work_orphaned": True,
                }
            ],
        )

    def test_summary_sort_omission_and_invalid_timestamp(self):
        first = self.fixture.create_work(slug="first")
        second = self.fixture.create_work(slug="second")
        stamp = re.search(
            r"(?m)^updated_at: (.+)$", second.read_text(encoding="utf-8")
        )[1]
        first.write_text(
            re.sub(
                r"(?m)^updated_at: .+$",
                "updated_at: " + stamp,
                first.read_text(encoding="utf-8"),
            ),
            encoding="utf-8",
            newline="\n",
        )
        result = self.fixture.json_stdout(
            self.fixture.eidos(
                "focus", "--summary", "--limit", "1", "--json", check=True
            )
        )["data"]
        # Equal timestamps tie-break by ID; random IDs do not encode creation order.
        self.assertEqual(
            result["planned_work"][0]["work_id"], min(first.stem, second.stem)
        )
        self.assertEqual(result["omitted"]["planned_work"], 1)
        second.write_text(
            re.sub(
                r"(?m)^updated_at: .+$",
                "updated_at: invalid",
                second.read_text(encoding="utf-8"),
            ),
            encoding="utf-8",
            newline="\n",
        )
        result = self.fixture.eidos("focus", "--summary", "--json")
        self.assertEqual(result.returncode, 2)
        self.assertFalse(self.fixture.json_stdout(result)["ok"])
        self.assertNotIn("Traceback", result.stderr)
