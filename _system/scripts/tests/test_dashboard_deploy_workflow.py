"""Structure of the dashboard deploy workflow and its Cloudflare action.

Text checks live in _system/scripts/test_workflow_run_deploy_gate.py (they run
in a PyYAML-free CI job); these parse the YAML so a malformed file or a
mis-wired output cannot pass on a lucky substring.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = ROOT / ".github" / "workflows" / "dashboard-pages.yml"
ACTION = ROOT / ".github" / "actions" / "deploy-cloudflare-dashboard" / "action.yml"

# A repo path as a shell word: not the tail of another path ("../dashboard",
# "$RUNNER_TEMP/..."), and not something the job itself creates at runtime.
REPO_PATH = re.compile(
    r"(?<![\w$./-])((?:_system|\.github|dashboard)/[A-Za-z0-9_.\-/\[\]]+)"
)
CREATED_AT_RUNTIME = ("node_modules", "/generated", "_cf_project")


@pytest.mark.parametrize("action", ["publish-dashboard", "deploy-cloudflare-dashboard"])
def test_release_checkout_includes_holdings_archive(action):
    # stage_investor_history reads public-holdings and the letters corpus
    # independently of the investor history checkpoint and publication manifest.
    steps = load(ACTION.parents[1] / action / "action.yml")["runs"]["steps"]
    checkout = next(s for s in steps if s.get("uses") == "./.github/actions/checkout-vault")
    options = checkout.get("with", {})
    if str(options.get("publication-only", "false")).lower() != "false":
        paths = options.get("extra-paths", "").splitlines()
        assert "/dashboard-private/public-holdings/" in paths
        assert "/superinvestor-letters/" in paths


def load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_public_quotes_cover_monday_through_friday_on_cloudflare():
    # Workers starts its numeric week on Sunday. Use names to include Friday.
    steps = load(ACTION)["runs"]["steps"]
    worker = next(s["run"] for s in steps if "market-risk-ingest-worker.js" in s.get("run", ""))
    assert 'triggers: {crons: ["*/5 13-21 * * mon-fri"]}' in worker


def test_deployment_materializes_only_the_pinned_checkpoint():
    steps = load(ACTION)["runs"]["steps"]
    checkout = next(
        s for s in steps if s.get("name") == "Checkout private snapshots for deployment"
    )
    assert str(checkout["with"]["include-investor-history"]).lower() == "false"
    script = next(
        s["run"]
        for s in steps
        if s.get("name") == "Build Cloudflare-safe dashboard artifact"
    )
    assert "investor_history_checkpoint.py materialize" in script
    assert "--public-receipt dashboard/data/holdings/archive_receipt.json" in script
    assert "--historical-filers _system/reference/investors/historical_filers.json" in script
    assert "sparse-checkout add /dashboard-private/investor-history/" not in script
    assert (
        script.index("stage_company_research.py --hardlink")
        < script.index("release_deploy_workspace.py")
        < script.index("investor_history_checkpoint.py materialize")
    ), "Release reproducible inputs only after staging and before archive expansion"


def shape(key: str) -> str:
    return re.sub(r"\$\{\{.*?\}\}", "*", key)


def steps_of(path: Path) -> list[tuple[str, dict]]:
    data = load(path)
    if path == ACTION:
        return [("action", step) for step in data["runs"]["steps"]]
    return [
        (name, step)
        for name, job in data["jobs"].items()
        for step in job.get("steps") or []
    ]


def run_blocks() -> list[tuple[str, str]]:
    blocks = []
    for path in (ACTION, WORKFLOW):
        for where, step in steps_of(path):
            if "run" in step:
                blocks.append(
                    (
                        f"{path.name} {where}: {step.get('name') or step.get('id') or '?'}",
                        step["run"],
                    )
                )
    assert len(blocks) > 10
    return blocks


def test_no_run_block_contains_a_literal_backslash_n():
    # 2026-09-25: "tests \n          _system/..." reached action.yml where a
    # line continuation was meant; bash passed "n" to pytest and every deploy
    # died at the Verify step, before D1 and Pages.
    for where, script in run_blocks():
        assert "\\n" not in script, f"{where}: literal backslash-n in a run block"


def test_every_repo_path_a_run_block_names_exists():
    checked = 0
    for where, script in run_blocks():
        for token in REPO_PATH.findall(script):
            token = token.rstrip("/.")
            if any(marker in token for marker in CREATED_AT_RUNTIME):
                continue
            assert (ROOT / token).exists(), f"{where}: {token} does not exist"
            checked += 1
    assert checked >= 10


def test_every_local_action_exists():
    for path in (ACTION, WORKFLOW):
        for where, step in steps_of(path):
            uses = str(step.get("uses", ""))
            if uses.startswith("./"):
                assert (ROOT / uses[2:] / "action.yml").is_file(), (
                    f"{path.name} {where}: {uses}"
                )


def test_verify_step_runs_pytest_on_real_targets():
    verify = next(
        step
        for _where, step in steps_of(ACTION)
        if str(step.get("name", "")).startswith("Verify Cloudflare boundary")
    )
    # Word-split the way bash will: continuations join, quotes and escapes
    # resolve. A stray "\n" becomes the target "n" here, as it did in CI.
    script = verify["run"].replace("\\\n", " ")
    commands = [shlex.split(line, comments=True) for line in script.splitlines()]
    pytest_words = next(
        words for words in commands if words[:3] == ["python", "-m", "pytest"]
    )
    targets = [word for word in pytest_words[3:] if not word.startswith("-")]
    assert "_system/scripts/tests/test_dashboard_deploy_workflow.py" in targets
    for target in targets:
        assert (ROOT / target).exists(), f"pytest target {target!r} does not exist"
    pip_words = next(
        words for words in commands if words[:4] == ["python", "-m", "pip", "install"]
    )
    assert "pyyaml" in pip_words, "without PyYAML this file's checks would skip in CI"


def test_no_job_uses_always():
    for name, job in load(WORKFLOW)["jobs"].items():
        assert "always()" not in str(job.get("if", "")), name
        for step in job.get("steps") or []:
            assert "always()" not in str(step.get("if", "")), (
                f"{name}: {step.get('name')}"
            )


def test_every_gate_lookup_has_a_matching_save():
    jobs = load(WORKFLOW)["jobs"]
    lookups, prefixes, saves = set(), set(), set()
    for job in jobs.values():
        for step in job.get("steps") or []:
            uses = str(step.get("uses", ""))
            with_ = step.get("with") or {}
            if uses.startswith("actions/cache/restore"):
                if with_.get("restore-keys"):
                    # "Newest entry under a prefix": never an exact hit.
                    assert "github.run_id" in with_["key"]
                    prefixes.add((with_["path"], str(with_["restore-keys"]).strip()))
                else:
                    assert with_["lookup-only"] is True
                    lookups.add((with_["path"], shape(with_["key"])))
            elif uses.startswith("actions/cache/save"):
                saves.add((with_["path"], shape(with_["key"])))
    # Same path string on both sides: it is part of the cache version.
    prefixed = ("dashboard-deploy-last-v1-", "dashboard-deploy-shipped-v1-")
    exact_saves = {(path, key) for path, key in saves if not key.startswith(prefixed)}
    assert lookups == exact_saves
    assert prefixes == {
        (".deploy-gate-last", "dashboard-deploy-last-v1-"),
        (".deploy-gate-shipped", "dashboard-deploy-shipped-v1-"),
    }
    for path, prefix in prefixes:
        assert any(p == path and key.startswith(prefix) for p, key in saves), prefix
    assert {path for path, _ in lookups} == {".deploy-gate-marker"}


def test_build_steps_after_the_recheck_are_gated():
    steps = load(WORKFLOW)["jobs"]["build"]["steps"]
    ids = [step.get("id") for step in steps]
    proceed = ids.index("proceed")
    for step in steps[proceed + 1 :]:
        assert "steps.proceed.outputs.should_deploy == 'true'" in str(
            step.get("if", "")
        ), step.get("name")


def test_a_superseded_build_runs_nothing_after_the_stand_down():
    build = load(WORKFLOW)["jobs"]["build"]
    assert build["concurrency"] == {
        "group": "dashboard-deploy",
        "cancel-in-progress": False,
        "queue": "max",
    }
    steps = build["steps"]
    ids = [step.get("id") for step in steps]
    supersede = ids.index("supersede")
    assert supersede == 1, "stand down right after the bootstrap checkout"
    assert "workflow_run_deploy_gate.py superseded" in steps[supersede]["run"]
    assert "if" not in steps[supersede]
    proceed = ids.index("proceed")
    for step in steps[supersede + 1 : proceed + 1]:
        assert "steps.supersede.outputs.superseded != 'true'" in str(step.get("if", "")), (
            step.get("name") or step.get("uses")
        )
    # Everything after the decision already waits on should_deploy, which a
    # skipped decision leaves empty.
    for step in steps[proceed + 1 :]:
        assert "steps.proceed.outputs.should_deploy == 'true'" in str(step.get("if", ""))


def test_action_outputs_come_from_the_d1_step():
    action = load(ACTION)
    ids = {step.get("id") for step in action["runs"]["steps"]}
    assert "d1" in ids
    for name in (
        "d1_deferred",
        "d1_deferred_stages",
        "d1_deferred_reason",
        "d1_utc_date",
        "d1_pruned_today",
        "d1_rows_read",
        "d1_rows_written",
    ):
        assert action["outputs"][name]["value"] == f"${{{{ steps.d1.outputs.{name} }}}}"
    workflow_uses = load(WORKFLOW)["jobs"]["build"]["steps"]
    deploy = next(step for step in workflow_uses if step.get("id") == "cloudflare")
    assert set(deploy["with"]) <= set(action["inputs"])


def test_d1_stage_runs_before_the_pages_deploy():
    names = [step["name"] for step in load(ACTION)["runs"]["steps"]]
    assert names.index(
        "Apply D1 schema and synchronize current dashboard state"
    ) < names.index("Deploy Cloudflare Pages")

def test_maintenance_targets_the_same_database_and_never_displaces_pages():
    deploy = load(WORKFLOW)["jobs"]["build"]
    workflow = load(WORKFLOW.with_name("dashboard-d1-maintenance.yml"))
    events = workflow.get("on", workflow.get(True))
    assert set(events) == {"schedule"}

    maintenance = workflow["jobs"]["maintenance"]
    assert maintenance["environment"] == deploy["environment"]["name"]
    assert maintenance["concurrency"] == deploy["concurrency"]
    assert maintenance["concurrency"]["queue"] == "max"
    sync = next(step for step in maintenance["steps"] if step.get("id") == "d1")
    pages = next(step for step in deploy["steps"] if step.get("id") == "cloudflare")
    assert sync["env"]["DATABASE_NAME"] == pages["with"]["database-name"]
    assert "d1_maintenance.py" in sync["run"]

    all_steps = load(ACTION)["runs"]["steps"]
    resources = next(step for step in all_steps if step.get("id") == "resources")
    assert "d1 create" not in resources["run"]


def test_fund_letters_binding_is_optional_pages_only_and_uses_canonical_migrations():
    workflow = load(WORKFLOW)
    pages = next(step for step in workflow["jobs"]["build"]["steps"] if step.get("id") == "cloudflare")
    assert "vars.CLOUDFLARE_FUND_LETTERS_D1_DATABASE" in pages["with"]["fund-letters-database-name"]

    action = load(ACTION)
    assert action["inputs"]["fund-letters-database-name"]["default"] == ""
    steps = action["runs"]["steps"]
    resources = next(step["run"] for step in steps if step.get("id") == "resources")
    page_config, worker_config = resources.split("> _cf_project/wrangler.jsonc", 1)
    assert 'binding: "FUND_LETTERS_DB"' in page_config
    assert 'binding: "FUND_LETTERS_DB"' not in worker_config
    assert "_fund_letter*.sql" in resources
    assert 'if [ -z "$FUND_LETTERS_DATABASE_ID" ]' in resources
    assert '[ "$FUND_LETTERS_DATABASE_ID" = "$DATABASE_ID" ]' in resources

    maintenance = load(WORKFLOW.with_name("dashboard-d1-maintenance.yml"))
    letters = next(step for step in maintenance["jobs"]["maintenance"]["steps"] if step.get("name") == "Check dedicated Fund Letters capacity")
    assert "--check" in letters["run"]
    assert "vars.CLOUDFLARE_FUND_LETTERS_D1_DATABASE" in letters["env"]["DATABASE_NAME"]


def test_cutover_holds_the_original_boundary_and_both_staged_bindings(tmp_path):
    from hashlib import sha256
    import json
    from runpy import run_path

    check = run_path(str(ACTION.with_name("d1_cutover_guard.py")))
    project = tmp_path / "_cf_project"
    project.mkdir()
    guard = {
        "source_id": "00000001-0001-4001-8001-000000000001",
        "dashboard_id": "00000002-0001-4001-8001-000000000001",
        "fund_letters_id": "00000003-0001-4001-8001-000000000001",
        "source_bookmark_sha256": sha256(b"stable").hexdigest(),
    }
    dashboard = {"binding": "DB", "database_id": guard["dashboard_id"]}
    letters = {"binding": "FUND_LETTERS_DB", "database_id": guard["fund_letters_id"]}
    (project / "wrangler.jsonc").write_text(json.dumps({"d1_databases": [dashboard, letters]}))
    (project / "wrangler.market-risk.jsonc").write_text(json.dumps({"d1_databases": [dashboard]}))
    for directory in (tmp_path / "dashboard/cloudflare/migrations", project / "fund-letters-migrations"):
        directory.mkdir(parents=True)
        (directory / "0001_setup.sql").touch()

    def request(path, body=None):
        if path == guard["source_id"] + "/time_travel/bookmark":
            return {"bookmark": "stable"}
        assert body == {"sql": "SELECT name FROM d1_migrations ORDER BY id"}
        return [{"results": [{"name": "0001_setup.sql"}]}]

    assert check["verify"](guard, project, True, request) is None

    def changed(path):
        return {"bookmark": "new-committed-source-state"}

    with pytest.raises(check["CutoverError"], match="original D1 changed"):
        check["verify"](guard, project, False, changed)
    (project / "wrangler.market-risk.jsonc").write_text(json.dumps({"d1_databases": [letters]}))
    with pytest.raises(check["CutoverError"], match="market-risk Worker"):
        check["verify"](guard, project, True, request)

    names = [step.get("name") for step in load(ACTION)["runs"]["steps"]]
    assert names.index("Verify staged split databases and the original D1 boundary") < names.index(
        "Configure private Pages secrets and deploy signed market-risk ingest Worker"
    )
    assert names.index("Recheck the original D1 before switching Pages") < names.index("Deploy Cloudflare Pages")


def test_cutover_accepts_a_maintenance_bookmark_only_for_an_identical_stable_export():
    from hashlib import sha256
    from runpy import run_path

    check = run_path(str(ACTION.with_name("d1_cutover_guard.py")))
    source = "00000001-0001-4001-8001-000000000001"
    original_bookmark = sha256(b"old").hexdigest()
    receipt = {"sha256": sha256(b"source").hexdigest(), "bytes": 6}
    bundle = {**receipt}
    calls = []

    def matches(bookmarks):
        current = iter(bookmarks)

        def request(path):
            if path == source:
                return {"uuid": source, "name": "single-stock-investments"}
            assert path == f"{source}/time_travel/bookmark"
            return {"bookmark": next(current)}

        def export(name):
            assert name == "single-stock-investments"
            calls.append(name)
            return bundle

        return check["source_unchanged"](source, original_bookmark, receipt, request, export)

    assert matches(["old"])
    assert not calls
    assert matches(["maintenance", "maintenance"])
    assert len(calls) == 1
    assert not matches(["maintenance", "changed-during-export"])
    bundle["sha256"] = sha256(b"changed").hexdigest()
    assert not matches(["maintenance", "maintenance"])
