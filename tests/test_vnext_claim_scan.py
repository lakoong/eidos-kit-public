from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import test_vnext_eidos_v3 as fixtures


ROOT = Path(__file__).resolve().parents[1]
CURRENT = ROOT / "kits/eidos/v3/template/.agents/tools/eidos.py"
PRIOR = ROOT / "tests/fixtures/claim-scan-prior/eidos-3.5.0.py.txt"


class ClaimScanTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.EidosV3Test()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.root = self.fixture.root
        (self.root / "tracked.txt").write_text("original\n", encoding="utf-8")
        self.fixture.git("add", "tracked.txt")
        self.fixture.git("commit", "-m", "tracked fixture")
        self.base = self.fixture.git("rev-parse", "HEAD").stdout.strip()
        self.claims_root = self.root / ".git/eidos/claims"
        self.claims_root.mkdir(parents=True)
        self.current = self.load(CURRENT, "current")
        self.prior = self.load(PRIOR, "prior")

    def load(self, path, suffix):
        name = f"claim_scan_{suffix}_{id(self)}"
        loader = importlib.machinery.SourceFileLoader(name, str(path))
        spec = importlib.util.spec_from_loader(name, loader)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        self.addCleanup(sys.modules.pop, name, None)
        loader.exec_module(module)
        return module

    def claim(self, number, base=None, *, status="released"):
        identifier = f"claim-{number:032x}"
        worktree = "worktree-" + "a" * 32
        value = {
            "schema_version": 1,
            "claim_id": identifier,
            "work_id": "W-20260101-01-fixture",
            "actor_id": "agent:fixture",
            "worktree_id": worktree,
            "worktree_root_ref": "git-common:" + worktree,
            "paths": [f"src/fixture-{number}"],
            "base_commit": base or self.base,
            "acquired_at": "2026-01-01T00:00:00Z",
            "heartbeat_at": "2026-01-01T00:00:00Z",
            "expires_at": "2026-01-01T01:00:00Z",
            "status": status,
            "history": [],
        }
        if status == "released":
            value["released_at"] = "2026-01-01T00:01:00Z"
        path = self.claims_root / f"{identifier}.json"
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def assert_prior_result(self):
        expected = self.prior._scan_claims(self.root)
        actual = self.current._scan_claims(self.root)
        self.assertEqual(expected, actual)
        return actual

    def test_repeated_claim_bases_use_one_git_process_per_scan(self):
        self.fixture.git("commit", "--allow-empty", "-m", "second base")
        second = self.fixture.git("rev-parse", "HEAD").stdout.strip()
        for number in range(40):
            self.claim(
                number,
                self.base if number % 2 else second,
                status="active" if number % 3 else "released",
            )
        before = self.fixture.index_identity(self.root)
        with mock.patch.object(
            self.current.subprocess, "run", wraps=subprocess.run
        ) as calls:
            actual = self.current._scan_claims(self.root)
        git_checks = [
            call for call in calls.call_args_list if "cat-file" in call.args[0]
        ]
        self.assertEqual(len(git_checks), 1)
        self.assertEqual(self.prior._scan_claims(self.root), actual)
        self.assertEqual(len(actual[0]), 40)
        self.assertEqual(actual[1], [])
        self.assertEqual(before, self.fixture.index_identity(self.root))

    def test_empty_or_invalid_claims_do_not_start_object_checks(self):
        with mock.patch.object(
            self.current.subprocess, "run", wraps=subprocess.run
        ) as calls:
            self.assertEqual(self.current._scan_claims(self.root), ([], []))
        self.assertFalse(any("cat-file" in c.args[0] for c in calls.call_args_list))
        for number, base in enumerate(
            ("--batch-all-objects", "a" * 39, "a" * 40 + "\n")
        ):
            self.claim(number, base)
        with mock.patch.object(
            self.current.subprocess, "run", wraps=subprocess.run
        ) as calls:
            actual = self.current._scan_claims(self.root)
        self.assertFalse(any("cat-file" in c.args[0] for c in calls.call_args_list))
        self.assertEqual(actual, self.prior._scan_claims(self.root))

    def test_mixed_findings_keep_prior_file_order_and_messages(self):
        self.claim(1, "0" * 40)
        self.claim(2).write_text("{broken", encoding="utf-8")
        self.claim(3, self.base, status="active")
        self.claim(4, "a" * 41)
        self.claim(5, "--help")
        claims, findings = self.assert_prior_result()
        self.assertEqual(len(claims), 1)
        self.assertEqual(
            [row["code"] for row in findings],
            [
                "claim_base_commit",
                "claim_invalid_json",
                "claim_base_commit",
                "claim_schema",
            ],
        )

    def test_commit_tag_blob_tree_and_missing_match_prior(self):
        self.fixture.git("tag", "-a", "commit-tag", "-m", "tag", self.base)
        tag = self.fixture.git("rev-parse", "commit-tag").stdout.strip()
        tree = self.fixture.git("rev-parse", "HEAD^{tree}").stdout.strip()
        blob = self.fixture.git("rev-parse", "HEAD:tracked.txt").stdout.strip()
        for number, base in enumerate((self.base, tag, tree, blob, "0" * 40)):
            self.claim(number, base)
        claims, findings = self.assert_prior_result()
        self.assertEqual([row["base_commit"] for row in claims], [self.base, tag])
        self.assertEqual(len(findings), 3)

    def test_each_scan_rechecks_newly_available_object(self):
        tree = self.fixture.git("rev-parse", "HEAD^{tree}").stdout.strip()
        content = f"tree {tree}\nauthor Test <test@example.invalid> 1 +0000\ncommitter Test <test@example.invalid> 1 +0000\n\nnew object\n"
        path = self.root / "commit-input.txt"
        path.write_text(content, encoding="utf-8", newline="\n")
        oid = self.fixture.git("hash-object", "-t", "commit", str(path)).stdout.strip()
        self.claim(1, oid)
        self.assertEqual(len(self.assert_prior_result()[1]), 1)
        self.fixture.git("hash-object", "-w", "-t", "commit", str(path))
        self.assertEqual(len(self.assert_prior_result()[0]), 1)

    def test_replace_refs_are_observed_again_on_next_scan(self):
        self.fixture.git("tag", "-a", "commit-tag", "-m", "tag", self.base)
        self.fixture.git("tag", "-a", "blob-tag", "-m", "tag", "HEAD:tracked.txt")
        original = self.fixture.git("rev-parse", "commit-tag").stdout.strip()
        replacement = self.fixture.git("rev-parse", "blob-tag").stdout.strip()
        self.claim(1, original)
        self.assertEqual(len(self.assert_prior_result()[0]), 1)
        self.fixture.git("replace", original, replacement)
        self.assertEqual(len(self.assert_prior_result()[1]), 1)

    def test_scan_preserves_dirty_staged_files_and_index(self):
        self.claim(1)
        (self.root / "tracked.txt").write_text("staged\n", encoding="utf-8")
        self.fixture.git("add", "tracked.txt")
        (self.root / "tracked.txt").write_text("unstaged\n", encoding="utf-8")
        before = (
            self.fixture.tree_state(),
            self.fixture.index_identity(self.root),
            self.fixture.git("ls-files", "--stage").stdout,
            self.fixture.git("rev-parse", "HEAD").stdout,
            self.fixture.git("show-ref").stdout,
        )
        self.assert_prior_result()
        after = (
            self.fixture.tree_state(),
            self.fixture.index_identity(self.root),
            self.fixture.git("ls-files", "--stage").stdout,
            self.fixture.git("rev-parse", "HEAD").stdout,
            self.fixture.git("show-ref").stdout,
        )
        self.assertEqual(before, after)

    def test_invalid_batch_responses_require_individual_git_verification(self):
        self.claim(1)
        self.claim(2)
        self.claim(3, "0" * 40)
        expected = self.prior._scan_claims(self.root)
        original = self.current._run_git_result
        cases = (
            (128, ""),
            (0, ""),
            (0, f"{self.base} commit\n"),
            (0, f"{self.base} blob\n{'0' * 40}^{{commit}} missing\n"),
            (0, f"{'a' * 41} commit\n{'0' * 40}^{{commit}} missing\n"),
            (0, f"{self.base} commit\n{'b' * 40}^{{commit}} missing\n"),
            (0, f"{self.base} commit\n{'0' * 40}^{{commit}} missing\nextra\n"),
        )
        for code, stdout in cases:
            with self.subTest(code=code, stdout=stdout):
                individual = []

                def damaged(root, *arguments, **kwargs):
                    if arguments[:1] == ("cat-file",):
                        if arguments[1].startswith("--batch-check"):
                            return subprocess.CompletedProcess([], code, stdout, "")
                        individual.append(arguments[-1])
                    return original(root, *arguments, **kwargs)

                with mock.patch.object(
                    self.current, "_run_git_result", side_effect=damaged
                ):
                    self.assertEqual(self.current._scan_claims(self.root), expected)
                self.assertEqual(
                    individual, [f"{self.base}^{{commit}}", f"{'0' * 40}^{{commit}}"]
                )

    def test_unavailable_git_is_not_reported_as_missing_commit(self):
        self.claim(1)
        self.claim(2, "0" * 40)
        original = subprocess.run

        def unavailable(command, *args, **kwargs):
            if "cat-file" in command:
                raise FileNotFoundError("synthetic Git failure")
            return original(command, *args, **kwargs)

        with mock.patch.object(subprocess, "run", side_effect=unavailable):
            claims, findings = self.assert_prior_result()
        self.assertEqual(claims, [])
        self.assertEqual([row["code"] for row in findings], ["git_unavailable"] * 2)

    def test_shallow_history_keeps_existing_object_semantics(self):
        self.fixture.git("commit", "--allow-empty", "-m", "shallow tip")
        tip = self.fixture.git("rev-parse", "HEAD").stdout.strip()
        shallow = self.root.parent / "shallow"
        self.fixture.git("clone", "--depth=1", self.root.as_uri(), str(shallow))
        claims_root = shallow / ".git/eidos/claims"
        claims_root.mkdir(parents=True)
        for number, base in enumerate((tip, self.base)):
            source = self.claim(number, base)
            (claims_root / source.name).write_bytes(source.read_bytes())
        before = self.fixture.index_identity(shallow)
        expected = self.prior._scan_claims(shallow)
        self.assertEqual(self.current._scan_claims(shallow), expected)
        self.assertEqual((len(expected[0]), len(expected[1])), (1, 1))
        self.assertEqual(before, self.fixture.index_identity(shallow))


if __name__ == "__main__":
    unittest.main()
