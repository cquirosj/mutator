"""C# mutation results come from Stryker.NET and are written as mutator snapshots."""

import json
import shutil
from pathlib import Path

from mutator import cli, stryker
from mutator.crapper_link import ensure_crapper
from mutator.edn import loads
from mutator.functions import is_private
from mutator.runner import CommandResult
from mutator.sources import is_mutable_source

FIXTURE = Path(__file__).parent / "fixtures" / "csharp"
INVOICE = "src/Acme.Domain/Billing/Invoice.cs"
PARCEL = "src/Acme.Domain/Shipping/Parcel.cs"


def _project(tmp_path: Path) -> tuple[Path, Path]:
    """The fixture sources under tmp_path, and its report rewritten to point there."""

    root = tmp_path / "acme"
    shutil.copytree(FIXTURE / "src", root / "src")
    (root / "Acme.slnx").write_text("<Solution />\n", encoding="utf-8")
    (root / "src/Acme.Domain/Acme.Domain.csproj").write_text("<Project />\n", encoding="utf-8")
    text = (FIXTURE / "mutation-report.json").read_text(encoding="utf-8")
    report = tmp_path / "mutation-report.json"
    report.write_text(text.replace("/ci/acme", root.as_posix()), encoding="utf-8")
    return root, report


def _snapshot(root: Path, namespace: str) -> dict:
    return loads((root / ".metrics" / "mutate" / f"{namespace}.edn").read_text(encoding="utf-8"))


def _counts(snapshot: dict) -> dict[str, tuple[int, int, int, int]]:
    return {
        form["id"]: (form["killed"], form["survived"], form["uncovered"], form["sites"])
        for form in snapshot["forms"]
    }


def _mutant(line: int, column: int, end_column: int, status: str, replacement: str = "x") -> dict:
    return {
        "id": f"{line}:{column}:{status}:{replacement}",
        "mutatorName": "Equality mutation",
        "replacement": replacement,
        "status": status,
        "location": {
            "start": {"line": line, "column": column},
            "end": {"line": line, "column": end_column},
        },
    }


# --- conversion --------------------------------------------------------------


def test_a_report_becomes_one_snapshot_per_crapper_namespace(tmp_path, capsys):
    root, report = _project(tmp_path)
    code = cli.run(["--root", str(root), "--from-stryker", str(report)])
    assert code == 3  # survivors
    invoice = _snapshot(root, "Acme.Domain.Billing.Invoice")
    assert invoice["source"] == INVOICE
    assert _counts(invoice) == {
        "defn/Invoice": (3, 1, 0, 4),
        "defn/Total": (4, 3, 0, 7),
        "defn/Size": (2, 1, 2, 5),
        "defn/Untested": (0, 0, 2, 2),
    }
    assert _counts(_snapshot(root, "Acme.Domain.Billing.Invoice.Line")) == {"defn/IsCredit": (0, 0, 2, 2)}
    assert _counts(_snapshot(root, "Acme.Domain.Shipping.Parcel")) == {"defn/Heavy": (0, 0, 2, 2)}
    out = capsys.readouterr().out
    assert "Total" in out and "Survived" in out


def test_outcomes_name_the_original_text_and_the_replacement(tmp_path):
    root, report = _project(tmp_path)
    cli.run(["--root", str(root), "--from-stryker", str(report)])
    outcomes = _snapshot(root, "Acme.Domain.Billing.Invoice")["outcomes"]
    # key: [file, namespace, form, start, end, original, mutant]
    by_change = {
        (key[2], key[5], key[6]): value
        for key, value in ((json.loads(text), value) for text, value in outcomes.items())
    }
    assert by_change[("defn/Invoice", "first > 0", "first >= 0")] == "survived"
    assert by_change[("defn/Invoice", "first > 0", "first < 0")] == "killed"
    assert all(value in {"killed", "survived"} for value in outcomes.values())


def test_statuses_map_onto_killed_survived_and_uncovered():
    source = "namespace Demo;\nclass A\n{\n    public int B(int a)\n    {\n        return a > 1 ? 1 : 0;\n    }\n}\n"
    mutants = [
        _mutant(6, 16, 21, "Killed", "a < 1"),
        _mutant(6, 16, 21, "Timeout", "a >= 1"),
        _mutant(6, 16, 21, "Survived", "a <= 1"),
        _mutant(6, 16, 21, "NoCoverage", "a == 1"),
        _mutant(6, 16, 21, "CompileError", "a != 1"),
        _mutant(6, 16, 21, "RuntimeError", "true"),
        _mutant(6, 16, 21, "Ignored", "false"),
    ]
    forms, outcomes = stryker.convert_file(Path("/p/src/Demo/A.cs"), Path("/p"), source, mutants)
    (form,) = forms
    assert (form.id, form.namespace) == ("defn/B", "Demo.A")
    assert (form.killed, form.survived, form.uncovered, form.sites) == (2, 1, 1, 4)
    assert sorted(outcomes.values()) == ["killed", "killed", "survived"]


def test_a_member_with_no_mutants_is_still_listed():
    source = "namespace Demo;\nclass A\n{\n    public void B() { }\n}\n"
    forms, _ = stryker.convert_file(Path("/p/src/A.cs"), Path("/p"), source, [])
    assert [(f.id, f.sites) for f in forms] == [("defn/B", 0)]


def test_members_without_an_access_modifier_are_private():
    source = (
        "class A\n{\n"
        "    int Hidden() { return 1; }\n"
        "    private int Secret() => 1;\n"
        "    [Obsolete]\n    protected internal int Shared() { return 1; }\n"
        "    public int Open() { var s = \"private\"; return 1; }\n"
        "    internal int Assembly() => 1;\n"
        "}\n"
    )
    forms, _ = stryker.convert_file(Path("/p/A.cs"), Path("/p"), source, [])
    assert [f.id for f in forms] == [
        "defn-/Hidden",
        "defn-/Secret",
        "defn/Shared",
        "defn/Open",
        "defn/Assembly",
    ]
    assert is_private("csharp", "Hidden", source, 3, 3)


def test_the_same_mutant_from_two_reports_keeps_the_best_outcome():
    survived = {"files": {"/p/A.cs": {"source": "s", "mutants": [_mutant(1, 1, 2, "Survived"), _mutant(2, 1, 2, "NoCoverage")]}}}
    killed = {"files": {"/p/A.cs": {"source": "s", "mutants": [_mutant(1, 1, 2, "Killed"), _mutant(2, 1, 2, "Survived")]}}}
    merged = stryker.merge_reports([survived, killed])
    assert sorted(m["status"] for m in merged["/p/A.cs"]["mutants"]) == ["Killed", "Survived"]


def test_only_selected_files_are_written(tmp_path):
    root, report = _project(tmp_path)
    data = json.loads(report.read_text(encoding="utf-8"))
    forms, written = stryker.convert_report(root, stryker.merge_reports([data]), [root / PARCEL])
    assert [form.id for form in forms] == ["defn/Heavy"]
    assert [path.name for path in written] == ["Acme.Domain.Shipping.Parcel.edn"]
    assert not (root / ".metrics/mutate/Acme.Domain.Billing.Invoice.edn").exists()


# --- selection ---------------------------------------------------------------


def test_csharp_test_projects_are_not_mutated(tmp_path):
    crapper = ensure_crapper()
    for relative in ("src/Acme.Tests/Foo.cs", "src/Acme/FooTests.cs", "src/Acme/Foo.cs"):
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("class Foo { }\n", encoding="utf-8")
    assert not is_mutable_source(tmp_path / "src/Acme.Tests/Foo.cs", tmp_path, crapper)
    assert not is_mutable_source(tmp_path / "src/Acme/FooTests.cs", tmp_path, crapper)
    assert is_mutable_source(tmp_path / "src/Acme/Foo.cs", tmp_path, crapper)


def test_mutate_globs_are_relative_to_the_project_directory(tmp_path):
    root, _ = _project(tmp_path)
    assert stryker.mutate_globs([root / INVOICE, root / PARCEL]) == [
        "Billing/Invoice.cs",
        "Shipping/Parcel.cs",
    ]


def test_the_stryker_command_targets_a_solution_or_a_test_project(tmp_path):
    out = tmp_path / "out"
    sln = tmp_path / "Acme.slnx"
    command, cwd = stryker.stryker_command(sln, out, ["Billing/Invoice.cs"], max_workers=2)
    assert command == [
        "dotnet", "stryker", "-s", str(sln),
        "-r", "json", "-r", "html", "-r", "progress",
        "-O", str(out), "--skip-version-check",
        "-m", "Billing/Invoice.cs",
        "-c", "2",
    ]
    assert cwd == tmp_path
    csproj = tmp_path / "tests/Acme.Tests/Acme.Tests.csproj"
    command, cwd = stryker.stryker_command(csproj, out, [], max_workers=None)
    assert "-s" not in command and "-m" not in command and "-c" not in command
    assert cwd == csproj.parent


# --- running Stryker from the CLI --------------------------------------------


class FakeRunner:
    calls: list = []
    report: Path | None = None
    code = 0

    def __init__(self, verbose: bool = False):
        pass

    def run(self, command, cwd, timeout):
        FakeRunner.calls.append((command, cwd))
        if FakeRunner.report is not None:
            out = Path(command[command.index("-O") + 1]) / "reports"
            out.mkdir(parents=True, exist_ok=True)
            shutil.copy(FakeRunner.report, out / "mutation-report.json")
        return CommandResult(code=FakeRunner.code, timed_out=False, seconds=1.0, output="stryker output")


def test_cs_files_are_mutated_by_stryker_and_written_as_snapshots(tmp_path, monkeypatch, capsys):
    root, report = _project(tmp_path)
    FakeRunner.calls, FakeRunner.report, FakeRunner.code = [], report, 0
    monkeypatch.setattr(cli, "CommandRunner", FakeRunner)
    monkeypatch.setattr(
        "mutator.cli._prepare_coverage", lambda options, root, files: 0 / 0 if files else 0
    )
    code = cli.run(["--root", str(root), str(root / PARCEL), "--max-workers", "3"])
    assert code == 0  # Parcel has no survivors
    ((command, cwd),) = FakeRunner.calls
    assert command[:4] == ["dotnet", "stryker", "-s", str(root / "Acme.slnx")]
    assert command[command.index("-m") + 1] == "Shipping/Parcel.cs"
    assert command[command.index("-c") + 1] == "3"
    assert cwd == root
    assert (root / ".metrics/mutate/Acme.Domain.Shipping.Parcel.edn").exists()
    assert not (root / ".metrics/mutate/Acme.Domain.Billing.Invoice.edn").exists()


def test_a_whole_tree_run_mutates_every_file(tmp_path, monkeypatch):
    root, report = _project(tmp_path)
    FakeRunner.calls, FakeRunner.report, FakeRunner.code = [], report, 0
    monkeypatch.setattr(cli, "CommandRunner", FakeRunner)
    assert cli.run(["--root", str(root)]) == 3
    ((command, _cwd),) = FakeRunner.calls
    assert "-m" not in command
    assert (root / ".metrics/mutate/Acme.Domain.Billing.Invoice.edn").exists()


def test_stryker_that_writes_no_report_fails_like_a_baseline(tmp_path, monkeypatch, capsys):
    root, _ = _project(tmp_path)
    FakeRunner.calls, FakeRunner.report, FakeRunner.code = [], None, 1
    monkeypatch.setattr(cli, "CommandRunner", FakeRunner)
    assert cli.run(["--root", str(root)]) == 2
    err = capsys.readouterr().err
    assert "dotnet-stryker" in err
    assert "stryker output" in err
    assert not (root / ".metrics/mutate").exists()


def test_a_named_file_stryker_did_not_mutate_fails_and_says_which(tmp_path, monkeypatch, capsys):
    root, report = _project(tmp_path)
    label = root / "src/Acme.Domain/Shipping/Label.cs"
    label.write_text("namespace Acme.Domain.Shipping { public class Label { } }\n", encoding="utf-8")
    FakeRunner.calls, FakeRunner.report, FakeRunner.code = [], report, 0
    monkeypatch.setattr(cli, "CommandRunner", FakeRunner)
    assert cli.run(["--root", str(root), str(label)]) == 2
    err = capsys.readouterr().err
    assert "src/Acme.Domain/Shipping/Label.cs" in err
    assert "stryker-config.json" in err


def test_without_a_report_a_named_file_is_blamed_on_the_run_not_the_project(tmp_path, monkeypatch, capsys):
    root, _ = _project(tmp_path)
    FakeRunner.calls, FakeRunner.report, FakeRunner.code = [], None, 1
    monkeypatch.setattr(cli, "CommandRunner", FakeRunner)
    assert cli.run(["--root", str(root), str(root / PARCEL)]) == 2
    assert "did not mutate" not in capsys.readouterr().err


def test_scan_does_not_list_csharp_sites(tmp_path, capsys):
    root, _ = _project(tmp_path)
    assert cli.run(["--root", str(root), "--scan"]) == 0
    assert "Stryker" in capsys.readouterr().err


def test_each_snapshot_is_reported_once(tmp_path, capsys):
    root, report = _project(tmp_path)
    cli.run(["--root", str(root), "--from-stryker", str(report)])
    capsys.readouterr()
    cli.run(["--root", str(root), "--from-stryker", str(report)])
    wrote = [line for line in capsys.readouterr().err.splitlines() if line.startswith("Wrote")]
    assert len(wrote) == len(set(wrote)) == 3
