"""C# mutation testing through Stryker.NET.

mutator does not mutate C# itself. It runs `dotnet stryker` and turns the JSON
report (the mutation-testing-elements schema) into the same
`.metrics/mutate/<namespace>.edn` snapshots it writes for other languages, so
uml-viewer reads C# like any other language. Stryker's own configuration
(`stryker-config.json`) still applies; mutator only adds its reporter, output,
and file-selection flags.

Each mutant belongs to the crapper function whose span holds its start, the
same rule the other languages use. Statuses map onto mutator's counts:
Killed and Timeout are killed, Survived is survived, NoCoverage is uncovered.
Ignored, CompileError, RuntimeError, and Pending are not sites.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

from mutator.crapper_link import ensure_crapper
from mutator.functions import _owner, digest, form_id, is_private, mutation_id, project_functions
from mutator.metrics import source_key, write_results
from mutator.model import FormResult
from mutator.report import format_results
from mutator.sources import is_mutable_source

STATUS = {
    "Killed": "killed",
    "Timeout": "killed",
    "Survived": "survived",
    "NoCoverage": "uncovered",
}
_RANK = {"Killed": 3, "Timeout": 3, "Survived": 2, "NoCoverage": 1}
_SOLUTIONS = {".sln", ".slnx"}
INSTALL_HINT = (
    "Install Stryker.NET with `dotnet tool install dotnet-stryker` "
    "(add `-g` for a global tool), then rerun."
)


# --- report -> snapshots -----------------------------------------------------


def _byte_offset(lines: list[str], line: int, column: int) -> int:
    before = sum(len(text.encode("utf-8")) + 1 for text in lines[: line - 1])
    current = lines[line - 1] if 0 < line <= len(lines) else ""
    return before + len(current[: column - 1].encode("utf-8"))


def _new_form(fn, source: str, file_key: str) -> FormResult:
    private = is_private("csharp", fn.name, source, fn.start_line, fn.end_line)
    return FormResult(
        id=form_id(fn.name, private),
        namespace=fn.namespace,
        name=fn.name,
        private=private,
        file=file_key,
        line=fn.start_line,
        end_line=fn.end_line,
        digest=digest(source, fn.start_line, fn.end_line),
    )


def _span(lines: list[str], mutant: dict) -> tuple[int, int, int]:
    start, end = mutant["location"]["start"], mutant["location"]["end"]
    begin = _byte_offset(lines, start["line"], start["column"])
    return start["line"], begin, _byte_offset(lines, end["line"], end["column"])


def convert_file(
    path: Path, root: Path, source: str, mutants: list[dict]
) -> tuple[list[FormResult], dict[str, str]]:
    """Forms for every crapper function in the file, and the run's outcomes."""

    file_key = source_key(path, root)
    functions = project_functions(source, path, root)
    forms = {id(fn): _new_form(fn, source, file_key) for fn in functions}
    lines = source.split("\n")
    data = source.encode("utf-8")
    outcomes: dict[str, str] = {}
    for mutant in mutants:
        status = STATUS.get(mutant.get("status", ""))
        if status is None:
            continue
        line, begin, finish = _span(lines, mutant)
        fn = _owner(functions, line, begin)
        if fn is None:
            continue
        form = forms[id(fn)]
        form.sites += 1
        setattr(form, status, getattr(form, status) + 1)
        if status != "uncovered":
            original = data[begin:finish].decode("utf-8", errors="replace")
            key = mutation_id(file_key, form.namespace, form.id, begin, finish, original, mutant.get("replacement", ""))
            outcomes[key] = status
    return list(forms.values()), outcomes


def _mutant_key(mutant: dict) -> tuple:
    start, end = mutant["location"]["start"], mutant["location"]["end"]
    return (
        start["line"], start["column"], end["line"], end["column"],
        mutant.get("mutatorName"), mutant.get("replacement"),
    )


def _better(current: dict | None, candidate: dict) -> bool:
    if current is None:
        return True
    return _RANK.get(candidate.get("status"), 0) > _RANK.get(current.get("status"), 0)


def merge_reports(reports: list[dict]) -> dict[str, dict]:
    """One entry per file. A mutant two runs report keeps its best outcome."""

    merged: dict[str, dict] = {}
    for report in reports:
        for path, entry in report.get("files", {}).items():
            target = merged.setdefault(path, {"source": entry.get("source", ""), "mutants": {}})
            for mutant in entry.get("mutants", []):
                key = _mutant_key(mutant)
                if _better(target["mutants"].get(key), mutant):
                    target["mutants"][key] = mutant
    return {
        path: {"source": entry["source"], "mutants": list(entry["mutants"].values())}
        for path, entry in merged.items()
    }


def _wanted(path: Path, root: Path, selected: set[Path] | None, crapper) -> bool:
    if selected is not None:
        return path in selected
    return is_mutable_source(path, root, crapper)


def convert_report(
    root: Path, merged: dict[str, dict], selected: list[Path] | None
) -> tuple[list[FormResult], list[Path]]:
    """Write snapshots for the selected files (every project source when None)."""

    crapper = ensure_crapper()
    root = root.resolve()
    chosen = None if selected is None else {path.resolve() for path in selected}
    forms: list[FormResult] = []
    written: list[Path] = []
    for path_text, entry in sorted(merged.items()):
        path = Path(path_text).resolve()
        if not _wanted(path, root, chosen, crapper):
            continue
        file_forms, outcomes = convert_file(path, root, entry["source"], entry["mutants"])
        forms.extend(file_forms)
        written.extend(write_results(root, source_key(path, root), file_forms, outcomes))
    return forms, written


# --- running Stryker ---------------------------------------------------------


def _project_dir(path: Path) -> Path | None:
    for directory in path.parents:
        if any(directory.glob("*.csproj")):
            return directory
    return None


def mutate_globs(files: list[Path]) -> list[str]:
    """`--mutate` patterns. Stryker matches them relative to the project directory."""

    globs = []
    for path in files:
        project = _project_dir(path.resolve())
        if project is None:
            globs.append(f"**/{path.name}")
        else:
            globs.append(path.resolve().relative_to(project).as_posix())
    return globs


def stryker_command(
    target: Path, out: Path, globs: list[str], max_workers: int | None
) -> tuple[list[str], Path]:
    command = ["dotnet", "stryker"]
    if target.suffix in _SOLUTIONS:
        command += ["-s", str(target)]
    command += ["-r", "json", "-r", "html", "-r", "progress", "-O", str(out), "--skip-version-check"]
    for glob in globs:
        command += ["-m", glob]
    if max_workers is not None:
        command += ["-c", str(max_workers)]
    return command, target.parent


def _output_dir(root: Path, target: Path) -> Path:
    try:
        slug = target.relative_to(root).as_posix().replace("/", "__")
    except ValueError:
        slug = target.name
    return root / "target" / "stryker" / slug


def _report_failure(target: Path, result) -> None:
    print(f"Stryker.NET wrote no report for {target} (exit {result.code}).", file=sys.stderr)
    tail = "\n".join(result.output.splitlines()[-20:])
    if tail:
        print(tail, file=sys.stderr)
    print(f"If dotnet-stryker is missing: {INSTALL_HINT}", file=sys.stderr)


def _run_target(root: Path, target: Path, runner, globs: list[str], max_workers: int | None) -> dict | None:
    out = _output_dir(root, target)
    shutil.rmtree(out, ignore_errors=True)
    command, cwd = stryker_command(target, out, globs, max_workers)
    result = runner.run(command, cwd, None)
    report = out / "reports" / "mutation-report.json"
    if not report.is_file():
        _report_failure(target, result)
        return None
    return json.loads(report.read_text(encoding="utf-8"))


def _targets(root: Path, files: list[Path]) -> list[Path]:
    ensure_crapper()
    import crapper.dotnet

    return crapper.dotnet.test_targets(root, files)


def _finish(forms: list[FormResult], written: list[Path], failed: bool) -> int:
    if forms:
        print(format_results(forms), end="")
    # One file's write can rewrite another file's namespace; name each path once.
    for path in dict.fromkeys(written):
        print(f"Wrote {path}", file=sys.stderr)
    if failed:
        return 2
    return 3 if any(form.survived for form in forms) else 0


def mutate_csharp(
    root: Path, files: list[Path], runner, *, whole_tree: bool, max_workers: int | None
) -> int:
    """Run Stryker for the C# files and write their snapshots. Exit like mutator."""

    root = root.resolve()
    targets = _targets(root, files)
    if not targets:
        print("No .sln, .slnx, or test project; skipping C# mutation.", file=sys.stderr)
        return 0
    globs = [] if whole_tree else mutate_globs(files)
    reports = [_run_target(root, target, runner, globs, max_workers) for target in targets]
    found = [report for report in reports if report is not None]
    merged = merge_reports(found)
    forms, written = convert_report(root, merged, None if whole_tree else files)
    missing = [] if whole_tree or len(found) < len(reports) else _not_mutated(root, files, merged)
    return _finish(forms, written, failed=len(found) < len(reports) or bool(missing))


def _not_mutated(root: Path, files: list[Path], merged: dict[str, dict]) -> list[Path]:
    """Named files no report holds: Stryker mutated another project. Each is printed.

    The file is named the way every other line of output names one: relative
    to the root, with forward slashes on every OS.
    """

    reported = {Path(path).resolve() for path in merged}
    missing = [path for path in files if path.resolve() not in reported]
    for path in missing:
        shown = path.resolve().relative_to(root).as_posix() if path.resolve().is_relative_to(root) else path.as_posix()
        print(
            f"Stryker.NET did not mutate {shown}: its project was not the one under test. "
            'Name it in a stryker-config.json next to the solution: {"stryker-config": {"project": "<name>.csproj"}}.',
            file=sys.stderr,
        )
    return missing


def convert_existing(root: Path, report: Path) -> int:
    """`--from-stryker`: convert a report someone already produced."""

    if not report.is_file():
        print(f"No Stryker report at {report}.", file=sys.stderr)
        return 1
    data = json.loads(report.read_text(encoding="utf-8"))
    forms, written = convert_report(root, merge_reports([data]), None)
    return _finish(forms, written, failed=False)
