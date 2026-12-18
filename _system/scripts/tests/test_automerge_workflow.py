"""Contract tests for .github/workflows/marvin-pr-automerge.yml.

Each test pins one failure seen in production (run IDs in the docstrings) to
the property of the workflow file that prevents it.
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = ROOT / ".github" / "workflows" / "marvin-pr-automerge.yml"


def load() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def step(job: dict, name_fragment: str) -> dict:
    matches = [s for s in job["steps"] if name_fragment in str(s.get("name", ""))]
    assert len(matches) == 1, f"expected one step named like {name_fragment!r}, got {[s.get('name') for s in matches]}"
    return matches[0]


def step_index(job: dict, name_fragment: str) -> int:
    return next(i for i, s in enumerate(job["steps"]) if name_fragment in str(s.get("name", "")))


def test_the_squash_is_pinned_to_one_sha():
    """PRs #1017 and #1021 were squashed at heads no gate had seen."""
    merge = load()["jobs"]["merge"]
    assert "needs.gate.outputs.head_sha" in merge["env"]["GATED_SHA"]
    assert "needs.code-gate.outputs.head_sha" in merge["env"]["GATED_SHA"]
    squash = step(merge, "Squash merge and delete branch")
    assert '-f sha="$MERGE_SHA"' in squash["run"]
    assert 'MERGE_SHA="$GATED_SHA"' in squash["run"]
    assert 'steps.resolve.outputs.generated_only' in squash["run"]
    assert 'steps.resolve.outputs.pushed_sha' in squash["run"]
    # The merge job only runs for a SHA a gate actually handed over.
    assert "needs.gate.outputs.head_sha != ''" in merge["if"]
    assert "needs.code-gate.outputs.head_sha != ''" in merge["if"]


def test_a_research_conflict_resolution_is_not_merged_in_the_same_run():
    """Run 35948543025 pushed a resolution at 03:07:46 and squashed it at 03:08:00.

    A generated-file resolution is the exception: the gated SHA's checks still
    cover the research tree. A research-file conflict still waits for CI.
    """
    merge = load()["jobs"]["merge"]
    resolve = step(merge, "Resolve merge conflicts")["run"]
    assert '--expected-sha "$GATED_SHA"' in resolve
    assert "--github-output" in resolve
    assert 'grep -qx "pushed=false"' in resolve and 'grep -qx "head_moved=false"' in resolve
    assert 'grep -qx "generated_only=true"' in resolve
    verify_if = step(merge, "Verify every check")["if"]
    assert "steps.resolve.outputs.proceed == 'true'" in verify_if
    assert "steps.resolve.outputs.generated_only == 'true'" in verify_if
    retrigger = step(merge, "Re-trigger Research quality")
    assert "steps.resolve.outputs.pushed == 'true'" in retrigger["if"]
    assert "steps.resolve.outputs.generated_only != 'true'" in retrigger["if"]
    for later in ("Ensure mergeable", "Squash merge"):
        assert step(merge, later)["if"] == "steps.verify.outputs.green == 'true'", later
    for later in ("Verify every check", "Ensure mergeable", "Squash merge"):
        assert "resolve_marvin_pr_conflicts.py" not in step(merge, later)["run"], later
    # Red checks still stop the shortcut, and the new head is not left unchecked.
    blocked = step(merge, "blocked generated-file shortcut")
    assert "failure()" in blocked["if"]
    assert "generated_only == 'true'" in blocked["if"]
    assert "event_type=research-quality-pr" in blocked["run"]


def test_a_resolver_push_retriggers_research_quality():
    """A GITHUB_TOKEN push starts no pull_request workflow (#989, #1017,
    #1021, #1073). Dispatch Research quality via repository_dispatch, which
    this token may start and which adds no Actions button. If the dispatch
    fails, the note still tells a person how to re-trigger by hand."""
    merge = load()["jobs"]["merge"]
    note = step(merge, "Re-trigger Research quality")
    assert note["if"] == "steps.resolve.outputs.pushed == 'true' && steps.resolve.outputs.generated_only != 'true'"
    assert "steps.resolve.outputs.pushed_sha" in note["env"]["PUSHED_SHA"]
    assert "event_type=research-quality-pr" in note["run"]
    assert 'client_payload[pr]=${PR}' in note["run"]
    assert 'client_payload[sha]=${PUSHED_SHA}' in note["run"]
    assert "automerge_comment.py" in note["run"] and "${PUSHED_SHA}" in note["run"]
    assert "Push any commit to this branch, or close and reopen the PR" in note["run"]
    assert "--method PUT" not in note["run"]


def test_gate_concurrency_does_not_cancel_the_twin_run():
    """PR #1022: Research quality was green, and the workflow_run retry
    cancelled the in-progress gate. Nothing queued behind it, so the PR stayed
    open."""
    jobs = load()["jobs"]
    for name in ("gate", "code-gate"):
        assert jobs[name]["concurrency"]["cancel-in-progress"] is False, name


def test_checks_still_pending_leave_a_note_instead_of_failing():
    merge = load()["jobs"]["merge"]
    verify = step(merge, "Verify every check")["run"]
    assert "--wait-seconds 1500 --poll-seconds 30 || CODE=$?" in verify
    assert '0) echo "green=true"' in verify and '3) echo "pending=true"' in verify
    assert '*) exit "$CODE"' in verify
    note = step(merge, "still pending")
    assert note["if"] == "steps.verify.outputs.pending == 'true'"
    assert "::warning title=Automerge is waiting" in note["run"]
    assert "automerge_comment.py" in note["run"]


def test_python_tests_completing_is_a_retry():
    on = load().get("on") or load().get(True)
    # Every workflow that can gate a code PR re-invokes the one-shot gate on
    # completion; Python tests completing is the original retry (PR #876 era).
    assert on["workflow_run"]["workflows"] == [
        "Research quality", "Python tests", "CI bootstrap smoke",
        "LLM Workflow Governance", "Energy model tests",
        "Filing Sentinel gold set", "Agent context", "Underwriting contract validation",
    ]


def test_every_check_on_the_gated_sha_is_verified_before_the_squash():
    merge = load()["jobs"]["merge"]
    verify = step(merge, "Verify every check")
    assert "verify_pr_checks.py" in verify["run"]
    assert '--sha "$GATED_SHA"' in verify["run"]
    assert '--require-workflow "Research quality"' in verify["run"]
    assert '--exclude-workflow "Auto - Agent PR Merge"' in verify["run"]
    assert step_index(merge, "Verify every check") < step_index(merge, "Squash merge")


def test_provenance_is_read_at_the_pinned_sha_not_the_branch_name():
    """AM2 (run 36045846504): the twin run read ?ref=<branch> after the branch
    was deleted and failed with HTTP 404."""
    gate = load()["jobs"]["gate"]
    provenance = step(gate, "Verify immutable agent provenance")
    assert "?ref=$SHA" in provenance["run"]
    assert "HEAD_REF" not in provenance["run"]
    assert "steps.head.outputs.sha" in provenance["env"]["SHA"]
    wait = step(gate, "Wait for Research quality")
    assert "steps.head.outputs.sha" in wait["run"]
    assert "--rerun-on-cancelled" in wait["run"]
    assert '--pr "$PR"' in wait["run"]
    assert "steps.validated.outputs.sha" in gate["outputs"]["head_sha"]
    code = step(load()["jobs"]["code-gate"], "Wait for every check")["run"]
    assert "cancelled)" in code
    assert "latest check run still cancelled" in code
    assert '*) FAILED="$FAILED $NAME($CONCLUSION)"' in code


def test_pr_state_is_rechecked_before_every_side_effect():
    """The twin run commented "Automerge is blocked" on merged PRs #1013, #1018
    and #1020."""
    jobs = load()["jobs"]
    first_gate_step = jobs["gate"]["steps"][0]
    assert "--json state" in first_gate_step["run"]
    # notify comments through automerge_comment.py, which skips a PR that is
    # no longer open (test_automerge_comment.py).
    notify = step(jobs["notify"], "Comment the blocking reason")["run"]
    assert "automerge_comment.py" in notify and "--method" not in notify
    squash = step(jobs["merge"], "Squash merge")["run"]
    assert squash.index("--json state") < squash.index("--method PUT")
    assert "merge=false" in step(jobs["merge"], "Skip unless the PR is still open")["run"]


def test_a_dispatch_completion_finds_the_pr_from_the_run_title():
    """repository_dispatch records head_sha as main. The run title carries
    the PR number; the job log is only the fallback."""
    resolve = step(load()["jobs"]["resolve-pr"], "Resolve PR number")
    assert resolve["env"]["RUN_TITLE"] == "${{ github.event.workflow_run.display_title }}"
    assert "research-quality-pr" in resolve["run"]
    assert "AUTOMERGE_PR" in resolve["run"]


def test_workflow_run_ignores_push_and_schedule_on_main():
    """Research quality also runs on push and on a schedule against main.
    A repository_dispatch is the conflict-resolver's re-trigger and must count."""
    condition = load()["jobs"]["resolve-pr"]["if"]
    assert "github.event.workflow_run.event == 'pull_request'" in condition
    assert "github.event.workflow_run.event == 'repository_dispatch'" in condition
    assert "github.event.workflow_run.conclusion == 'success'" in condition
    assert "schedule" not in condition
    assert "'push'" not in condition


def test_validators_and_resolver_run_from_the_base_branch():
    jobs = load()["jobs"]
    for job_name in ("gate", "merge"):
        checkout = next(s for s in jobs[job_name]["steps"] if str(s.get("uses", "")).startswith("actions/checkout"))
        assert checkout["with"]["ref"] == "${{ github.event.repository.default_branch }}", job_name
        # Blobless and sparse: the old full-tree checkout took 10-13 minutes,
        # which is the window the twin-run race lived in.
        assert checkout["with"]["filter"] == "blob:none", job_name
        assert "/_system/scripts/" in checkout["with"]["sparse-checkout"], job_name


def test_code_lane_gate_pins_one_sha():
    code_gate = load()["jobs"]["code-gate"]
    script = step(code_gate, "Wait for every check")["run"]
    # The SHA is read once, before the loop, and handed to the merge job.
    assert script.index("SHA=$(gh pr view") < script.index("while :; do")
    assert re.search(r'echo "sha=\$SHA" >> "\$GITHUB_OUTPUT"', script)
    assert "steps.checks.outputs.sha" in code_gate["outputs"]["head_sha"]


def test_drafts_are_marked_ready_before_the_gate_waits_on_ci():
    resolve = step(load()["jobs"]["resolve-pr"], "Resolve PR number")
    assert 'gh pr ready "$PR"' in resolve["run"]
    assert resolve["run"].index('gh pr ready "$PR"') < resolve["run"].index('echo "eligible=true"')


def test_data_guard_materializes_desk_briefs_inside_the_sparse_checkout():
    """PR #1225: `core.sparseCheckout=false` left schema.json unwritten on
    git 2.55, and `|| true` hid the checkout error. The checker then died
    before it could read the brief."""
    data_guard = load()["jobs"]["data-guard"]
    checkout = next(s for s in data_guard["steps"] if str(s.get("uses", "")).startswith("actions/checkout"))
    assert checkout["with"]["ref"] == "${{ github.event.repository.default_branch }}"
    fetch = step(data_guard, "Fetch the PR head data paths")["run"]
    assert "git sparse-checkout add --skip-checks" in fetch
    assert "_system/data/desk_briefs/" in fetch
    assert "/dashboard/data/desk_briefs.json" in fetch
    assert "overlay dashboard/data/desk_briefs.json" in fetch
    assert "|| true" not in fetch
    assert 'test -f _system/data/desk_briefs/schema.json' in fetch
    assert "brief-inputs.txt" in fetch


def test_merge_jobs_stay_serialized_on_one_lock():
    merge = load()["jobs"]["merge"]
    assert merge["concurrency"]["group"] == "agent-automerge-main"
    assert merge["concurrency"]["cancel-in-progress"] is False
