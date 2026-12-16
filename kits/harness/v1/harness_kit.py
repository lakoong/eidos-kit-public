#!/usr/bin/env python3
"""Install, upgrade, and inspect the portable Harness Kit v1."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import types
from dataclasses import dataclass
from pathlib import Path
from typing import Any


KIT_VERSION = "1.12.0"
TRUSTED_PRIOR_RELEASES = frozenset(
    {
        "1.0.0",
        "1.1.0",
        "1.2.0",
        "1.3.0",
        "1.4.0",
        "1.4.1",
        "1.5.0",
        "1.6.0",
        "1.7.0",
        "1.8.0",
        "1.8.1",
        "1.9.0",
        "1.9.1",
        "1.9.2",
        "1.10.0",
        "1.11.0",
        "1.11.1",
    }
)
MANIFEST_PATH = Path(".agents/harness/kit-manifest.json")
PROJECT_RE = re.compile(r"^project:[a-z0-9]+(?:-[a-z0-9]+)*$")
USER_OWNED = {
    "AGENTS.md",
    "FAILURE_LOG.md",
    ".agents/context.json",
    ".agents/routing.md",
    ".agents/eidos/direction.md",
    ".agents/eidos/identity.json",
}
MIGRATION_EXTENSION_ROOTS = (
    ".agents/eidos/archive",
    ".agents/eidos/work",
    ".agents/failures",
    ".agents/routes",
    ".agents/rubrics",
)
MAX_MIGRATION_EXTENSION_FILES = 2048
MAX_MIGRATION_EXTENSION_BYTES = 32 * 1024 * 1024
MISPLACED_ROOT_CACHES = {
    ".mypy_cache": ".cache/mypy",
    ".pytest_cache": ".cache/pytest",
    ".ruff_cache": ".cache/ruff",
}
LAYOUT_SCAFFOLD = {
    "_docs/README.md": """# Project documentation

Keep only the small, maintained document set a newcomer needs to understand the project's purpose,
current structure, behavior, use, operations, and known limits. Put detailed build specifications,
future-state designs, ADRs, research plans, and delivery roadmaps under `_blueprint/`.
""",
    "_blueprint/README.md": """# Project blueprints

Keep detailed specifications used to design or build the project here: future-state architecture,
implementation plans, ADRs, research designs, acceptance plans, and historical blueprint editions.
Blueprints describe intended work and do not prove current implementation.
""",
    "_note/README.md": """# Working notes

Keep exploratory notes, planning drafts, and working discussion notes here. Notes are
not execution authority; promote confirmed conclusions to `_docs/`, `_blueprint/`, or Eidos Work.
""",
    "_reference/README.md": """# References

Keep curated external source metadata and sanitized reference summaries here with provenance. Do not
copy restricted originals, credentials, personal data, or unapproved raw material.
""",
    "_evidence/README.md": """# Evidence

Keep retained verification and acceptance results here, bound to the relevant source, artifact,
environment, command, and revision. Regenerable caches do not belong here.
""",
    "_meta/README.md": """# Repository metadata

Keep repository-maintenance metadata here. Product runtime code must not consume this directory as
configuration or state; use `config/` for versioned runtime and test inputs.
""",
}
REQUIREMENTS_RELEASE_PATHS = frozenset(
    {
        ".agents/harness/requirements.md",
        ".agents/harness/requirements.example.json",
        ".agents/tools/requirements.py",
    }
)
QUALITY_RELEASE_PATHS = frozenset(
    {".agents/harness/quality.md"}
    | {f".agents/harness/quality/{name}.md" for name in ("code", "ui", "writing")}
    | {
        f"{adapter}/skills/project-{name}-quality/SKILL.md"
        for adapter in (".agents", ".claude")
        for name in ("code", "ui", "writing")
    }
)
HARNESS_RELEASE_PATHS = (
    REQUIREMENTS_RELEASE_PATHS
    | QUALITY_RELEASE_PATHS
    | frozenset(
        {
            ".agents/tools/layout.py",
            "CLAUDE.md",
            ".agents/harness/contract.md",
            ".agents/harness/repository-layout.md",
            ".agents/failures/_template.md",
            ".agents/routes/_template.md",
            ".agents/rubrics/common-change.md",
            ".agents/rubrics/public-contract.md",
            ".agents/rubrics/artifact-or-model.md",
            ".agents/rubrics/release-or-external.md",
            ".agents/skills/project-harness/SKILL.md",
            ".agents/tools/harness.py",
            ".agents/workflows/change.md",
            ".agents/workflows/verification.md",
            ".claude/skills/project-harness/SKILL.md",
        }
    )
)


class HarnessKitError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class FileSnapshot:
    existed: bool
    data: bytes | None
    mode: int | None
    identity: tuple[int, int, int] | None = None


def _root() -> Path:
    return Path(__file__).resolve().parent


def _template_root() -> Path:
    return _root() / "template"


def _release_descriptor(version: str) -> dict[str, Any]:
    path = _root() / "release-manifests" / f"{version}.json"
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise HarnessKitError(
            "upgrade_path", f"Trusted release descriptor is unavailable: {version}"
        ) from exc
    if (
        not isinstance(value, dict)
        or value.get("kit_version") != version
        or value.get("schema_version") != 1
        or not isinstance(value.get("files"), dict)
        or set(value["files"]) != _release_paths(version)
        or any(
            not isinstance(digest, str) or re.fullmatch(r"[a-f0-9]{64}", digest) is None
            for digest in value["files"].values()
        )
        or not isinstance(value.get("eidos"), dict)
        or not isinstance(value["eidos"].get("kit_version"), str)
        or not isinstance(value["eidos"].get("files"), dict)
        or any(
            not isinstance(relative, str)
            or not isinstance(digest, str)
            or re.fullmatch(r"[a-f0-9]{64}", digest) is None
            for relative, digest in value["eidos"].get("files", {}).items()
        )
    ):
        raise HarnessKitError("upgrade_path", f"Invalid release descriptor: {version}")
    return value


def _release_paths(version: str) -> frozenset[str]:
    paths = HARNESS_RELEASE_PATHS
    release = tuple(int(part) for part in version.split("."))
    if release < (1, 10, 0):
        paths = paths - QUALITY_RELEASE_PATHS
    if release < (1, 8, 0):
        paths = paths - {".agents/tools/layout.py"}
    if version in {"1.0.0", "1.1.0", "1.2.0", "1.3.0", "1.4.0", "1.4.1", "1.5.0"}:
        return (
            paths
            - REQUIREMENTS_RELEASE_PATHS
            - {".agents/harness/repository-layout.md"}
        )
    if version == "1.6.0":
        return paths - REQUIREMENTS_RELEASE_PATHS
    return paths


def _release_hashes(version: str) -> dict[str, str]:
    descriptor = _release_descriptor(version)
    return descriptor["files"]


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json_bytes(value: Any) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")


def _is_reparse(path: Path) -> bool:
    if path.is_symlink():
        return True
    is_junction = getattr(path, "is_junction", None)
    if is_junction is not None:
        try:
            if is_junction():
                return True
        except OSError:
            return True
    try:
        attributes = getattr(path.stat(follow_symlinks=False), "st_file_attributes", 0)
    except OSError:
        return False
    return bool(attributes & 0x400)


def _safe_target(root: Path, relative: str, label: str) -> Path:
    raw = relative.replace("\\", "/")
    candidate = Path(raw)
    if (
        not raw.strip()
        or candidate.is_absolute()
        or any(part in {"", ".", ".."} for part in candidate.parts)
    ):
        raise HarnessKitError("path_invalid", f"Unsafe {label}: {relative}")
    current = root
    for part in candidate.parts:
        current /= part
        if (current.exists() or current.is_symlink()) and _is_reparse(current):
            raise HarnessKitError(
                "path_reparse", f"{label} traverses a reparse point: {current}"
            )
    resolved = (root / candidate).resolve()
    try:
        resolved.relative_to(root.resolve())
    except ValueError as exc:
        raise HarnessKitError(
            "path_escape", f"{label} escapes the repository."
        ) from exc
    return root / candidate


def _git(root: Path, *arguments: str) -> str:
    environment = os.environ.copy()
    environment["GIT_OPTIONAL_LOCKS"] = "0"
    result = subprocess.run(
        ["git", "-C", str(root), *arguments],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=environment,
        check=False,
    )
    if result.returncode != 0:
        raise HarnessKitError(
            "not_git_repository",
            result.stderr.strip() or "Target is not a Git repository.",
        )
    return result.stdout.strip()


def _check_root(raw: Path) -> Path:
    absolute = Path(os.path.abspath(raw))
    for component in (absolute, *absolute.parents):
        if (component.exists() or component.is_symlink()) and _is_reparse(component):
            raise HarnessKitError(
                "root_reparse", f"--root traverses a reparse point: {component}"
            )
    root = absolute.resolve()
    if not root.is_dir():
        raise HarnessKitError("root_missing", f"Target root does not exist: {root}")
    top = Path(_git(root, "rev-parse", "--show-toplevel")).resolve()
    if top != root:
        raise HarnessKitError("root_not_toplevel", "--root must be the Git top level.")
    _safe_target(root, ".agents", ".agents")
    _safe_target(root, ".claude", ".claude")
    return root


def _template_files() -> list[Path]:
    return sorted(
        (
            path
            for path in _template_root().rglob("*")
            if path.is_file()
            and "__pycache__" not in path.parts
            and path.suffix not in {".pyc", ".pyo"}
        ),
        key=lambda item: item.relative_to(_template_root()).as_posix(),
    )


def _render_harness(
    project_id: str,
    project_name: str,
    eidos: bool,
    eidos_tool_sha256: str | None = None,
) -> dict[str, bytes]:
    if eidos:
        if (
            not isinstance(eidos_tool_sha256, str)
            or re.fullmatch(r"[a-f0-9]{64}", eidos_tool_sha256) is None
        ):
            raise HarnessKitError(
                "eidos_render", "The trusted Eidos tool digest is invalid."
            )
    else:
        eidos_tool_sha256 = "0" * 64
    rendered: dict[str, bytes] = {}
    for source in _template_files():
        relative = source.relative_to(_template_root()).as_posix()
        text = source.read_text(encoding="utf-8")
        if relative == ".agents/context.json":
            context = json.loads(text)
            context["project"] = {"id": project_id, "name": project_name}
            rendered[relative] = _json_bytes(context)
            continue
        text = text.replace("project:example", project_id).replace(
            "Example Project", project_name
        )
        text = text.replace("{{EIDOS_ENABLED}}", "true" if eidos else "false")
        text = text.replace("{{EIDOS_TOOL_SHA256}}", eidos_tool_sha256)
        rendered[relative] = text.encode("utf-8")
    return rendered


def _load_eidos_module():
    source = _root().parents[1] / "eidos" / "v3" / "eidos_kit.py"
    if not source.is_file() or _is_reparse(source):
        raise HarnessKitError(
            "eidos_source", "Trusted Eidos v3 manager is unavailable."
        )
    name = f"_harness_eidos_{os.getpid()}_{id(source)}"
    module = types.ModuleType(name)
    module.__file__ = str(source)
    sys.modules[name] = module
    try:
        code = compile(source.read_bytes(), str(source), "exec")
        exec(code, module.__dict__)
    except Exception as exc:
        raise HarnessKitError(
            "eidos_source", "Cannot load trusted Eidos v3 manager."
        ) from exc
    return module


def _combined_render(
    project_id: str, project_name: str, eidos: bool
) -> dict[str, bytes]:
    eidos_files: dict[str, bytes] = {}
    eidos_version: str | None = None
    eidos_digest: str | None = None
    eidos_tool_sha256: str | None = None
    if eidos:
        module = _load_eidos_module()
        try:
            eidos_files = module.render_installation(project_id, project_name)
        except Exception as exc:
            raise HarnessKitError("eidos_render", str(exc)) from exc
        eidos_manifest_path = ".agents/eidos/kit-manifest.json"
        eidos_manifest = json.loads(eidos_files[eidos_manifest_path].decode("utf-8"))
        eidos_tool_path = ".agents/tools/eidos.py"
        eidos_tool_record = eidos_manifest.get("files", {}).get(eidos_tool_path)
        if (
            not isinstance(eidos_tool_record, dict)
            or eidos_tool_record.get("ownership") != "kit"
            or eidos_tool_record.get("sha256")
            != _sha(eidos_files.get(eidos_tool_path, b""))
        ):
            raise HarnessKitError(
                "eidos_render", "Rendered Eidos tool trust binding is invalid."
            )
        eidos_tool_sha256 = eidos_tool_record["sha256"]
    rendered = _render_harness(project_id, project_name, eidos, eidos_tool_sha256)
    if eidos:
        overlap = set(rendered) & set(eidos_files)
        allowed = {".agents/context.json"}
        if overlap - allowed:
            raise HarnessKitError(
                "composition_collision",
                f"Harness and Eidos templates overlap: {sorted(overlap - allowed)[0]}",
            )
        eidos_context = json.loads(eidos_files[".agents/context.json"].decode("utf-8"))
        eidos_context["harness"] = {
            "version": 1,
            "eidos_enabled": True,
            "routing_path": ".agents/routing.md",
            "failure_root": ".agents/failures",
        }
        eidos_files[".agents/context.json"] = _json_bytes(eidos_context)
        eidos_manifest["files"][".agents/context.json"]["sha256"] = _sha(
            eidos_files[".agents/context.json"]
        )
        eidos_files[eidos_manifest_path] = _json_bytes(eidos_manifest)
        eidos_version = str(eidos_manifest["kit_version"])
        eidos_digest = _sha(eidos_files[eidos_manifest_path])
        rendered.update(eidos_files)
    else:
        context = json.loads(rendered[".agents/context.json"].decode("utf-8"))
        context["harness"] = {
            "version": 1,
            "eidos_enabled": False,
            "routing_path": ".agents/routing.md",
            "failure_root": ".agents/failures",
        }
        rendered[".agents/context.json"] = _json_bytes(context)
    manifest = {
        "schema_version": 1,
        "kit_version": KIT_VERSION,
        "project_id": project_id,
        "project_name": project_name,
        "eidos": {
            "enabled": eidos,
            "kit_version": eidos_version,
            "manifest_sha256": eidos_digest,
        },
        "files": {
            relative: {
                "sha256": _sha(data),
                "mode": "100644",
                "ownership": "project" if relative in USER_OWNED else "kit",
            }
            for relative, data in sorted(rendered.items())
        },
    }
    rendered[MANIFEST_PATH.as_posix()] = _json_bytes(manifest)
    return rendered


def _snapshot(path: Path) -> FileSnapshot:
    try:
        state = path.stat(follow_symlinks=False)
    except FileNotFoundError:
        return FileSnapshot(False, None, None)
    if not stat.S_ISREG(state.st_mode) or _is_reparse(path):
        raise HarnessKitError("target_type", f"Unsafe target: {path}")
    return FileSnapshot(
        True,
        path.read_bytes(),
        stat.S_IMODE(state.st_mode),
        (state.st_dev, state.st_ino, state.st_mtime_ns),
    )


def _publish(
    path: Path, data: bytes | None, expected: FileSnapshot, on_created=None
) -> None:
    """Publish a complete file exclusively, or remove an owned file on rollback."""

    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".{path.name}.", dir=path.parent) as raw:
        temporary = Path(raw) / "next"
        if data is not None:
            temporary.write_bytes(data)
            temporary.chmod(expected.mode if expected.mode is not None else 0o644)
            if expected.existed:
                # Both publication and recovery need exclusive linking on this volume.
                # Test it before displacing the only copy of the original.
                try:
                    os.link(temporary, Path(raw) / "probe")
                except OSError as exc:
                    raise HarnessKitError(
                        "link_unavailable", f"Cannot publish safely at {path}"
                    ) from exc
            staged = _snapshot(temporary)
        if expected.existed:
            backup = path.parent / f"{Path(raw).name}.previous"
            try:
                os.rename(path, backup)
            except FileNotFoundError as exc:
                raise HarnessKitError(
                    "concurrent_modification", f"Target disappeared: {path}"
                ) from exc
        try:
            if expected.existed:
                actual = _snapshot(backup)
                if actual != expected:
                    raise HarnessKitError(
                        "concurrent_modification",
                        f"Target changed during upgrade: {path}",
                    )
            if data is not None:
                try:
                    os.link(temporary, path)
                except FileExistsError as exc:
                    raise HarnessKitError(
                        "concurrent_modification"
                        if expected.existed
                        else "target_exists",
                        f"Refusing to overwrite: {path}",
                    ) from exc
                if on_created is not None:
                    on_created(staged)
        except Exception:
            if expected.existed:
                try:
                    os.link(backup, path, follow_symlinks=False)
                except OSError as exc:
                    # Never discard the displaced bytes if someone recreated the target.
                    raise HarnessKitError(
                        "recovery_required", f"Inspect {path} and {backup}"
                    ) from exc
                backup.unlink()
            raise
        if expected.existed:
            backup.unlink()


def _replace(path: Path, data: bytes, expected: FileSnapshot, on_created=None) -> None:
    if not expected.existed:
        raise HarnessKitError(
            "replace_contract", "Replacement requires an existing file."
        )
    _publish(path, data, expected, on_created)


def _write_exclusive(path: Path, data: bytes, on_created=None) -> None:
    _publish(path, data, FileSnapshot(False, None, None), on_created)


def _atomic_write_set(
    root: Path,
    writes: dict[str, bytes],
    *,
    require_absent: bool = False,
    initial: dict[str, FileSnapshot] | None = None,
    migration_guards: dict[str, FileSnapshot] | None = None,
) -> None:
    expected = dict(initial or {})
    published: dict[str, FileSnapshot] = {}
    missing_dirs: set[Path] = set()
    created_dirs: dict[Path, os.stat_result] = {}
    for relative in writes:
        target = _safe_target(root, relative, f"target {relative}")
        current = _snapshot(target)
        if require_absent and current.existed:
            raise HarnessKitError("target_exists", f"Refusing to overwrite: {relative}")
        expected.setdefault(relative, current)
        parent = target.parent
        while parent != root and not parent.exists():
            missing_dirs.add(parent)
            parent = parent.parent

    def verify_inputs() -> None:
        for name, snapshot in expected.items():
            target = _safe_target(root, name, f"managed file {name}")
            if _snapshot(target) != published.get(name, snapshot):
                raise HarnessKitError(
                    "concurrent_modification",
                    f"Managed file changed during upgrade: {name}",
                )

        if migration_guards is not None:
            current = _migration_validation_files(root, expected)
            if current != migration_guards:
                delta = sorted(
                    name
                    for name in current.keys() | migration_guards.keys()
                    if current.get(name) != migration_guards.get(name)
                )
                raise HarnessKitError(
                    "concurrent_modification",
                    f"Project control extensions changed: {delta[0]}",
                )

    try:
        verify_inputs()
        for directory in sorted(missing_dirs, key=lambda item: len(item.parts)):
            _safe_target(root, directory.relative_to(root).as_posix(), "installation")
            try:
                directory.mkdir()
            except FileExistsError:
                continue
            created_dirs[directory] = directory.stat(follow_symlinks=False)
        for relative, data in writes.items():
            target = _safe_target(root, relative, f"target {relative}")
            before = expected[relative]

            def remember(snapshot: FileSnapshot, name=relative) -> None:
                published[name] = snapshot

            if before.existed:
                _replace(target, data, before, remember)
            else:
                _write_exclusive(target, data, remember)
        verify_inputs()
    except Exception as exc:
        conflicts: list[str] = []
        for relative, owned in reversed(published.items()):
            try:
                target = _safe_target(root, relative, f"rollback {relative}")
                if _snapshot(target) != owned:
                    conflicts.append(relative)
                    continue
                _publish(target, expected[relative].data, owned)
            except (OSError, HarnessKitError):
                conflicts.append(relative)
        for directory, identity in reversed(created_dirs.items()):
            try:
                _safe_target(root, directory.relative_to(root).as_posix(), "rollback")
                if os.path.samestat(identity, directory.stat(follow_symlinks=False)):
                    directory.rmdir()
            except (OSError, HarnessKitError):
                pass
        if conflicts:
            raise HarnessKitError(
                "recovery_required",
                f"Concurrent changes preserved. Inspect: {', '.join(conflicts)}",
            ) from exc
        raise


def _load_manifest(root: Path) -> dict[str, Any]:
    path = _safe_target(root, MANIFEST_PATH.as_posix(), "Harness manifest")
    if not path.is_file():
        raise HarnessKitError("manifest_missing", "Harness Kit manifest is missing.")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise HarnessKitError(
            "manifest_invalid", "Harness manifest is invalid."
        ) from exc
    if (
        not isinstance(value, dict)
        or type(value.get("schema_version")) is not int
        or value.get("schema_version") != 1
        or not isinstance(value.get("files"), dict)
    ):
        raise HarnessKitError("manifest_invalid", "Harness manifest schema is invalid.")
    return value


def _validate_identity(project_id: str, project_name: str) -> tuple[str, str]:
    if not PROJECT_RE.fullmatch(project_id):
        raise HarnessKitError("project_id", "--project-id must use project:<kebab-id>.")
    project_name = project_name.strip()
    if not project_name or any(ord(character) < 32 for character in project_name):
        raise HarnessKitError("project_name", "--project-name is required.")
    return project_id, project_name


def _migration_validation_files(
    root: Path, managed: dict[str, FileSnapshot]
) -> dict[str, FileSnapshot]:
    """Read project controls for isolated validation. Never stage project code."""

    files: dict[str, FileSnapshot] = {}
    total_bytes = 0
    pending = [
        _safe_target(root, relative, "control root")
        for relative in MIGRATION_EXTENSION_ROOTS
    ]
    while pending:
        directory = pending.pop()
        if not os.path.lexists(directory):
            continue
        if _is_reparse(directory) or not directory.is_dir():
            relative = directory.relative_to(root).as_posix()
            raise HarnessKitError(
                "migration_extension", f"Unsafe migration extension: {relative}"
            )
        try:
            entries = sorted(os.scandir(directory), key=lambda entry: entry.name)
        except OSError as exc:
            raise HarnessKitError(
                "migration_extension",
                f"Cannot inspect migration extension: {directory}",
            ) from exc
        for entry in entries:
            path = Path(entry.path)
            relative = path.relative_to(root).as_posix()
            _safe_target(root, relative, f"migration extension {relative}")
            if entry.is_symlink() or _is_reparse(path):
                raise HarnessKitError(
                    "migration_extension", f"Unsafe migration extension: {relative}"
                )
            if entry.is_dir(follow_symlinks=False):
                if relative.startswith(".agents/failures/"):
                    subpath = relative.removeprefix(".agents/failures/")
                    if not subpath.startswith("_") and not re.fullmatch(
                        r"\d{4}", subpath
                    ):
                        raise HarnessKitError(
                            "failure_path", f"Unexpected Failure directory: {relative}"
                        )
                pending.append(path)
                continue
            if relative in managed:
                continue
            if path.suffix.casefold() != ".md" and not relative.startswith(
                ".agents/failures/"
            ):
                continue
            if not entry.is_file(follow_symlinks=False):
                raise HarnessKitError(
                    "migration_extension", f"Unsafe control file: {relative}"
                )
            total_bytes += path.stat().st_size
            if (
                len(files) >= MAX_MIGRATION_EXTENSION_FILES
                or total_bytes > MAX_MIGRATION_EXTENSION_BYTES
            ):
                raise HarnessKitError(
                    "migration_extension", "Migration control extensions exceed bounds."
                )
            snapshot = _snapshot(path)
            if not snapshot.existed:
                raise HarnessKitError(
                    "concurrent_modification", f"Missing control file: {relative}"
                )
            files[relative] = snapshot
            if relative.startswith(".agents/failures/") and path.name.startswith("F-"):
                _include_enforcement_links(root, managed, files, snapshot)
    return files


def _include_enforcement_links(
    root: Path,
    managed: dict[str, FileSnapshot],
    files: dict[str, FileSnapshot],
    failure: FileSnapshot,
) -> None:
    # Harness checks the existence of these links. Empty placeholders prove
    # presence in the isolated candidate without copying or importing code.
    try:
        header = (failure.data or b"").decode("utf-8").splitlines()
    except UnicodeDecodeError as exc:
        raise HarnessKitError(
            "migration_extension", "Failure files must be UTF-8."
        ) from exc
    for line in header[1:]:
        if line.strip() == "---":
            break
        key, _, value = line.partition(":")
        if key.strip() != "enforced_by":
            continue
        for item in value.split(","):
            name = item.strip().replace("\\", "/")
            if not name or name in managed or name in files:
                continue
            if any(
                part.casefold() in {"", ".", "..", ".git"} or ":" in part
                for part in name.split("/")
            ):
                raise HarnessKitError("migration_extension", "Unsafe enforcement path.")
            target = _safe_target(root, name, "enforcement link")
            if not target.is_file():
                continue
            if len(files) >= MAX_MIGRATION_EXTENSION_FILES:
                raise HarnessKitError(
                    "migration_extension", "Too many enforcement links."
                )
            state = target.stat(follow_symlinks=False)
            files[name] = FileSnapshot(
                True,
                None,
                stat.S_IMODE(state.st_mode),
                (state.st_dev, state.st_ino, state.st_mtime_ns),
            )
        break


def _check_eidos_enabled(data: bytes, enabled: bool) -> None:
    try:
        context = json.loads(data)
        if context["harness"]["eidos_enabled"] is enabled:
            return
    except (KeyError, TypeError, UnicodeError, json.JSONDecodeError):
        pass
    raise HarnessKitError(
        "context_invalid", "Harness and context disagree on Eidos enablement."
    )


def _semantic_validate(
    writes: dict[str, bytes],
    eidos_enabled: bool,
    *,
    migration_files: dict[str, FileSnapshot] | None = None,
) -> None:
    """Validate the complete candidate tree before touching the target repository."""

    with tempfile.TemporaryDirectory() as raw:
        root = Path(raw) / "candidate"
        root.mkdir()
        # Never let a caller's Git environment redirect the temporary init to the target.
        environment = {
            k: v
            for k, v in os.environ.items()
            if k
            not in {
                "GIT_DIR",
                "GIT_WORK_TREE",
                "GIT_COMMON_DIR",
                "GIT_INDEX_FILE",
                "GIT_OBJECT_DIRECTORY",
            }
        }
        initialized = subprocess.run(
            ["git", "-C", str(root), "init", "--quiet"],
            capture_output=True,
            check=False,
            env=environment,
        )
        if initialized.returncode != 0:
            raise HarnessKitError(
                "candidate_git", "Cannot initialize validation repository."
            )
        candidate_files = {
            relative: snapshot.data or b""
            for relative, snapshot in (migration_files or {}).items()
        }
        candidate_files.update(writes)
        for relative, data in candidate_files.items():
            target = _safe_target(root, relative, f"candidate {relative}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        _check_eidos_enabled(writes[".agents/context.json"], eidos_enabled)
        tool = root / ".agents/tools/harness.py"
        findings = _validator_findings(root, tool)
        if findings:
            raise HarnessKitError(
                "candidate_invalid",
                f"Candidate validation failed: {findings[0]['code']} {findings[0]['message']}",
            )


def _command_install(args: argparse.Namespace) -> int:
    root = _check_root(args.root)
    project_id, project_name = _validate_identity(args.project_id, args.project_name)
    if (root / MANIFEST_PATH).exists():
        raise HarnessKitError("managed_target", "Harness Kit is already installed.")
    writes = _combined_render(project_id, project_name, not args.without_eidos)
    managed_count = len(writes) - 1
    layout_mode = getattr(args, "layout", "auto")
    empty_project = all(item.name == ".git" for item in root.iterdir())
    if layout_mode == "standard" or (layout_mode == "auto" and empty_project):
        try:
            writes.update(_layout_scaffold(root))
        except (OSError, ValueError) as exc:
            raise HarnessKitError("layout_invalid", str(exc)) from exc
    collisions = [relative for relative in writes if (root / relative).exists()]
    if collisions:
        raise HarnessKitError(
            "target_exists", f"Install would overwrite: {sorted(collisions)[0]}"
        )
    initial = {name: FileSnapshot(False, None, None) for name in writes}
    extensions = _migration_validation_files(root, initial)
    _semantic_validate(writes, not args.without_eidos, migration_files=extensions)
    _atomic_write_set(
        root, writes, require_absent=True, initial=initial, migration_guards=extensions
    )
    print(f"Installed Harness Kit {KIT_VERSION} ({managed_count} managed files).")
    return 0


def _layout_module():
    source = _template_root() / ".agents/tools/layout.py"
    if not source.is_file() or _is_reparse(source):
        raise HarnessKitError(
            "layout_source", "Trusted layout inspector is unavailable."
        )
    module = types.ModuleType("_harness_layout")
    exec(compile(source.read_bytes(), str(source), "exec"), module.__dict__)
    return module


def _layout_scaffold(root: Path) -> dict[str, bytes]:
    """Initialize only absent project-owned support files; never adopt or overwrite content."""
    module = _layout_module()
    policy = module.load_policy(root) or module.default_policy()
    candidates = {}
    for relative, content in LAYOUT_SCAFFOLD.items():
        role = next(
            role
            for role, folder in module.ROLES.items()
            if relative.startswith(folder + "/")
        )
        target = policy["roles"][role] + "/README.md"
        candidates[target] = content.encode("utf-8")
    candidates[module.POLICY] = _json_bytes(policy)
    cache = policy["roles"]["cache"]
    candidates[cache + "/.gitignore"] = b"*\n!.gitignore\n!.gitkeep\n"
    writes = {}
    for relative, data in candidates.items():
        target = _safe_target(root, relative, "layout scaffold")
        if not os.path.lexists(target):
            writes[relative] = data
        elif not target.is_file():
            raise HarnessKitError(
                "layout_collision", "Layout target is not a file: " + relative
            )
    return writes


def _command_layout(args: argparse.Namespace) -> int:
    root = _check_root(args.root)
    if args.apply and args.action != "init":
        raise HarnessKitError("layout_action", "Only layout init accepts --apply.")
    module = _layout_module()
    if args.action == "init":
        try:
            writes = _layout_scaffold(root)
        except (OSError, ValueError) as exc:
            raise HarnessKitError("layout_invalid", str(exc)) from exc
        if args.apply:
            _atomic_write_set(root, writes, require_absent=True)
        payload = {
            "ok": True,
            "applied": args.apply,
            "creates": sorted(writes),
            "project_owned": True,
            "overwrites": [],
        }
    else:
        payload = module.inspect(root)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload["ok"] else 2


def _adopted_migration_writes(
    root: Path,
    project_id: str,
    project_name: str,
    eidos: bool,
    initial: dict[str, FileSnapshot],
) -> dict[str, bytes]:
    """Render a migration while preserving only declared project-owned bytes."""

    writes = _combined_render(project_id, project_name, eidos)
    manifest_path = MANIFEST_PATH.as_posix()
    manifest = json.loads(writes[manifest_path].decode("utf-8"))
    eidos_manifest_path = ".agents/eidos/kit-manifest.json"
    initial.update(
        {name: _snapshot(_safe_target(root, name, "migration")) for name in writes}
    )
    if initial[manifest_path].existed:
        raise HarnessKitError("managed_target", "Harness Kit is already installed.")
    existing_eidos = False
    if eidos and os.path.lexists(root / eidos_manifest_path):
        _validate_adoptable_eidos_installation(
            root,
            json.loads(writes[eidos_manifest_path].decode("utf-8")),
            writes,
        )
        existing_eidos = True
    for relative, record in sorted(manifest["files"].items()):
        target = _safe_target(root, relative, f"migration target {relative}")
        if not os.path.lexists(target):
            continue
        if not target.is_file() or _is_reparse(target):
            raise HarnessKitError(
                "migration_collision", f"Migration target is unsafe: {relative}"
            )
        existing = target.read_bytes()
        if record["ownership"] == "project":
            writes[relative] = existing
        elif existing_eidos and relative == eidos_manifest_path:
            # Project-owned hashes legitimately describe an earlier snapshot. The
            # complete standalone installation was authenticated above; rebuild this
            # manifest after adopting the current project bytes.
            continue
        elif existing != writes[relative] or not _mode_is_regular_writable(target):
            raise HarnessKitError(
                "migration_collision",
                f"Existing kit-owned path is not the exact release byte: {relative}",
            )

    if eidos:
        eidos_manifest = json.loads(writes[eidos_manifest_path].decode("utf-8"))
        for relative, record in eidos_manifest["files"].items():
            if record["ownership"] == "project":
                record["sha256"] = _sha(writes[relative])
        writes[eidos_manifest_path] = _json_bytes(eidos_manifest)
        manifest["eidos"]["manifest_sha256"] = _sha(writes[eidos_manifest_path])

    for relative, record in manifest["files"].items():
        record["sha256"] = _sha(writes[relative])
    writes[manifest_path] = _json_bytes(manifest)
    return writes


def _validate_adoptable_eidos_installation(
    root: Path,
    trusted_manifest: dict[str, Any],
    trusted_writes: dict[str, bytes],
) -> None:
    """Authenticate an existing standalone Eidos v3 installation without executing it."""

    relative = ".agents/eidos/kit-manifest.json"
    target = _safe_target(root, relative, "existing Eidos manifest")
    if (
        not target.is_file()
        or _is_reparse(target)
        or not _mode_is_regular_writable(target)
    ):
        raise HarnessKitError(
            "eidos_migration_manifest", "Existing Eidos manifest is unsafe."
        )
    try:
        existing = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise HarnessKitError(
            "eidos_migration_manifest", "Existing Eidos manifest is invalid."
        ) from exc
    if (
        not isinstance(existing, dict)
        or set(existing) != set(trusted_manifest)
        or any(
            existing.get(key) != trusted_manifest.get(key)
            for key in ("schema_version", "kit_version", "project_id", "project_name")
        )
        or not isinstance(existing.get("files"), dict)
        or set(existing["files"]) != set(trusted_manifest["files"])
    ):
        raise HarnessKitError(
            "eidos_migration_manifest",
            "Existing Eidos manifest identity or file set is untrusted.",
        )
    for path, trusted_record in trusted_manifest["files"].items():
        record = existing["files"].get(path)
        if (
            not isinstance(record, dict)
            or set(record) != {"ownership", "sha256"}
            or record.get("ownership") != trusted_record.get("ownership")
            or re.fullmatch(r"[0-9a-f]{64}", str(record.get("sha256", ""))) is None
        ):
            raise HarnessKitError(
                "eidos_migration_manifest",
                f"Existing Eidos manifest record is untrusted: {path}",
            )
        installed = _safe_target(root, path, f"existing Eidos file {path}")
        if (
            not installed.is_file()
            or _is_reparse(installed)
            or not _mode_is_regular_writable(installed)
        ):
            raise HarnessKitError(
                "eidos_migration_manifest", f"Existing Eidos file is unsafe: {path}"
            )
        if trusted_record["ownership"] == "kit" and (
            record["sha256"] != trusted_record["sha256"]
            or installed.read_bytes() != trusted_writes[path]
        ):
            raise HarnessKitError(
                "eidos_migration_manifest",
                f"Existing Eidos kit file is not trusted: {path}",
            )


def _command_migrate(args: argparse.Namespace) -> int:
    root = _check_root(args.root)
    project_id, project_name = _validate_identity(args.project_id, args.project_name)
    if (root / MANIFEST_PATH).exists():
        raise HarnessKitError("managed_target", "Harness Kit is already installed.")
    initial: dict[str, FileSnapshot] = {}
    writes = _adopted_migration_writes(
        root, project_id, project_name, not args.without_eidos, initial
    )
    migration_files = _migration_validation_files(root, initial)
    _semantic_validate(
        writes,
        not args.without_eidos,
        migration_files=migration_files,
    )
    _atomic_write_set(root, writes, initial=initial, migration_guards=migration_files)
    print(f"Migrated Harness Kit {KIT_VERSION} ({len(writes) - 1} managed files).")
    return 0


def _trusted_expected(root: Path, manifest: dict[str, Any]) -> dict[str, bytes]:
    project_id = manifest.get("project_id")
    project_name = manifest.get("project_name")
    eidos = manifest.get("eidos")
    if (
        not isinstance(project_id, str)
        or not isinstance(project_name, str)
        or not isinstance(eidos, dict)
        or not isinstance(eidos.get("enabled"), bool)
    ):
        raise HarnessKitError("manifest_untrusted", "Manifest identity is invalid.")
    rendered = _combined_render(project_id, project_name, eidos["enabled"])
    installed_version = manifest.get("kit_version")
    prior_release = (
        _release_descriptor(str(installed_version))
        if isinstance(installed_version, str)
        and installed_version in TRUSTED_PRIOR_RELEASES
        and installed_version != KIT_VERSION
        else None
    )
    if eidos["enabled"]:
        relative = ".agents/eidos/kit-manifest.json"
        target_path = _safe_target(root, relative, "Eidos manifest")
        if not target_path.is_file():
            raise HarnessKitError("eidos_manifest", "Eidos manifest is missing.")
        try:
            target = json.loads(target_path.read_text(encoding="utf-8"))
            trusted = json.loads(rendered[relative].decode("utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise HarnessKitError(
                "eidos_manifest", "Eidos manifest is invalid."
            ) from exc
        prior_eidos_version = (
            prior_release["eidos"]["kit_version"] if prior_release is not None else None
        )
        current_eidos_version = trusted.get("kit_version")
        if not isinstance(target, dict) or not isinstance(
            target.get("kit_version"), str
        ):
            raise HarnessKitError("eidos_manifest", "Invalid Eidos version.")
        for field in ("schema_version", "project_id", "project_name"):
            if target.get(field) != trusted.get(field):
                raise HarnessKitError(
                    "eidos_manifest", f"Eidos manifest field changed: {field}"
                )
        if target.get("kit_version") not in {
            prior_eidos_version,
            current_eidos_version,
        }:
            raise HarnessKitError(
                "eidos_manifest", "Installed Eidos release is not trusted."
            )
        use_prior_eidos = (
            prior_release is not None
            and target.get("kit_version") == prior_eidos_version
        )
        target_files = target.get("files")
        trusted_files = trusted.get("files")
        if not isinstance(target_files, dict) or (
            prior_release is None and set(target_files) != set(trusted_files)
        ):
            raise HarnessKitError(
                "eidos_manifest", "Eidos manifest file set is invalid."
            )
        current_release = _release_descriptor(KIT_VERSION)
        use_current_release_eidos = (
            prior_release is not None
            and not use_prior_eidos
            and target.get("kit_version") == current_release["eidos"]["kit_version"]
        )
        release_eidos_hashes = (
            prior_release["eidos"]["files"]
            if use_prior_eidos
            else current_release["eidos"]["files"]
            if use_current_release_eidos
            else {}
        )
        for path, record in target_files.items():
            expected = trusted_files.get(path)
            if not isinstance(record, dict):
                raise HarnessKitError("eidos_manifest", f"Invalid Eidos record: {path}")
            expected_release_hash = release_eidos_hashes.get(path)
            actual_release_hash: str | None = None
            if (
                use_prior_eidos or use_current_release_eidos
            ) and expected_release_hash is not None:
                installed_path = _safe_target(
                    root, path, f"installed Eidos file {path}"
                )
                if not installed_path.is_file():
                    raise HarnessKitError(
                        "eidos_manifest", f"Installed Eidos file is missing: {path}"
                    )
                installed_data = installed_path.read_bytes()
                if _sha(installed_data) != record.get("sha256"):
                    raise HarnessKitError(
                        "eidos_manifest", f"Installed Eidos file changed: {path}"
                    )
                canonical_data = installed_data.replace(
                    project_id.encode("utf-8"), b"project:example"
                )
                actual_release_hash = _sha(canonical_data)
            if (
                not isinstance(expected, dict)
                or not isinstance(record, dict)
                or set(record) != {"ownership", "sha256"}
                or record.get("ownership") != expected["ownership"]
                or not isinstance(record.get("sha256"), str)
                or re.fullmatch(r"[a-f0-9]{64}", record["sha256"]) is None
                or (
                    expected["ownership"] == "kit"
                    and (
                        actual_release_hash != expected_release_hash
                        if use_prior_eidos or use_current_release_eidos
                        else record["sha256"] != expected["sha256"]
                    )
                )
            ):
                raise HarnessKitError(
                    "eidos_manifest", f"Eidos manifest record is invalid: {path}"
                )
        if (use_prior_eidos or use_current_release_eidos) and set(
            release_eidos_hashes
        ) != {
            path
            for path, record in target_files.items()
            if record.get("ownership") == "kit"
        }:
            raise HarnessKitError(
                "eidos_manifest", "Installed Eidos release file set is not trusted."
            )
    return rendered


def _mode_is_regular_writable(path: Path) -> bool:
    permissions = stat.S_IMODE(path.stat().st_mode)
    return bool(permissions & stat.S_IWUSR) and not bool(
        permissions & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    )


def _diff_rows(root: Path, manifest: dict[str, Any]) -> list[dict[str, Any]]:
    files = manifest["files"]
    if not isinstance(files, dict):
        raise HarnessKitError("manifest_invalid", "Manifest files must be an object.")
    rows: list[dict[str, Any]] = []
    for relative, record in sorted(files.items()):
        if not isinstance(relative, str) or not isinstance(record, dict):
            raise HarnessKitError(
                "manifest_invalid", "Manifest file record is invalid."
            )
        target = _safe_target(root, relative, f"manifest file {relative}")
        actual = _sha(target.read_bytes()) if target.is_file() else None
        permissions = stat.S_IMODE(target.stat().st_mode) if target.is_file() else None
        mode_ok = target.is_file() and _mode_is_regular_writable(target)
        expected = record.get("sha256")
        rows.append(
            {
                "path": relative,
                "ownership": record.get("ownership"),
                "status": "missing"
                if actual is None
                else "unchanged"
                if actual == expected and mode_ok and record.get("mode") == "100644"
                else "modified",
                "expected_sha256": expected,
                "actual_sha256": actual,
                "actual_permissions": oct(permissions)
                if permissions is not None
                else None,
            }
        )
    return rows


def _prepare_upgrade(root: Path):
    """Run the same trust, ownership and candidate checks for preview and apply."""
    manifest_name = MANIFEST_PATH.as_posix()
    initial = {manifest_name: _snapshot(_safe_target(root, manifest_name, "manifest"))}
    current = _load_manifest(root)
    expected_writes = _validate_manifest_trust(root, current)
    expected_manifest = json.loads(expected_writes[manifest_name])
    old_files = current["files"]
    for relative, record in expected_manifest["files"].items():
        target = _safe_target(root, relative, f"managed file {relative}")
        snapshot = initial[relative] = _snapshot(target)
        old = old_files.get(relative)
        if old is not None and (
            not snapshot.existed
            or (
                old["ownership"] == "kit"
                and (
                    _sha(snapshot.data or b"") != old["sha256"]
                    or not _mode_is_regular_writable(target)
                )
            )
        ):
            raise HarnessKitError(
                "local_modification",
                f"Refusing to overwrite modified managed path: {relative}",
            )
        if old is None and record["ownership"] == "kit" and snapshot.existed:
            raise HarnessKitError(
                "target_exists", f"Refusing to overwrite new managed path: {relative}"
            )
        if record["ownership"] == "project" and snapshot.data is not None:
            expected_writes[relative] = snapshot.data
            record["sha256"] = _sha(snapshot.data)

    enabled = expected_manifest["eidos"]["enabled"]
    if enabled:
        eidos_manifest_path = ".agents/eidos/kit-manifest.json"
        eidos_manifest = json.loads(expected_writes[eidos_manifest_path])
        for relative, record in eidos_manifest["files"].items():
            if record["ownership"] == "project":
                record["sha256"] = _sha(expected_writes[relative])
        expected_writes[eidos_manifest_path] = _json_bytes(eidos_manifest)
        digest = _sha(expected_writes[eidos_manifest_path])
        expected_manifest["eidos"]["manifest_sha256"] = digest
        expected_manifest["files"][eidos_manifest_path]["sha256"] = digest
    expected_writes[manifest_name] = _json_bytes(expected_manifest)

    extensions = _migration_validation_files(root, initial)
    _semantic_validate(expected_writes, enabled, migration_files=extensions)
    writes = {
        name: data
        for name, data in expected_writes.items()
        if data != initial[name].data
    }
    return current, initial, extensions, writes


def _command_upgrade(args: argparse.Namespace) -> int:
    if getattr(args, "plan", False):
        return _command_plan(args)
    if getattr(args, "json", False):
        raise HarnessKitError(
            "plan_required", "Use upgrade --plan --json for a preview."
        )
    root = _check_root(args.root)
    _, initial, extensions, writes = _prepare_upgrade(root)
    _atomic_write_set(root, writes, initial=initial, migration_guards=extensions)
    print(f"Harness Kit is at {KIT_VERSION}.")
    return 0


def _release_notes(versions: dict[str, dict[str, str]]) -> list[dict[str, str]]:
    """Read only the distribution's changelog, never a file from the target."""
    path = _root().parents[2] / "CHANGELOG.md"
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise HarnessKitError(
            "notes_missing", "Check the complete kit download (CHANGELOG.md)."
        ) from exc
    headings = re.split(r"^## (Harness|Eidos) (\d+\.\d+\.\d+)\s*$", text, flags=re.M)
    notes = {}
    for product, version, body in zip(headings[1::3], headings[2::3], headings[3::3]):
        notes[product, version] = body.strip()

    def number(value: str) -> tuple[int, ...]:
        return tuple(map(int, value.split(".")))

    applicable = []
    for product, pair in versions.items():
        old, new = pair["installed"], pair["target"]
        previous = (
            TRUSTED_PRIOR_RELEASES
            if product == "Harness"
            else _load_eidos_module().TRUSTED_PRIOR_RELEASES
        )
        for version in sorted({*previous, new}, key=number):
            if number(old) < number(version) <= number(new):
                summary = notes.get((product, version))
                if not summary:
                    raise HarnessKitError(
                        "notes_missing",
                        f"Missing CHANGELOG.md entry for {product} {version}.",
                    )
                applicable.append(
                    {"product": product, "version": version, "summary": summary}
                )
    return applicable


def _upgrade_plan(root: Path) -> dict[str, Any]:
    harness = _safe_target(root, MANIFEST_PATH.as_posix(), "Harness manifest")
    eidos_path = ".agents/eidos/kit-manifest.json"
    eidos = _safe_target(root, eidos_path, "Eidos manifest")
    versions = {}
    if harness.exists():
        current, initial, _, writes = _prepare_upgrade(root)
        enabled = current["eidos"]["enabled"]
        if enabled != eidos.is_file() or (eidos.exists() and not eidos.is_file()):
            raise HarnessKitError(
                "mixed_installation", "Check the Harness and Eidos manifests together."
            )
        mode = "composite" if enabled else "harness_only"
        manager = "kits/harness/v1/harness_kit.py"
        versions["Harness"] = {
            "installed": current["kit_version"],
            "target": KIT_VERSION,
        }
        if enabled:
            versions["Eidos"] = {
                "installed": json.loads(initial[eidos_path].data)["kit_version"],
                "target": _release_descriptor(KIT_VERSION)["eidos"]["kit_version"],
            }
    elif eidos.is_file():
        module = _load_eidos_module()
        try:
            context, initial = module._upgrade_inputs(root)
            if (
                "eidos_enabled" in context.get("harness", {})
                or _safe_target(
                    root, ".agents/tools/harness.py", "Harness tool"
                ).exists()
            ):
                raise HarnessKitError(
                    "mixed_installation",
                    "Harness files found without a Harness manifest. Verify the installation before continuing.",
                )
            current, writes = module.prepare_v3_upgrade(root, context, initial)
        except module.KitError as exc:
            raise HarnessKitError(exc.code, str(exc)) from exc
        mode = "eidos_only"
        manager = "kits/eidos/v3/eidos_kit.py"
        versions["Eidos"] = {
            "installed": current["kit_version"],
            "target": module.KIT_VERSION,
        }
    else:
        collisions = sorted(
            name
            for name in _combined_render("project:example", "Example Project", True)
            if _safe_target(root, name, "installation path").exists()
        )
        if collisions:
            raise HarnessKitError(
                "unmanaged",
                f"설치 명세가 없습니다. 기존 파일을 보존하고 이관 조건을 확인하세요. 예: {collisions[0]}",
            )
        raise HarnessKitError(
            "not_installed", "설치된 키트가 없습니다. 신규 설치 안내를 확인하세요."
        )

    preserved = sorted(
        name for name in USER_OWNED if name in initial and initial[name].existed
    )
    customized = [
        name
        for name in preserved
        if _sha(initial[name].data) != current["files"].get(name, {}).get("sha256")
    ]
    notes = _release_notes(versions)
    review = []
    if writes:
        if "Harness" in versions:
            review.append(
                "AGENTS.md와 .agents/routing.md에서 기존 필수 규칙을 유지하고 중복된 검증 절차를 확인하세요."
            )
        if "Eidos" in versions:
            review.append(
                "기존 Direction과 참여자를 확인하고 새 세션에서 focus --summary --json으로 작업 이력을 확인하세요."
            )
        review.append(
            "적용 후 표시된 관리 도구로 doctor를 실행하고 kits/harness/v1/harness_kit.py upgrade --plan으로 다시 확인하세요."
        )
    return {
        "ok": True,
        "status": "ready" if notes else "refresh" if writes else "current",
        "mode": mode,
        "manager": manager,
        "project_id": current["project_id"],
        "versions": versions,
        "changes": notes,
        "add": sorted(p for p in writes if not initial[p].existed),
        "update": sorted(p for p in writes if initial[p].existed),
        "preserve": preserved,
        "modified_project_files": customized,
        "review": review,
    }


def _command_plan(args: argparse.Namespace) -> int:
    try:
        plan = _upgrade_plan(_check_root(args.root))
    except HarnessKitError as exc:
        plan = {
            "ok": False,
            "status": "blocked",
            "error": {"code": exc.code, "message": str(exc)},
        }
    except (OSError, ValueError, TypeError) as exc:
        plan = {
            "ok": False,
            "status": "blocked",
            "error": {"code": "invalid_input", "message": str(exc)},
        }
    if args.json:
        print(json.dumps(plan, ensure_ascii=False, indent=2))
    elif not plan["ok"]:
        print(f"적용 중단 [{plan['error']['code']}] {plan['error']['message']}")
        print("파일을 삭제하거나 해시를 바꾸지 말고 UPGRADE.md를 확인하세요.")
    else:
        label = {
            "ready": "업데이트 가능",
            "refresh": "같은 버전에서 파일 갱신",
            "current": "받은 키트와 일치",
        }
        print(
            f"{plan['project_id']} ({plan['mode']}) · {label[plan['status']]} · 미리보기"
        )
        for product, pair in plan["versions"].items():
            print(f"{product} {pair['installed']} -> {pair['target']}")
        for note in plan["changes"]:
            print(f"\n{note['product']} {note['version']}\n{note['summary']}")
        for key, title in (
            ("add", "추가"),
            ("update", "갱신"),
            ("preserve", "보존"),
            ("modified_project_files", "설치 기록과 다른 프로젝트 파일"),
        ):
            if plan[key]:
                print(f"\n{title}\n  " + "\n  ".join(plan[key]))
        if plan["review"]:
            print(f"\n관리 도구  {plan['manager']}")
            print("\n".join(plan["review"]))
    return 0 if plan["ok"] else 2


def _command_diff(args: argparse.Namespace) -> int:
    root = _check_root(args.root)
    manifest = _load_manifest(root)
    _validate_manifest_trust(root, manifest)
    rows = _diff_rows(root, manifest)
    changed = [
        row
        for row in rows
        if row["ownership"] == "kit" and row["status"] != "unchanged"
    ]
    payload = {
        "ok": not changed,
        "kit_version": manifest.get("kit_version"),
        "files": rows,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        for row in rows:
            print(f"{row['status']:9} {row['ownership']:7} {row['path']}")
    return 0 if not changed else 1


def _command_assess(args: argparse.Namespace) -> int:
    root = _check_root(args.root)
    managed = (root / MANIFEST_PATH).is_file()
    candidate = _combined_render("project:example", "Example Project", True)
    collisions = [relative for relative in candidate if (root / relative).exists()]
    payload = {
        "ok": True,
        "managed": managed,
        "installable": not managed and not collisions,
        "collisions": sorted(collisions),
        "provider_activity": "not_observed",
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def _validate_manifest_trust(root: Path, manifest: dict[str, Any]) -> dict[str, bytes]:
    expected = _trusted_expected(root, manifest)
    expected_manifest = json.loads(expected[MANIFEST_PATH.as_posix()].decode())
    current_files = manifest.get("files")
    installed_version = manifest.get("kit_version")
    version_is_current = installed_version == KIT_VERSION
    version_is_supported_prior = (
        isinstance(installed_version, str)
        and installed_version in TRUSTED_PRIOR_RELEASES
        and installed_version != KIT_VERSION
    )
    if not version_is_current and not version_is_supported_prior:
        raise HarnessKitError(
            "upgrade_path", f"Unsupported Harness Kit version: {installed_version}"
        )
    if set(manifest) != set(expected_manifest) or not isinstance(current_files, dict):
        raise HarnessKitError("manifest_untrusted", "Manifest shape is not trusted.")
    expected_files = expected_manifest["files"]
    if version_is_current and set(current_files) != set(expected_files):
        raise HarnessKitError("manifest_untrusted", "Manifest file set is not trusted.")
    if version_is_supported_prior and not set(current_files).issubset(expected_files):
        raise HarnessKitError(
            "upgrade_path", "This release cannot remove unmanaged prior kit paths."
        )
    prior_hashes = (
        _release_hashes(str(installed_version)) if version_is_supported_prior else {}
    )
    for field in (
        "schema_version",
        "project_id",
        "project_name",
    ):
        if manifest.get(field) != expected_manifest.get(field):
            raise HarnessKitError(
                "manifest_untrusted", f"Manifest field changed: {field}"
            )
    if version_is_current:
        current_eidos = manifest.get("eidos")
        expected_eidos = expected_manifest.get("eidos")
        if (
            not isinstance(current_eidos, dict)
            or not isinstance(expected_eidos, dict)
            or set(current_eidos) != {"enabled", "kit_version", "manifest_sha256"}
            or current_eidos.get("enabled") != expected_eidos.get("enabled")
            or current_eidos.get("kit_version") != expected_eidos.get("kit_version")
            or (
                current_eidos.get("enabled")
                and (
                    not isinstance(current_eidos.get("manifest_sha256"), str)
                    or re.fullmatch(r"[a-f0-9]{64}", current_eidos["manifest_sha256"])
                    is None
                )
            )
            or (
                not current_eidos.get("enabled")
                and current_eidos.get("manifest_sha256") is not None
            )
        ):
            raise HarnessKitError(
                "manifest_untrusted", "Manifest Eidos identity changed."
            )
        if current_eidos["enabled"]:
            installed_eidos_manifest = _safe_target(
                root, ".agents/eidos/kit-manifest.json", "installed Eidos manifest"
            )
            if (
                not installed_eidos_manifest.is_file()
                or _sha(installed_eidos_manifest.read_bytes())
                != current_eidos["manifest_sha256"]
            ):
                raise HarnessKitError(
                    "manifest_untrusted", "Manifest Eidos digest changed."
                )
    if version_is_supported_prior:
        eidos = manifest.get("eidos")
        if (
            not isinstance(eidos, dict)
            or eidos.get("enabled") != expected_manifest["eidos"]["enabled"]
        ):
            raise HarnessKitError(
                "manifest_untrusted", "Manifest Eidos identity changed."
            )
    for relative, current in current_files.items():
        trusted = expected_files.get(relative)
        if not isinstance(trusted, dict):
            raise HarnessKitError("manifest_untrusted", f"Unknown record: {relative}")
        if (
            not isinstance(current, dict)
            or set(current) != {"mode", "ownership", "sha256"}
            or current.get("ownership") != trusted["ownership"]
            or current.get("mode") != "100644"
            or not isinstance(current.get("sha256"), str)
            or re.fullmatch(r"[a-f0-9]{64}", current["sha256"]) is None
        ):
            raise HarnessKitError("manifest_untrusted", f"Invalid record: {relative}")
        if trusted["ownership"] == "kit":
            if relative == ".agents/eidos/kit-manifest.json" and (
                version_is_current or version_is_supported_prior
            ):
                trusted_hash = current["sha256"]
                target = _safe_target(root, relative, "installed Eidos manifest")
                if not target.is_file() or _sha(target.read_bytes()) != trusted_hash:
                    raise HarnessKitError(
                        "manifest_untrusted", "Installed Eidos manifest digest changed."
                    )
            elif (
                version_is_supported_prior
                and relative
                in _release_descriptor(str(installed_version))["eidos"]["files"]
            ):
                target = _safe_target(
                    root, relative, f"installed Eidos file {relative}"
                )
                trusted_hash = _sha(target.read_bytes()) if target.is_file() else None
            else:
                trusted_hash = prior_hashes.get(relative, trusted["sha256"])
            trusted_hashes = {trusted_hash}
            if version_is_supported_prior:
                trusted_hashes.add(trusted["sha256"])
                trusted_hashes.add(_release_hashes(KIT_VERSION).get(relative))
                if (
                    relative == ".agents/tools/harness.py"
                    and not manifest["eidos"]["enabled"]
                ):
                    # Without Eidos the same trusted tool is rendered with a zero binding.
                    installed = _safe_target(root, relative, "installed Harness tool")
                    if installed.is_file():
                        tool = installed.read_bytes()
                        digest = _release_descriptor(str(installed_version))["eidos"][
                            "files"
                        ][".agents/tools/eidos.py"]
                        bound = tool.replace(
                            b'EIDOS_TOOL_SHA256 = "' + b"0" * 64 + b'"',
                            f'EIDOS_TOOL_SHA256 = "{digest}"'.encode(),
                            1,
                        )
                        if _sha(bound) == trusted_hash:
                            trusted_hashes.add(_sha(tool))
            if current["sha256"] not in trusted_hashes:
                raise HarnessKitError(
                    "manifest_untrusted", f"Kit trust hash changed: {relative}"
                )
    return expected


def _trusted_tool(root: Path, manifest: dict[str, Any]) -> Path:
    expected = _validate_manifest_trust(root, manifest)
    tool_relative = ".agents/tools/harness.py"
    tool = _safe_target(root, tool_relative, "installed Harness tool")
    record = manifest["files"].get(tool_relative)
    if not record or not tool.is_file() or _sha(tool.read_bytes()) != record["sha256"]:
        raise HarnessKitError(
            "tool_untrusted", "Installed Harness tool is not trusted."
        )
    if (
        manifest["kit_version"] == KIT_VERSION
        and tool.read_bytes() != expected[tool_relative]
    ):
        raise HarnessKitError(
            "tool_untrusted", "Installed Harness tool is not trusted."
        )
    context = _safe_target(root, ".agents/context.json", "context")
    if not context.is_file():
        raise HarnessKitError("context_invalid", "Missing project context.")
    _check_eidos_enabled(context.read_bytes(), manifest["eidos"]["enabled"])
    return tool


def _validator_findings(root: Path, tool: Path) -> list[dict[str, str]]:
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            str(tool),
            "validate",
            "--root",
            str(root),
            "--json",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        payload = None
    if isinstance(payload, dict):
        errors = payload.get("findings")
        if (
            result.returncode == 0
            and payload.get("ok") is True
            and (tool.name != "harness.py" or errors == [])
        ):
            return []
        if isinstance(errors, list):
            findings = [
                {
                    "severity": str(item.get("severity", "error")),
                    "code": str(item.get("code", "project_invalid")),
                    "message": str(
                        item.get("message", f"{tool.name} validation failed.")
                    ),
                }
                for item in errors
                if isinstance(item, dict)
            ]
            if any(item["severity"] == "error" for item in findings):
                return findings
    return [
        {
            "severity": "error",
            "code": "eidos_invalid" if tool.name == "eidos.py" else "tool_output",
            "message": result.stderr.strip()
            or result.stdout.strip()
            or f"{tool.name} validation failed.",
        }
    ]


def _command_doctor(args: argparse.Namespace) -> int:
    findings: list[dict[str, str]] = []
    try:
        root = _check_root(args.root)
        manifest = _load_manifest(root)
        tool = _trusted_tool(root, manifest)
        rows = _diff_rows(root, manifest)
        for row in rows:
            if row["ownership"] == "kit" and row["status"] != "unchanged":
                findings.append(
                    {
                        "severity": "error",
                        "code": f"kit_{row['status']}",
                        "message": row["path"],
                    }
                )
        tools = [tool]
        if not findings and manifest["eidos"]["enabled"]:
            eidos_tool = _safe_target(
                root, ".agents/tools/eidos.py", "installed Eidos tool"
            )
            prior = _release_descriptor(manifest["kit_version"])
            current = _release_descriptor(KIT_VERSION)
            if not eidos_tool.is_file() or _sha(eidos_tool.read_bytes()) not in {
                prior["eidos"]["files"].get(".agents/tools/eidos.py"),
                current["eidos"]["files"].get(".agents/tools/eidos.py"),
            }:
                raise HarnessKitError(
                    "eidos_tool_untrusted", "Installed Eidos tool is not trusted."
                )
            # Starting with verified 1.9.1, even an empty Failure graph invokes
            # the manifest-bound Eidos validator. Retain the earlier fallback.
            if tuple(map(int, manifest["kit_version"].split("."))) < (1, 9, 1):
                tools.append(eidos_tool)
        for validator in tools:
            if not findings:
                findings.extend(_validator_findings(root, validator))
        for relative, expected in MISPLACED_ROOT_CACHES.items():
            target = _safe_target(root, relative, "root tool cache")
            if os.path.lexists(target):
                findings.append(
                    {
                        "severity": "warning",
                        "code": "misplaced_root_cache",
                        "message": f"{relative} should be generated under {expected}",
                    }
                )
        findings.extend(_layout_module().inspect(root)["findings"])
    except HarnessKitError as exc:
        findings.append({"severity": "error", "code": exc.code, "message": exc.message})
    payload = {
        "ok": not any(item["severity"] == "error" for item in findings),
        "findings": findings,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        for finding in findings:
            print(
                f"{finding['severity'].upper()} {finding['code']}: {finding['message']}"
            )
        print(
            "Harness Kit doctor: ok" if payload["ok"] else "Harness Kit doctor: failed"
        )
    return 0 if payload["ok"] else 2


def _add_root(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--root", type=Path, default=Path.cwd())


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Harness Kit v1 manager")
    commands = parser.add_subparsers(dest="command", required=True)
    install = commands.add_parser("install")
    _add_root(install)
    install.add_argument("--project-id", required=True)
    install.add_argument("--project-name", required=True)
    install.add_argument("--without-eidos", action="store_true")
    install.add_argument(
        "--layout",
        choices=["auto", "standard", "none"],
        default="auto",
        help="Scaffold support folders automatically only in an empty Git root.",
    )
    install.set_defaults(handler=_command_install)
    migrate = commands.add_parser("migrate")
    _add_root(migrate)
    migrate.add_argument("--project-id", required=True)
    migrate.add_argument("--project-name", required=True)
    migrate.add_argument("--without-eidos", action="store_true")
    migrate.set_defaults(handler=_command_migrate)
    upgrade = commands.add_parser("upgrade")
    _add_root(upgrade)
    upgrade.add_argument(
        "--plan",
        action="store_true",
        help="Preview a Harness or standalone Eidos upgrade without changing the project.",
    )
    upgrade.add_argument(
        "--json", action="store_true", help="Machine-readable preview. Requires --plan."
    )
    upgrade.set_defaults(handler=_command_upgrade)
    diff = commands.add_parser("diff")
    _add_root(diff)
    diff.add_argument("--json", action="store_true")
    diff.set_defaults(handler=_command_diff)
    doctor = commands.add_parser("doctor")
    _add_root(doctor)
    doctor.add_argument("--json", action="store_true")
    doctor.set_defaults(handler=_command_doctor)
    assess = commands.add_parser("assess")
    _add_root(assess)
    assess.set_defaults(handler=_command_assess)
    layout = commands.add_parser("layout")
    _add_root(layout)
    layout.add_argument("action", choices=["init", "check", "preview"])
    layout.add_argument(
        "--apply", action="store_true", help="Apply init's absent-file creation plan."
    )
    layout.set_defaults(handler=_command_layout)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        return int(args.handler(args))
    except HarnessKitError as exc:
        print(f"{exc.code}: {exc.message}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
