import json
import subprocess
import sys

import pytest

from markdown_auditor import __version__
from markdown_auditor.cli import main


@pytest.mark.parametrize("option", ["--help", "--version"])
def test_help_and_version_work_without_path(option, capsys):
    with pytest.raises(SystemExit) as error:
        main([option])
    assert error.value.code == 0
    output = capsys.readouterr().out
    assert "markdown-auditor" in output
    if option == "--version":
        assert __version__ in output


def test_default_text_report(make_vault, capsys):
    root = make_vault({"Home.md": "[[Missing]]"})
    assert main([str(root)]) == 0
    assert "MARKDOWN LINK AUDITOR" in capsys.readouterr().out


def test_json_stdout(make_vault, capsys):
    root = make_vault({"Home.md": "[[Missing]]"})
    assert main([str(root), "--format", "json"]) == 0
    captured = capsys.readouterr()
    assert not captured.err
    assert json.loads(captured.out)["summary"]["broken_links"] == 1


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_summary_omits_vault_paths_links_and_error_details(make_vault, tmp_path, capsys, fmt):
    root = make_vault(
        {
            "Private folder/Plan.md": "[[Draft|Alias]] [[Missing]] [site](https://example.org/plan)",
            "A/Draft.md": "",
            "B/Draft.md": "",
            "Unreadable.md": b"\xff",
        }
    )
    assert main([str(root), "--format", "json"]) == 1
    totals = json.loads(capsys.readouterr().out)["summary"]
    args = [str(root), "--summary-only", "--format", fmt]
    assert main(args) == 1
    captured = capsys.readouterr()
    assert not captured.err
    if fmt == "json":
        assert json.loads(captured.out) == {"summary": totals}
    else:
        for word in (
            root.name,
            "Private",
            "Plan",
            "Alias",
            "Draft",
            "Missing",
            "example.org",
            "Unreadable",
        ):
            assert word not in captured.out
        counts = [int(line.split(":")[1]) for line in captured.out.splitlines() if ":" in line]
        assert counts == list(totals.values())

    # An incomplete audit should still save only the counts, just as on stdout.
    output = tmp_path / f"summary.{fmt}"
    assert main([*args, "--output", str(output)]) == 1
    saved = capsys.readouterr()
    assert not saved.out and not saved.err
    assert output.read_text(encoding="utf-8") == captured.out


def test_summary_file_respects_exclusions_and_output_guards(make_vault, tmp_path, capsys):
    root = make_vault({"Home.md": "[[Missing]]", "Old/Note.md": "[[Other]]"})
    output = tmp_path / "counts.json"
    args = [str(root), "--summary-only", "--format", "json", "--exclude", "Old/**", "--output"]
    assert main([*args, str(root / "report.json")]) == 2
    assert main([*args, str(output)]) == 0
    saved = output.read_bytes()
    assert json.loads(saved)["summary"]["broken_links"] == 1
    assert b"Missing" not in saved
    assert main([*args, str(output)]) == 2
    assert output.read_bytes() == saved
    assert not capsys.readouterr().out


def test_summary_does_not_print_os_paths_on_failure(make_vault, capsys, monkeypatch):
    def fail(*args):
        raise PermissionError("Private folder")

    monkeypatch.setattr("markdown_auditor.cli.audit_vault", fail)
    assert main([str(make_vault({})), "--summary-only"]) == 2
    captured = capsys.readouterr()
    assert not captured.out
    assert "Private folder" not in captured.err
    assert "permissions" in captured.err


def test_invalid_percent_encoded_filename_cannot_match_a_different_file(make_vault, capsys):
    root = make_vault({"Home.md": "[Legacy link](Caf%E9.md)", "Caf�.md": ""})
    assert main([str(root), "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["summary"]["resolved_links"] == 0
    assert data["unsupported_links"][0]["reason"] == "invalid_target"
    assert "Caf�.md" in data["orphan_notes"]


def test_repeatable_exclusions(make_vault, capsys):
    root = make_vault(
        {"Home.md": "", "Archive/Old.md": "[[Missing]]", ".obsidian/Note.md": "[[Bad]]"}
    )
    assert (
        main(
            [
                str(root),
                "--exclude",
                "Archive/**",
                "--exclude",
                ".obsidian/**",
                "--format",
                "json",
            ]
        )
        == 0
    )
    data = json.loads(capsys.readouterr().out)
    assert data["summary"]["files_scanned"] == 1
    assert data["summary"]["broken_links"] == 0


def test_output_creates_only_explicit_external_report(tmp_path, make_vault, capsys):
    root = make_vault({"Home.md": "[[Missing]]"})
    report = tmp_path / "audit.json"
    assert main([str(root), "--format", "json", "--output", str(report)]) == 0
    assert json.loads(report.read_text(encoding="utf-8"))["summary"]["broken_links"] == 1
    assert list(root.iterdir()) == [root / "Home.md"]
    assert not capsys.readouterr().out


@pytest.mark.parametrize("existing_content", ["do not overwrite", ""])
def test_output_never_overwrites(tmp_path, make_vault, capsys, existing_content):
    root = make_vault({"Home.md": ""})
    output = tmp_path / "existing.md"
    output.write_text(existing_content, encoding="utf-8")
    assert main([str(root), "--output", str(output)]) == 2
    assert output.read_text(encoding="utf-8") == existing_content
    assert "never overwritten" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["report.json", "Archive/report.json", "Home.md"])
def test_output_inside_vault_is_rejected_even_when_excluded(make_vault, capsys, name):
    root = make_vault({"Home.md": "untouched", "Archive/Old.md": ""})
    assert main([str(root), "--output", str(root / name), "--exclude", "Archive/**"]) == 2
    assert "outside the audited directory" in capsys.readouterr().err
    assert (root / "Home.md").read_text(encoding="utf-8") == "untouched"
    if name != "Home.md":
        assert not (root / name).exists()


def test_output_parent_link_into_vault_is_rejected(tmp_path, make_vault, make_symlink, capsys):
    root = make_vault({"Home.md": ""})
    alias = tmp_path / "alias"
    make_symlink(alias, root)
    assert main([str(root), "--output", str(alias / "report.json")]) == 2
    assert not (root / "report.json").exists()
    assert "outside the audited directory" in capsys.readouterr().err


def test_existing_or_dangling_output_symlink_is_rejected(tmp_path, make_vault, make_symlink):
    root = make_vault({"Home.md": ""})
    target = tmp_path / "not-created.md"
    link = tmp_path / "report.json"
    make_symlink(link, target)
    assert main([str(root), "--output", str(link)]) == 2
    assert not target.exists()


def test_file_created_during_audit_is_not_overwritten(tmp_path, make_vault, monkeypatch):
    import markdown_auditor.cli as module

    root = make_vault({"Home.md": ""})
    output = tmp_path / "report.json"
    original = module.audit_vault

    def competing_writer(*args, **kwargs):
        output.write_text("created by somebody else", encoding="utf-8")
        return original(*args, **kwargs)

    monkeypatch.setattr(module, "audit_vault", competing_writer)
    assert main([str(root), "--output", str(output)]) == 2
    assert output.read_text(encoding="utf-8") == "created by somebody else"


def test_missing_output_parent_is_not_created(tmp_path, make_vault, capsys):
    root = make_vault({"Home.md": ""})
    output = tmp_path / "new-dir" / "report.json"
    assert main([str(root), "--output", str(output)]) == 2
    assert not output.parent.exists()
    assert "parent directory must already exist" in capsys.readouterr().err


def test_missing_vault_returns_clear_error(tmp_path, capsys):
    assert main([str(tmp_path / "missing")]) == 2
    assert "existing directory" in capsys.readouterr().err


def test_read_error_sets_exit_one_and_retains_valid_json(make_vault, capsys):
    root = make_vault({"Bad.md": b"\xff", "Good.md": "[[Missing]]"})
    assert main([str(root), "--format", "json"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert data["summary"]["read_errors"] == 1
    assert data["summary"]["broken_links"] == 1


@pytest.mark.parametrize("args", [[], [".", "--format", "xml"], [".", "--unknown"]])
def test_invalid_arguments_exit_two(args):
    with pytest.raises(SystemExit) as error:
        main(args)
    assert error.value.code == 2


def test_python_module_entry_point_works_from_other_directory(tmp_path, make_vault):
    root = make_vault({"Home.md": "[[Missing]]"})
    result = subprocess.run(
        [sys.executable, "-m", "markdown_auditor", str(root), "--format", "json"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["summary"]["broken_links"] == 1


def test_no_network_calls_are_made(make_vault, monkeypatch):
    import socket

    def forbid(*args, **kwargs):
        raise AssertionError("No network access is allowed")

    monkeypatch.setattr(socket, "socket", forbid)
    monkeypatch.setattr(socket, "create_connection", forbid)
    root = make_vault({"Home.md": "[site](https://example.org) [ftp](ftp://example.org)"})
    assert main([str(root)]) == 0
