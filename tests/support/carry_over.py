"""Bring your own files from last week's repository into this week's fresh clone.

Run inside a fresh clone of the new week:

    python tests/support/carry_over.py --from ../previous-week-clone

Your files are read from the last commit of the previous clone (not from its
working tree). Course-owned files keep this week's versions, caches and
credentials are never copied, and nothing is committed or pushed for you. Copied
files that a .gitignore would hide, such as a fixture's ignored input, are staged.
Everything is checked before anything changes: a refusal changes no file.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

if __package__:
    from . import ownership_lib as lib
else:  # Run as tests/support/carry_over.py beside ownership_lib.py.
    sys.dont_write_bytecode = True  # Leave no __pycache__ in either clone.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import ownership_lib as lib

REGULAR_MODES = {"100644": 0o644, "100755": 0o755}
LISTED_EXCLUSIONS = 20


class Refusal(Exception):
    """Carry-over cannot proceed; nothing has been changed."""


@dataclass(frozen=True)
class Entry:
    mode: str
    kind: str
    oid: str


@dataclass
class Plan:
    source: Path
    target: Path
    source_week: int
    target_week: int
    commit: str
    subject: str
    deletes: list[str] = field(default_factory=list)
    writes: dict[str, tuple[str, bytes]] = field(default_factory=dict)
    gitignore: tuple[str, bytes, int] | None = None
    excluded: list[str] = field(default_factory=list)
    replaced: list[str] = field(default_factory=list)
    edited_course: list[str] = field(default_factory=list)
    added_course: list[str] = field(default_factory=list)
    course_unknown: bool = False
    warnings: list[str] = field(default_factory=list)
    push_branch: str = "main"
    force_added: list[str] = field(default_factory=list)


def git(repo: Path, *args: str, stdin: bytes | None = None) -> bytes:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    # Read-only commands must not refresh the index of either repository.
    env.update(GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
    # Feed input from a file, not a pipe: writing a large request while git
    # fills its output pipe can deadlock on some platforms.
    with tempfile.TemporaryFile() as request:
        request.write(stdin or b"")
        request.seek(0)
        try:
            run = subprocess.run(
                ["git", "-C", str(repo), *args],
                stdin=request,
                capture_output=True,
                env=env,
                check=False,
            )
        except FileNotFoundError:
            raise Refusal("git is not installed or not on PATH") from None
    if run.returncode:
        message = run.stderr.decode(errors="replace").strip().splitlines()
        reason = message[0] if message else f"exit code {run.returncode}"
        raise Refusal(f"git {args[0]} failed in {repo}: {reason}")
    return run.stdout


def repository_root(path: Path, role: str) -> Path:
    path = path.resolve()
    if not path.is_dir():
        raise Refusal(f"{role} {path} is not a directory")
    try:
        top = git(path, "rev-parse", "--show-toplevel").decode().strip()
    except Refusal:
        raise Refusal(f"{role} {path} is not a git repository") from None
    if Path(top).resolve() != path:
        raise Refusal(f"{role} {path} is not a repository root (root is {top})")
    return path


def head_tree(repo: Path) -> dict[str, Entry]:
    git(repo, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    entries = {}
    for record in git(repo, "ls-tree", "-r", "-z", "--full-tree", "HEAD").split(b"\0"):
        if not record:
            continue
        meta, _, raw = record.partition(b"\t")
        mode, kind, oid = meta.decode().split()
        try:
            path = lib.check_relative_path(raw.decode("utf-8"))
        except (UnicodeDecodeError, lib.OwnershipError) as error:
            raise Refusal(f"unsafe path committed in {repo}: {error}") from None
        entries[path] = Entry(mode, kind, oid)
    return entries


def read_blobs(repo: Path, oids: set[str]) -> dict[str, bytes]:
    ordered = sorted(oids)
    if not ordered:
        return {}
    output = git(
        repo, "cat-file", "--batch", stdin="".join(o + "\n" for o in ordered).encode()
    )
    blobs, offset = {}, 0
    for oid in ordered:
        end = output.index(b"\n", offset)
        header = output[offset:end].decode().split()
        if len(header) != 3 or header[0] != oid or header[1] != "blob":
            raise Refusal(f"cannot read object {oid} in {repo}")
        size = int(header[2])
        blobs[oid] = output[end + 1 : end + 1 + size]
        offset = end + 2 + size
    return blobs


def require_clean(repo: Path, role: str) -> None:
    status = git(repo, "status", "--porcelain", "-z", "--untracked-files=normal")
    if status.strip(b"\0"):
        first = status.split(b"\0")[0].decode(errors="replace")[3:]
        raise Refusal(
            f"{role} {repo} has uncommitted changes or untracked files "
            f"(e.g. {first}); commit or remove them first"
        )


def require_no_submodules(repo: Path, tree: dict[str, Entry], role: str) -> None:
    gitlinks = [path for path, entry in tree.items() if entry.mode == "160000"]
    if ".gitmodules" in tree or (repo / ".gitmodules").exists() or gitlinks:
        raise Refusal(f"{role} {repo} uses git submodules, which are not supported")


def json_blob(repo: Path, tree: dict[str, Entry], path: str) -> object | None:
    entry = tree.get(path)
    if entry is None:
        return None
    if entry.mode not in REGULAR_MODES:
        raise Refusal(f"{path} in {repo} is not a regular file")
    data = read_blobs(repo, {entry.oid})[entry.oid]
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise Refusal(f"cannot parse {path} in {repo}: {error}") from None


def committed_week(repo: Path, tree: dict[str, Entry], role: str) -> int:
    data = json_blob(repo, tree, lib.WEEK_PATH)
    if data is None:
        raise Refusal(f"{role} {repo} has no committed {lib.WEEK_PATH}")
    try:
        return lib.parse_week(data, f"{role} {lib.WEEK_PATH}")
    except lib.OwnershipError as error:
        raise Refusal(str(error)) from None


def remote_default(repo: Path) -> str | None:
    """Return e.g. ``origin/main`` for the repository's remote default branch."""
    try:
        remotes = git(repo, "remote").decode().split()
    except Refusal:
        return None
    if not remotes:
        return None
    remote = "origin" if "origin" in remotes else remotes[0]
    try:
        return (
            git(
                repo,
                "symbolic-ref",
                "--quiet",
                "--short",
                f"refs/remotes/{remote}/HEAD",
            )
            .decode()
            .strip()
            or None
        )
    except Refusal:
        pass
    for branch in ("main", "master"):
        try:
            git(
                repo,
                "rev-parse",
                "--verify",
                "--quiet",
                f"refs/remotes/{remote}/{branch}",
            )
            return f"{remote}/{branch}"
        except Refusal:
            continue
    return None


def unpushed_warning(source: Path) -> str | None:
    try:
        if not git(source, "remote").split():
            return None
        default = remote_default(source)
        contains = (
            git(
                source,
                "branch",
                "-r",
                "--contains",
                "HEAD",
                "--format=%(refname:short)",
            )
            .decode()
            .split()
        )
    except Refusal:
        return None
    if default is None:
        if contains:
            return None
        return "the source commit is not on any remote branch; did you push it?"
    if default in contains:
        return None
    return (
        f"the source commit is not on {default}; the graded version of last "
        "week may differ from what you are carrying over"
    )


def disk_entry(root: Path, path: str) -> str | None:
    """Return "link", "dir", "file" or None for a path, never following links."""
    target = root / path
    if target.is_symlink():
        return "link"
    if target.is_dir():
        return "dir"
    return "file" if os.path.lexists(target) else None


def check_destinations(plan: Plan, writes: list[str], tracked: set[str]) -> None:
    """Refuse file/directory collisions and nested repositories before writing."""
    deletes = set(plan.deletes) | (set(writes) & tracked)
    parents = set()
    for path in writes:
        parts = path.split("/")
        parents.update("/".join(parts[:i]) for i in range(1, len(parts)))
        kind = disk_entry(plan.target, path)
        if kind == "link" and path not in deletes:
            raise Refusal(f"{path} is a symbolic link in the target")
        if kind == "dir":
            for folder, dirs, files in os.walk(plan.target / path):
                links = [d for d in dirs if Path(folder, d).is_symlink()]
                for name in files + links:
                    relative = (Path(folder) / name).relative_to(plan.target)
                    if relative.as_posix() not in deletes:
                        raise Refusal(
                            f"{path} is a file in the source but a directory "
                            "containing other files in the target"
                        )
    for parent in sorted(parents):
        kind = disk_entry(plan.target, parent)
        if kind in ("link", "file") and parent not in deletes:
            raise Refusal(
                f"{parent} is a directory in the source but a file or link "
                "in the target"
            )
        for root in (plan.source, plan.target):
            if os.path.lexists(root / parent / ".git"):
                raise Refusal(f"nested repository at {root / parent}")


def build_plan(source: Path, target: Path, force: bool = False) -> Plan:
    """Validate both repositories and compute every change (phases 1 and 2)."""
    target = repository_root(target, "target")
    source = repository_root(source, "source")
    if source == target:
        raise Refusal("source and target are the same repository")
    if source.is_relative_to(target) or target.is_relative_to(source):
        raise Refusal("source and target must not be nested inside each other")
    source_tree, target_tree = head_tree(source), head_tree(target)
    require_no_submodules(source, source_tree, "source")
    require_no_submodules(target, target_tree, "target")
    require_clean(source, "source")
    require_clean(target, "target")

    try:
        policy_data = json_blob(target, target_tree, lib.POLICY_PATH)
        if policy_data is None:
            raise Refusal(f"target has no committed {lib.POLICY_PATH}")
        policy = lib.parse_policy(policy_data, f"target {lib.POLICY_PATH}")
        manifest_data = json_blob(target, target_tree, lib.MANIFEST_PATH)
        if not lib.is_v2_manifest(manifest_data):
            raise Refusal(f"target has no schema v2 {lib.MANIFEST_PATH}")
        manifest = lib.parse_manifest(manifest_data, f"target {lib.MANIFEST_PATH}")
        source_data = json_blob(source, source_tree, lib.MANIFEST_PATH)
        source_manifest = (
            lib.parse_manifest(source_data, f"source {lib.MANIFEST_PATH}")
            if lib.is_v2_manifest(source_data)
            else None
        )
        source_policy_data = json_blob(source, source_tree, lib.POLICY_PATH)
        markers = (
            lib.parse_policy(source_policy_data, f"source {lib.POLICY_PATH}").markers
            if source_policy_data is not None
            else policy.markers
        )
    except lib.OwnershipError as error:
        raise Refusal(str(error)) from None

    plan = Plan(
        source=source,
        target=target,
        source_week=committed_week(source, source_tree, "source"),
        target_week=committed_week(target, target_tree, "target"),
        commit="",
        subject="",
        course_unknown=source_manifest is None,
    )
    if plan.source_week >= plan.target_week:
        raise Refusal(
            f"source is week {plan.source_week} but target is week "
            f"{plan.target_week}; carry over from an earlier week only"
        )
    if manifest.week != plan.target_week:
        raise Refusal(
            f"target manifest is for week {manifest.week}, not {plan.target_week}"
        )
    head = git(source, "log", "-1", "--format=%H%x00%s", "HEAD").decode()
    plan.commit, _, subject = head.strip("\n").partition("\0")
    plan.subject = subject

    # The target must still be the unchanged template unless --force is given.
    target_blobs = read_blobs(
        target, {e.oid for e in target_tree.values() if e.kind == "blob"}
    )
    actual = {
        path: (lib.sha256_hex(target_blobs[e.oid]), e.mode)
        for path, e in target_tree.items()
        if path != lib.MANIFEST_PATH and e.kind == "blob"
    }
    expected = {path: (e.sha256, e.mode) for path, e in manifest.files.items()}
    differing = sorted(
        path
        for path in set(actual) | set(expected)
        if actual.get(path) != expected.get(path)
    )
    if differing and not force:
        raise Refusal(
            f"target is not an unchanged week {plan.target_week} template "
            f"({len(differing)} paths differ, e.g. {differing[0]}); "
            "rerun with --force to replace its student-owned files"
        )

    target_classes = {path: policy.classify(path) for path in target_tree}
    target_students = sorted(p for p, c in target_classes.items() if c == "student")
    plan.replaced = [p for p in target_students if p in differing]
    plan.warnings.extend(
        f"course-owned {p} differs from the template and is kept as it is"
        for p in differing
        if target_classes.get(p) == "course"
    )

    copies = {}
    for path, entry in sorted(source_tree.items()):
        category = policy.classify(path)
        if category == "excluded":
            plan.excluded.append(path)
        elif category == "student":
            if entry.mode == "120000":
                raise Refusal(f"refusing to copy committed symbolic link {path}")
            if entry.mode not in REGULAR_MODES or entry.kind != "blob":
                raise Refusal(f"refusing to copy {path} (git mode {entry.mode})")
            if ".git" in path.split("/"):
                raise Refusal(f"refusing to copy repository metadata {path}")
            copies[path] = entry
    source_blobs = read_blobs(source, {e.oid for e in copies.values()})
    plan.writes = {
        path: (entry.mode, source_blobs[entry.oid]) for path, entry in copies.items()
    }
    plan.deletes = [p for p in target_students if p not in plan.writes]

    if source_manifest is not None:
        course = {
            path: entry
            for path, entry in source_tree.items()
            if policy.classify(path) == "course" and path != lib.MANIFEST_PATH
        }
        course_blobs = read_blobs(
            source, {e.oid for e in course.values() if e.kind == "blob"}
        )
        for path, entry in sorted(course.items()):
            known = source_manifest.files.get(path)
            if known is None:
                plan.added_course.append(path)
            elif (
                entry.kind != "blob"
                or lib.sha256_hex(course_blobs[entry.oid]) != known.sha256
            ):
                plan.edited_course.append(path)

    plan.gitignore = merged_gitignore(
        source, source_tree, target, target_tree, policy, markers
    )
    check_destinations(
        plan,
        sorted(plan.writes) + ([lib.GITIGNORE] if plan.gitignore else []),
        set(target_tree),
    )
    warning = unpushed_warning(source)
    if warning:
        plan.warnings.append(warning)
    default = remote_default(target)
    if default:
        plan.push_branch = default.split("/", 1)[1]
    return plan


def merged_gitignore(
    source: Path,
    source_tree: dict[str, Entry],
    target: Path,
    target_tree: dict[str, Entry],
    policy: lib.Policy,
    source_markers: tuple[str, str],
) -> tuple[str, bytes, int] | None:
    """Return the rebuilt .gitignore as (mode, content, student lines), if it changes."""
    entry = target_tree.get(lib.GITIGNORE)
    if entry is None or entry.mode not in REGULAR_MODES:
        raise Refusal(f"target has no regular {lib.GITIGNORE}")
    current = read_blobs(target, {entry.oid})[entry.oid]
    try:
        managed, _ = lib.split_gitignore(lib.decode_text(current), policy.markers)
        if managed is None:
            raise Refusal(f"target {lib.GITIGNORE} has no course-managed block")
        student: list[str] = []
        theirs = source_tree.get(lib.GITIGNORE)
        if theirs is not None:
            if theirs.mode not in REGULAR_MODES:
                raise Refusal(f"source {lib.GITIGNORE} is not a regular file")
            text = lib.decode_text(read_blobs(source, {theirs.oid})[theirs.oid])
            student = lib.student_gitignore_lines(text, source_markers, managed)
    except lib.OwnershipError as error:
        raise Refusal(str(error)) from None
    merged = lib.encode_text(lib.merge_gitignore(managed, student, policy.markers))
    if merged == current:
        return None
    return entry.mode, merged, len(student)


def render_plan(plan: Plan) -> list[str]:
    lines = [f"  delete  {path}" for path in plan.deletes]
    lines.extend(
        f"  write   {path} ({mode})" for path, (mode, _) in plan.writes.items()
    )
    if plan.gitignore:
        lines.append(
            f"  write   {lib.GITIGNORE} (course-managed block + "
            f"{plan.gitignore[2]} of your lines)"
        )
    shown = plan.excluded[:LISTED_EXCLUSIONS]
    lines.extend(
        f"  skip    {path} (excluded: caches, environments, secrets)" for path in shown
    )
    if len(plan.excluded) > len(shown):
        lines.append(
            f"  skip    ... and {len(plan.excluded) - len(shown)} more excluded"
        )
    lines.extend(
        f"  replace {path} (target differed from the template)"
        for path in plan.replaced
    )
    return lines


def apply_plan(plan: Plan) -> None:
    """Phase 3: delete, prune emptied directories, then write."""
    target = plan.target
    for path in plan.deletes:
        os.unlink(target / path)
    for path in plan.deletes:
        folder = (target / path).parent
        while folder != target:
            try:
                folder.rmdir()
            except OSError:
                break
            folder = folder.parent
    writes = dict(plan.writes)
    if plan.gitignore:
        writes[lib.GITIGNORE] = plan.gitignore[:2]
    for path, (mode, data) in writes.items():
        destination = target / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.is_dir() and not destination.is_symlink():
            destination.rmdir()
        elif os.path.lexists(destination):
            destination.unlink()
        with open(destination, "xb") as handle:
            handle.write(data)
        os.chmod(destination, REGULAR_MODES[mode])


def stage_ignored_writes(plan: Plan) -> None:
    """Stage copies that ``git add -A`` would silently leave out of the commit."""
    listing = git(
        plan.target, "ls-files", "-z", "--others", "--ignored", "--exclude-standard"
    )
    ignored = {name.decode() for name in listing.split(b"\0") if name}
    plan.force_added = sorted(ignored & set(plan.writes))
    if plan.force_added:
        git(
            plan.target,
            "--literal-pathspecs",
            "add",
            "--force",
            "--pathspec-from-file=-",
            "--pathspec-file-nul",
            stdin=b"\0".join(name.encode() for name in plan.force_added),
        )


def report(plan: Plan, dry_run: bool) -> list[str]:
    lines = [
        (
            f"Carry-over from {plan.source} (week {plan.source_week}) "
            f"into {plan.target} (week {plan.target_week})"
        ),
        f"Source commit: {plan.commit} {plan.subject}",
        "Plan:",
        *render_plan(plan),
        (
            f"Summary: {len(plan.writes)} copied, {len(plan.deletes)} removed, "
            f"{len(plan.excluded)} excluded."
        ),
    ]
    if plan.course_unknown:
        lines.append(
            "Note: the source has no course manifest, so edits to course-owned "
            "files cannot be detected; they were not carried over."
        )
    if plan.edited_course:
        lines.append(
            f"Course-owned files you had edited in the source commit (the week "
            f"{plan.target_week} versions are kept; move your changes into your "
            "own files if you still need them):"
        )
        lines.extend(f"  {path}" for path in plan.edited_course)
    if plan.added_course:
        lines.append("Files you added under course-owned paths (not carried over):")
        lines.extend(f"  {path}" for path in plan.added_course)
    lines.extend(f"Warning: {warning}" for warning in plan.warnings)
    if dry_run:
        lines.append("Dry run: nothing was changed.")
        return lines
    if plan.force_added:
        lines.append(
            "Staged with git add --force, because a .gitignore hides them and "
            "git add -A would leave them out:"
        )
        lines.extend(f"  {path}" for path in plan.force_added)
    lines.extend(
        [
            "Done. Nothing was committed or pushed. Next steps:",
            "  python -m venv .venv",
            "  source .venv/bin/activate",
            '  python -m pip install -e ".[dev]"',
            "  python -m pytest",
            '  python tests/support/check_agent.py --agent-cmd "$PWD/.venv/bin/agent"',
            "  python tests/support/check_coverage.py",
            "  git add -A",
            f'  git commit -m "Carry over week {plan.source_week} work"',
            f"  git push origin HEAD:{plan.push_branch}",
        ]
    )
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--from", dest="source", type=Path, required=True, metavar="PREVIOUS_CLONE"
    )
    parser.add_argument(
        "--target", type=Path, help="this week's clone (default: the current one)"
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--force",
        action="store_true",
        help="accept a clean target that is no longer the unchanged template",
    )
    args = parser.parse_args(argv)
    try:
        if args.target is None:
            top = git(Path.cwd(), "rev-parse", "--show-toplevel").decode().strip()
            args.target = Path(top)
        plan = build_plan(args.source, args.target, force=args.force)
    except Refusal as refusal:
        print(f"carry_over: refused: {refusal}", file=sys.stderr)
        return 2
    if not args.dry_run:
        apply_plan(plan)
        try:
            stage_ignored_writes(plan)
        except Refusal as refusal:  # The files are in place; only staging failed.
            plan.warnings.append(
                "could not stage ignored files; check for them with "
                f"git status --ignored ({refusal})"
            )
    print("\n".join(report(plan, args.dry_run)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
