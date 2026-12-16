"""ci_push_main.sh must bring its own happy-path files into a sparse checkout.

Market Risk Components keeps a partial clone at $RUNNER_TEMP/ssi-source and
widens it to the push helper only. The helper now runs
audit_fund_letter_exposure.py before every commit, so that file has to be
in the checkout or the publish step dies with Errno 2 and the fallback JSON
never lands. The same file list is the contract for every other workflow
that names ci_push_main.sh inside a sparse-checkout pattern.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PUSH = ROOT / "_system" / "scripts" / "ci_push_main.sh"
WORKFLOWS = ROOT / ".github" / "workflows"

EXPECTED = (
    "_system/scripts/audit_fund_letter_exposure.py",
    "_system/scripts/compact_dated_artifacts.py",
    "_system/scripts/atomic_io.py",
    "dashboard/private-assets.json",
)


def dependency_paths() -> list[str]:
    text = PUSH.read_text(encoding="utf-8")
    match = re.search(r"PUSH_DEPENDENCY_PATHS=\((.*?)\)", text, re.S)
    assert match, "PUSH_DEPENDENCY_PATHS is missing from ci_push_main.sh"
    return re.findall(r"[A-Za-z0-9_./-]+\.(?:py|json)", match.group(1))


def sparse_blocks_that_name_the_helper(text: str) -> list[str]:
    blocks: list[str] = []
    lines = text.splitlines(keepends=True)
    for index, line in enumerate(lines):
        if not re.match(r"^[ \t]*sparse-checkout:[ \t]*\|[ \t]*$", line.rstrip("\n")):
            continue
        key_indent = len(line) - len(line.lstrip(" "))
        body_lines: list[str] = []
        for nxt in lines[index + 1 :]:
            if nxt.strip() == "":
                body_lines.append(nxt)
                continue
            content_indent = len(nxt) - len(nxt.lstrip(" "))
            if content_indent <= key_indent:
                break
            body_lines.append(nxt)
        body = "".join(body_lines)
        if "ci_push_main.sh" in body:
            blocks.append(body)
    for match in re.finditer(
        r"sparse-checkout (?:add|set)(?: \\\n| [^\n]*\\\n)((?:[ \t]+.+\\\n)*[ \t]+[^\n]+)",
        text,
    ):
        body = match.group(0)
        if "ci_push_main.sh" in body:
            blocks.append(body)
    return blocks


def test_dependency_list_covers_the_audit_and_what_it_reads():
    assert dependency_paths() == list(EXPECTED)
    text = PUSH.read_text(encoding="utf-8")
    body = text.split("ci_push_main()", 1)[1]
    assert body.index("materialize_push_dependencies") < body.index(
        "audit_fund_letter_exposure.py --staged --strict"
    )


def test_narrow_sparse_checkouts_list_every_push_dependency():
    named = []
    for path in sorted(WORKFLOWS.glob("*.yml")):
        blocks = sparse_blocks_that_name_the_helper(path.read_text(encoding="utf-8"))
        for block in blocks:
            named.append(path.name)
            normalized = block.replace("\\", " ")
            for dep in EXPECTED:
                assert dep in normalized or f"/{dep}" in normalized, f"{path.name} omits {dep}"
    assert named == ["contract-backfill-continue.yml", "market-risk-components.yml"]


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)


def _init_repo(repo: Path) -> None:
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "test")
    for relative in EXPECTED:
        path = repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(relative + "\n", encoding="utf-8")
    (repo / "README").write_text("readme\n", encoding="utf-8")
    (repo / "notes").mkdir()
    (repo / "notes" / "a.txt").write_text("note\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "seed")


def _materialize(repo: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "bash",
            "-c",
            "set -euo pipefail\n"
            'cd "$1"\n'
            "CI_PUSH_SOURCING=1 source \"$2\"\n"
            "materialize_push_dependencies\n",
            "bash",
            str(repo),
            str(PUSH),
        ],
        check=False,
        capture_output=True,
        text=True,
    )


def test_materialize_restores_dependencies_in_cone_and_non_cone(tmp_path: Path):
    for mode, init, narrow in (
        ("nocon", ["sparse-checkout", "init", "--no-cone"], ["sparse-checkout", "set", "README"]),
        ("cone", ["sparse-checkout", "init", "--cone"], ["sparse-checkout", "set", "notes"]),
    ):
        repo = tmp_path / mode
        _init_repo(repo)
        _git(repo, *init)
        _git(repo, *narrow)
        assert not (repo / EXPECTED[0]).exists()
        result = _materialize(repo)
        assert result.returncode == 0, result.stderr
        for relative in EXPECTED:
            assert (repo / relative).read_text(encoding="utf-8") == relative + "\n"
        assert (repo / "README").is_file() or (repo / "notes" / "a.txt").is_file()


def test_materialize_is_a_no_op_when_the_checkout_is_not_sparse(tmp_path: Path):
    repo = tmp_path / "full"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "test")
    (repo / "README").write_text("readme\n", encoding="utf-8")
    _git(repo, "add", "README")
    _git(repo, "commit", "-m", "seed")
    result = _materialize(repo)
    assert result.returncode == 0, result.stderr
    assert not (repo / EXPECTED[0]).exists()


def test_rebase_split_summary_never_opens_sealed_company_inputs(tmp_path):
    import os
    import shutil
    import sys

    shell = shutil.which("bash")
    if os.name == "nt":
        shell = str(Path(shutil.which("git")).parents[1] / "bin" / "bash.exe")

    def git(*args):
        return subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    folder = tmp_path / "dashboard/data"
    folder.mkdir(parents=True)
    script = tmp_path / "_system/scripts"
    script.mkdir(parents=True)
    (script / "ci_push_main.sh").write_bytes(PUSH.read_bytes().replace(b"\r\n", b"\n"))
    (script / "build_reverse_splits_dashboard.py").write_text(
        "import sys\nfrom pathlib import Path\nassert sys.argv[1:] == ['--summary-only']\n"
        "Path('dashboard/data/reverse_splits.json').write_text(Path('ledger').read_text())\n")
    (script / "build_dashboard_data.py").write_text("raise RuntimeError('sealed inputs')\n")
    git("init", "-b", "main")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.org")
    summary = folder / "reverse_splits.json"
    for step in ["base", "activist", "upstream"]:
        if step == "activist":
            git("switch", "-c", "scan")
            (folder / "activist_feed.json").write_text("updated")
        if step == "upstream":
            git("switch", "main")
            (tmp_path / "ledger").write_text("new ledger")
        summary.write_text(step)
        git("add", ".")
        git("commit", "-m", step)
    git("switch", "scan")
    assert subprocess.run(["git", "rebase", "main"], cwd=tmp_path, capture_output=True).returncode
    subprocess.run([shell, "-c", "source _system/scripts/ci_push_main.sh && try_resolve_rebase_conflicts"],
                   cwd=tmp_path, env={**os.environ, "PYTHON": Path(sys.executable).as_posix()}, check=True)
    assert summary.read_text() == "new ledger"
    assert (folder / "activist_feed.json").read_text() == "updated"
    assert not git("status", "--porcelain").stdout


def test_split_summary_requires_a_verified_ledger_and_skips_directory_copies(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "_system/scripts"))
    import build_reverse_splits_dashboard as dashboard
    source = tmp_path / "ledger"
    source.mkdir()
    (source / "net_edge_research_v3.json").write_text("{}")
    path = tmp_path / "data/reverse_splits.json"
    payload = {"health": {"structural_errors": ["bad ledger"]}, "ledger": {"exported_at": "2026-12-16"}}
    monkeypatch.setattr(dashboard, "build", lambda **kwargs: payload)
    args = ["--summary-only", "--ledger-dir", str(source), "--out", str(path)]
    assert dashboard.main(args) != 0
    assert not path.exists()
    payload["health"]["structural_errors"] = []
    assert dashboard.main(args) == 0
    assert path.is_file()
    assert not (path.parent / "shorts_net_edge_v3.json").exists()
