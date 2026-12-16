"""Exercise the member-facing entry point against the existing release fixtures."""

import hashlib
import json
import os
from pathlib import Path
import re
import unittest
from unittest import mock

import test_vnext_eidos_v3 as standalone
import test_vnext_harness_kit as harness


class UpgradePlanTests(unittest.TestCase):
    def setUp(self):
        self.repo = harness.HarnessKitTests()
        self.repo.setUp()
        self.addCleanup(self.repo.tearDown)
        self.root = self.repo.root

    def snapshot(self):
        return {
            p.relative_to(self.root): (
                p.stat().st_mode,
                p.stat().st_mtime_ns,
                hashlib.sha256(p.read_bytes()).digest(),
            )
            for p in self.root.rglob("*")
            if p.is_file()
        }

    def plan(self, *, blocked=False):
        self.repo.git("add", "-A")
        before = self.snapshot()
        with mock.patch.dict(os.environ, GIT_OPTIONAL_LOCKS="1"):
            result = self.repo.manager("upgrade", "--plan", "--json")
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(
            result.returncode, 2 if blocked else 0, result.stdout + result.stderr
        )
        data = json.loads(result.stdout)
        self.assertEqual(data["ok"], not blocked, data)
        if blocked:
            self.assertEqual(data["status"], "blocked")
            self.assertNotIn("manager", data)
        return data

    def test_clean_diff_can_still_need_upgrade_and_plan_matches_writer(self):
        self.repo.install()
        self.repo.restore_harness_1_11("1.11.1")
        self.repo.create_work()
        path = self.root / "AGENTS.md"
        path.write_bytes(path.read_bytes() + b"\nKeep our controls.\n")
        self.assertTrue(json.loads(self.repo.manager("diff", "--json").stdout)["ok"])
        plan = self.plan()
        self.assertEqual((plan["mode"], plan["status"]), ("composite", "ready"))
        self.assertEqual(
            plan["versions"],
            {
                "Harness": {"installed": "1.11.1", "target": "1.12.0"},
                "Eidos": {"installed": "3.5.1", "target": "3.6.0"},
            },
        )
        self.assertEqual([n["version"] for n in plan["changes"]], ["1.12.0", "3.6.0"])
        self.assertIn("AGENTS.md", plan["modified_project_files"])
        self.assertIn(".agents/eidos/identity.json", plan["preserve"])
        self.assertTrue(plan["review"])
        self.assertFalse(plan["add"])
        before = self.repo.tree_state()
        result = self.repo.manager("upgrade")
        self.assertEqual(result.returncode, 0, result.stderr)
        after = self.repo.tree_state()
        self.assertEqual(
            plan["update"], sorted(p for p in after if before.get(p) != after[p])
        )
        again = self.plan()
        self.assertEqual(again["status"], "current")
        self.assertFalse(again["changes"] or again["update"] or again["add"])

    def test_multiple_versions_additions_and_conflict(self):
        self.repo.install_quality_prior_release("1.9.2")
        plan = self.plan()
        self.assertIn(".agents/harness/quality.md", plan["add"])
        self.assertEqual(
            [n["version"] for n in plan["changes"] if n["product"] == "Harness"],
            ["1.10.0", "1.11.0", "1.11.1", "1.12.0"],
        )
        (self.root / ".agents/harness/quality.md").write_text("local content")
        self.assertEqual(self.plan(blocked=True)["error"]["code"], "target_exists")

    def test_harness_only_and_drift(self):
        self.repo.install(without_eidos=True)
        path = self.root / "AGENTS.md"
        path.write_bytes(path.read_bytes() + b"\nProject-owned.\n")
        plan = self.plan()
        self.assertEqual(plan["mode"], "harness_only")
        self.assertEqual(set(plan["versions"]), {"Harness"})
        self.assertEqual(plan["status"], "refresh")
        self.assertEqual(plan["update"], [".agents/harness/kit-manifest.json"])
        tool = self.root / ".agents/tools/harness.py"
        tool.write_text("open('executed','w').close()")
        self.assertEqual(self.plan(blocked=True)["error"]["code"], "local_modification")
        self.assertFalse((self.root / "executed").exists())

    def test_standalone_uses_eidos_and_rejects_modified_tool(self):
        fixture = standalone.EidosV3Test()
        fixture.root = self.root
        fixture.install()
        fixture.restore_eidos_3_5("3.5.1")
        plan = self.plan()
        self.assertEqual(plan["mode"], "eidos_only")
        self.assertEqual(plan["manager"], "kits/eidos/v3/eidos_kit.py")
        self.assertEqual(set(plan["versions"]), {"Eidos"})
        self.assertEqual([n["version"] for n in plan["changes"]], ["3.6.0"])
        before = self.repo.tree_state()
        fixture.kit("upgrade", check=True)
        after = self.repo.tree_state()
        self.assertEqual(
            plan["update"], sorted(p for p in after if before.get(p) != after[p])
        )
        self.assertEqual(self.plan()["status"], "current")
        (self.root / ".agents/tools/eidos.py").write_text("raise Exception()")
        self.assertEqual(self.plan(blocked=True)["error"]["code"], "local_modification")

    def test_standalone_plan_and_writer_refuse_invalid_context_like_doctor(self):
        fixture = standalone.EidosV3Test()
        fixture.root = self.root
        fixture.install()
        path = self.root / ".agents/context.json"
        valid = path.read_bytes()
        for section, key, code in (
            (None, "schema_version", "context_version"),
            ("project", "id", "project_id"),
            ("project", "name", "project_name"),
            ("eidos", "version", "eidos_version"),
        ):
            with self.subTest(code=code):
                context = json.loads(valid)
                if section is None:
                    context[key] = 1
                elif section == "project":
                    del context[section][key]
                else:
                    context[section][key] = "3"
                path.write_text(json.dumps(context), encoding="utf-8")
                self.assertEqual(self.plan(blocked=True)["error"]["code"], code)
                before = self.snapshot()
                self.assertIn(code, fixture.kit("upgrade").stderr)
                self.assertIn(code, fixture.kit("doctor", "--json").stdout)
                self.assertEqual(before, self.snapshot())

    def test_no_manifest_or_partial_composite_never_selects_a_writer(self):
        self.assertEqual(self.plan(blocked=True)["error"]["code"], "not_installed")
        self.repo.install()
        (self.root / ".agents/harness/kit-manifest.json").unlink()
        self.assertEqual(self.plan(blocked=True)["error"]["code"], "mixed_installation")
        (self.root / ".agents/eidos/kit-manifest.json").unlink()
        self.assertEqual(self.plan(blocked=True)["error"]["code"], "unmanaged")

    def test_json_alone_cannot_apply_and_invalid_manifest_fails_closed(self):
        self.repo.install()
        self.repo.restore_harness_1_11("1.11.1")
        before = self.snapshot()
        self.assertNotEqual(self.repo.manager("upgrade", "--json").returncode, 0)
        self.assertEqual(self.snapshot(), before)
        (self.root / ".agents/eidos/kit-manifest.json").write_text("[]")
        self.assertEqual(self.plan(blocked=True)["error"]["code"], "eidos_manifest")

    def test_changelog_covers_all_distributed_releases_once(self):
        root = Path(__file__).resolve().parents[1]
        text = (root / "CHANGELOG.md").read_text(encoding="utf-8")
        entries = re.findall(r"^## (Harness|Eidos) ([0-9.]+)\s*\n- \S", text, re.M)
        expected = [
            (product, path.stem)
            for product, folder in (("Harness", "harness/v1"), ("Eidos", "eidos/v3"))
            for path in (root / "kits" / folder / "release-manifests").glob("*.json")
        ]
        self.assertCountEqual(entries, expected)
