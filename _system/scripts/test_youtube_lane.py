#!/usr/bin/env python3
"""How the YouTube lane reports its two pushes to the scheduler.

From 2026-09-21 to 2026-09-23 every scheduled run logged "vault push failed"
and exited 0. Four untracked letters in the research vault collided with an
upstream ingest, `git pull --rebase` refused to check out over them, and three
days of corpus commits sat unpushed on the workstation while the task read
green. The log kept only the command that failed, not git's reason.

The push tests use real throwaway repositories, as test_vault_git does: the
failure is a specific git refusal, and a mocked git would only restate it.
"""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import youtube_lane as lane  # noqa: E402
from vault_git import LOCK_NAME  # noqa: E402

MESSAGE = "chore(videos): transcript refresh 2026-09-23T14:15:12Z"
LETTERS = [f"letters/Eaglestone/letter{i}.pdf" for i in range(1, 5)]


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True,
                          capture_output=True, text=True).stdout.strip()


def _configure(repo: Path) -> None:
    for key, value in (("user.email", "t@example.com"), ("user.name", "t"),
                       ("commit.gpgsign", "false"), ("core.autocrlf", "false"),
                       ("core.longpaths", "true")):
        _git(repo, "config", key, value)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


class PushVaultTests(unittest.TestCase):
    """push_vault against a vault clone and the origin it pushes to."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.origin = self.base / "origin.git"
        self.vault = self.base / "vault"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        _git(self.origin, "config", "core.longpaths", "true")
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.vault)], check=True)
        _configure(self.vault)
        _git(self.vault, "remote", "add", "origin", str(self.origin))
        _write(self.vault / "videos" / "insights.json", "{}\n")
        _git(self.vault, "add", "-A")
        _git(self.vault, "commit", "-qm", "seed")
        _git(self.vault, "push", "-q", "origin", "main")

        self.lines: list[str] = []
        for patch in (mock.patch.object(lane, "videos_root", return_value=self.vault / "videos"),
                      mock.patch.object(lane, "log", side_effect=self.lines.append)):
            patch.start()
            self.addCleanup(patch.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def _upstream(self, message: str, files: dict[str, str]) -> None:
        """Another writer lands a commit on origin, as the vault's ingest does."""
        other = self.base / "other"
        subprocess.run(["git", "clone", "-q", str(self.origin), str(other)], check=True)
        _configure(other)
        for rel, text in files.items():
            _write(other / rel, text)
        _git(other, "add", "-A")
        _git(other, "commit", "-qm", message)
        _git(other, "push", "-q", "origin", "main")

    def _failure(self) -> str:
        return next(line for line in self.lines if line.startswith("vault push failed"))

    def _assert_left_clean(self) -> None:
        """The next writer must find no rebase in progress and no lock held."""
        git_dir = self.vault / ".git"
        for leftover in ("rebase-merge", "rebase-apply", "index.lock", LOCK_NAME):
            self.assertFalse((git_dir / leftover).exists(), leftover)

    def test_nothing_to_commit_is_none_not_a_failure(self):
        self.assertIsNone(lane.push_vault(MESSAGE))
        self.assertIn("vault: nothing to commit", self.lines)

    def test_a_completed_push_is_true(self):
        _write(self.vault / "videos" / "new.txt", "caption\n")
        self.assertIs(lane.push_vault(MESSAGE), True)
        self.assertEqual(_git(self.origin, "log", "-1", "--format=%s", "main"), MESSAGE)

    def test_untracked_files_blocking_the_rebase_fail_the_push_and_say_why(self):
        """2026-09-21..23: untracked letters in the vault, the same paths
        committed upstream by an ingest, and a pull --rebase that refused to
        check out over them."""
        self._upstream("ingest letters", {rel: "upstream\n" for rel in LETTERS})
        for rel in LETTERS:
            _write(self.vault / rel, "local\n")
        _write(self.vault / "videos" / "new.txt", "caption\n")

        self.assertIs(lane.push_vault(MESSAGE), False)

        failure = self._failure()
        self.assertIn("pull --rebase origin main", failure)
        self.assertIn("untracked working tree files would be overwritten", failure)
        self.assertIn(LETTERS[0], failure)
        # Stranded rather than lost: the commit waits locally for the next run,
        # and nobody's untracked files were touched.
        self.assertEqual(_git(self.vault, "log", "-1", "--format=%s"), MESSAGE)
        self.assertEqual(_git(self.origin, "log", "-1", "--format=%s", "main"), "ingest letters")
        self.assertEqual((self.vault / LETTERS[0]).read_text(encoding="utf-8"), "local\n")
        self._assert_left_clean()

    def test_a_rebase_conflict_fails_the_push_names_the_file_and_is_aborted(self):
        self._upstream("rewrite the catalog", {"videos/insights.json": '{"theirs": 1}\n'})
        _write(self.vault / "videos" / "insights.json", '{"ours": 1}\n')

        self.assertIs(lane.push_vault(MESSAGE), False)

        # git names the conflicted file on stdout; stderr only says a commit
        # could not be applied.
        self.assertIn("Merge conflict in videos/insights.json", self._failure())
        self.assertEqual(_git(self.vault, "log", "-1", "--format=%s"), MESSAGE)
        self._assert_left_clean()

    def test_waiting_out_the_lock_is_a_failure_not_a_skip(self):
        _write(self.vault / "videos" / "new.txt", "caption\n")
        timeout = TimeoutError("vault git lock not acquired within 900s")
        with mock.patch.object(lane, "vault_lock", side_effect=timeout):
            self.assertIs(lane.push_vault(MESSAGE), False)
        self.assertIn("lock not acquired", self._failure())

    def test_an_unwind_that_times_out_still_returns(self):
        """The dashboard publish runs after this. On 2026-09-17 a plain `git
        commit` in the vault outlived its 300s timeout; an abort that did the
        same must not escape and take the publish with it."""
        real = lane.run_git

        def git(repo, *args, **kwargs):
            if "pull" in args:
                raise subprocess.CalledProcessError(1, ["git", *args], "", "fatal: unable to access\n")
            if args[:2] == ("rebase", "--abort"):
                raise subprocess.TimeoutExpired(["git", *args], kwargs.get("timeout"))
            return real(repo, *args, **kwargs)

        _write(self.vault / "videos" / "new.txt", "caption\n")
        with mock.patch.object(lane, "run_git", side_effect=git):
            self.assertIs(lane.push_vault(MESSAGE), False)
        self.assertTrue(any(line.startswith("vault unwind failed") for line in self.lines))


class PushMainTests(unittest.TestCase):
    """push_main against a real ops-repo clone and the origin it publishes to.

    On 2026-09-25 videos.json on main advertised 95 videos while 63 stale detail
    shards were committed and 32 had never been added at all: every one of those
    a 404 when clicked. The staging list named three index files and no shard
    directory, so the files a click actually opens were never staged. Separately,
    the worktree had been moved to a wip branch, and `git push origin main`
    pushes the *local branch called main* -- not the commit the lane had just
    made on HEAD -- so two days of work went nowhere while the vault push
    succeeded.
    """

    SHARDS = "dashboard/data/insights/video_details"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.origin = self.base / "origin.git"
        self.repo = self.base / "ops"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        _git(self.origin, "config", "core.longpaths", "true")
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        _configure(self.repo)
        _git(self.repo, "remote", "add", "origin", str(self.origin))
        for rel in lane.MAIN_PATHS:
            _write(self.repo / rel, "{}\n")
        _write(self.repo / self.SHARDS / "kept.json", '{"video_id":"kept"}\n')
        _write(self.repo / self.SHARDS / "dropped.json", '{"video_id":"dropped"}\n')
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-qm", "seed")
        _git(self.repo, "push", "-q", "origin", "main")

        self.lines: list[str] = []
        for patch in (mock.patch.object(lane, "ROOT", self.repo),
                      mock.patch.object(lane, "log", side_effect=self.lines.append)):
            patch.start()
            self.addCleanup(patch.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def _pushed(self, path: str) -> bool:
        return subprocess.run(["git", "cat-file", "-e", f"main:{path}"],
                              cwd=self.origin, capture_output=True).returncode == 0

    def test_a_new_detail_shard_reaches_main(self):
        """The 32 that never got added. A shard the publish step invents must be
        committed, or videos.json names a file the site cannot serve."""
        _write(self.repo / self.SHARDS / "brand-new.json", '{"video_id":"brand-new"}\n')
        self.assertIs(lane.push_main(MESSAGE), True)
        self.assertTrue(self._pushed(f"{self.SHARDS}/brand-new.json"))

    def test_a_shard_that_left_the_corpus_is_removed(self):
        """-A, not a bare add: a rejected video's shard must stop being served."""
        (self.repo / self.SHARDS / "dropped.json").unlink()
        self.assertIs(lane.push_main(MESSAGE), True)
        self.assertFalse(self._pushed(f"{self.SHARDS}/dropped.json"))
        self.assertTrue(self._pushed(f"{self.SHARDS}/kept.json"))

    def test_nothing_outside_the_published_paths_is_staged(self):
        """The reason the list was explicit in the first place: a pull can leave
        anything in this worktree, and none of it is this lane's to publish."""
        _write(self.repo / "_secrets" / "token.env", "SECRET=1\n")
        _write(self.repo / "dashboard" / "data" / "insights" / "letters.json", "[]\n")
        _write(self.repo / self.SHARDS / "brand-new.json", "{}\n")
        self.assertIs(lane.push_main(MESSAGE), True)
        self.assertFalse(self._pushed("_secrets/token.env"))
        self.assertFalse(self._pushed("dashboard/data/insights/letters.json"))

    def test_publishing_from_another_branch_is_refused(self):
        """2026-09-24/25. Committing to HEAD and pushing `main` are only the
        same thing on main, so a named branch elsewhere must decline loudly."""
        _git(self.repo, "checkout", "-q", "-b", "wip/youtube-video-details")
        _write(self.repo / self.SHARDS / "brand-new.json", "{}\n")
        self.assertIs(lane.push_main(MESSAGE), False)
        self.assertTrue(any("not 'main'" in line for line in self.lines), self.lines)
        self.assertEqual(_git(self.origin, "log", "-1", "--format=%s", "main"), "seed")

    def test_a_detached_lane_worktree_publishes_normally(self):
        """lane_worktree.ps1 keeps lane worktrees on a detached FETCH_HEAD so no
        agent's branch switch can move them -- ssi-local-lanes runs that way
        today. Detached is the expected state, not a fault to refuse."""
        _git(self.repo, "checkout", "-q", "--detach")
        _write(self.repo / self.SHARDS / "brand-new.json", "{}\n")
        self.assertIs(lane.push_main(MESSAGE), True)
        self.assertEqual(_git(self.origin, "log", "-1", "--format=%s", "main"), MESSAGE)
        self.assertTrue(self._pushed(f"{self.SHARDS}/brand-new.json"))

    def test_the_commit_just_made_is_the_one_that_lands(self):
        """`push origin main` resolves the local ref by name. Push HEAD so the
        thing published is the thing built, even if a stale local main exists."""
        _write(self.repo / self.SHARDS / "brand-new.json", "{}\n")
        self.assertIs(lane.push_main(MESSAGE), True)
        self.assertEqual(_git(self.origin, "log", "-1", "--format=%s", "main"), MESSAGE)
        self.assertEqual(_git(self.origin, "rev-parse", "main"),
                         _git(self.repo, "rev-parse", "HEAD"))

    def test_nothing_to_commit_is_none_not_a_failure(self):
        self.assertIsNone(lane.push_main(MESSAGE))
        self.assertIn("main: nothing to commit", self.lines)


class SelfUpdateTests(unittest.TestCase):
    """A podcast publish that fails before its commit leaves derived files behind.

    The lane pulls main with an autostash before every publish, and CI rewrites
    the same catalog files and receipt on main. Carrying the lane's copies
    across that pull turns a skipped publish into a stash that cannot be put back.
    """

    EPISODES = "dashboard/data/insights/podcast_episodes"
    CATALOG = "dashboard/data/insights/podcasts.json"
    RECEIPT = "dashboard/private-assets.json"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.origin, self.repo, self.ci = base / "origin.git", base / "lane", base / "ci"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        _configure(self.repo)
        _git(self.repo, "remote", "add", "origin", str(self.origin))
        for rel in (*lane.PODCAST_PATHS, self.RECEIPT):
            _write(self.repo / rel, '{"seed":true}\n')
        _write(self.repo / self.EPISODES / "kept.json", '{"episode_id":"kept"}\n')
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-qm", "seed")
        _git(self.repo, "push", "-q", "origin", "main")
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.ci)], check=True)
        _configure(self.ci)
        for rel in (self.CATALOG, self.RECEIPT):
            _write(self.ci / rel, '{"from":"ci"}\n')
        _git(self.ci, "commit", "-qam", "chore(podcasts): weekly refresh")
        _git(self.ci, "push", "-q", "origin", "main")
        for patch in (mock.patch.object(lane, "ROOT", self.repo), mock.patch.object(lane, "log")):
            patch.start()
            self.addCleanup(patch.stop)

    def test_a_failed_podcast_publish_does_not_strand_the_next_pull(self):
        for rel in (self.CATALOG, self.RECEIPT):
            _write(self.repo / rel, '{"from":"failed lane publish"}\n')
        _write(self.repo / self.EPISODES / "unpublished.json", '{"episode_id":"new"}\n')
        self.assertIs(lane.self_update(), True)
        for rel in (self.CATALOG, self.RECEIPT):
            self.assertEqual((self.repo / rel).read_text(encoding="utf-8"), '{"from":"ci"}\n')
        self.assertFalse((self.repo / self.EPISODES / "unpublished.json").exists())
        self.assertEqual(_git(self.repo, "status", "--porcelain"), "")


class DescribeFailureTests(unittest.TestCase):
    def test_the_reason_survives_a_long_preamble(self):
        preamble = [f" * branch main -> FETCH_HEAD ({i})" for i in range(30)]
        verdict = [
            "error: The following untracked working tree files would be overwritten by checkout:",
            "\tletters/Eaglestone/letter1.pdf",
            "Please move or remove them before you switch branches.",
            "Aborting",
            "error: could not detach HEAD",
        ]
        exc = subprocess.CalledProcessError(1, ["git", "pull", "--rebase", "origin", "main"],
                                            output="", stderr="\n".join(preamble + verdict) + "\n")
        text = lane.describe_failure(exc)
        self.assertTrue(text.startswith("`git pull --rebase origin main` exited 1"))
        for line in verdict:
            self.assertIn(line, text)
        # Bounded, and it is the head that gets dropped.
        self.assertNotIn("(0)", text)
        self.assertLessEqual(len(text.splitlines()), 1 + lane.GIT_TAIL_LINES)

    def test_timeouts_and_os_errors_are_named(self):
        timed_out = subprocess.TimeoutExpired(["git", "commit", "-m", "a message"], 300)
        self.assertEqual(lane.describe_failure(timed_out),
                         "`git commit -m 'a message'` timed out after 300s")
        self.assertEqual(lane.describe_failure(FileNotFoundError("git")), "FileNotFoundError: git")


class ExitCodeTests(unittest.TestCase):
    """The scheduler sees only the exit code. Every push failure must reach it,
    and the vault's must not cost the dashboard its publish."""

    def _run(self, *, vault, published=True, main_push=True, argv=()):
        calls: list[str] = []
        lines: list[str] = []

        def step(name, args, *, required, timeout=None):
            calls.append(name)
            return published if name == "publish" else True

        def push(which, result):
            def fake(message):
                calls.append(which)
                return result
            return fake

        with contextlib.ExitStack() as stack:
            for patch in (
                mock.patch.object(lane, "load_env_file", return_value=0),
                mock.patch.dict(os.environ, {"YOUTUBE_API_KEY": "test"}),
                mock.patch.object(lane, "videos_root", return_value=Path("vault") / "videos"),
                mock.patch.object(lane, "self_update"),
                mock.patch.object(lane, "step", side_effect=step),
                mock.patch.object(lane, "push_vault", side_effect=push("push_vault", vault)),
                mock.patch.object(lane, "push_main", side_effect=push("push_main", main_push)),
                mock.patch.object(lane, "log", side_effect=lines.append),
                mock.patch.object(sys, "argv", ["youtube_lane.py", *argv]),
            ):
                stack.enter_context(patch)
            code = lane.main()
        return code, calls, lines

    def test_exit_code_reflects_both_pushes(self):
        # (vault push, publish succeeded, main push) -> exit code
        cases = {
            (True, True, True): 0,
            (None, True, None): 0,    # a quiet day: nothing to commit anywhere
            (None, True, True): 0,
            (True, True, None): 0,
            (False, True, True): 1,   # the 2026-09-21..23 runs, which exited 0
            (False, True, None): 1,
            (True, True, False): 1,   # the 2026-09-08 run
            (False, True, False): 1,
            (True, False, None): 1,   # publish failed, so main was never pushed
            (False, False, None): 1,
        }
        for (vault, published, main_push), expected in cases.items():
            with self.subTest(vault=vault, published=published, main_push=main_push):
                code, calls, _ = self._run(vault=vault, published=published, main_push=main_push)
                self.assertEqual(code, expected)
                self.assertIn("publish", calls)
                self.assertEqual("push_main" in calls, published)

    def test_a_failed_vault_push_still_publishes_then_fails_the_run(self):
        code, calls, lines = self._run(vault=False, main_push=True)
        self.assertEqual(code, 1)
        self.assertEqual(calls[-3:], ["push_vault", "publish", "push_main"])
        # The last line before exit is what explains a non-zero code in the log.
        self.assertIn("vault push failed", lines[-1])

    def test_no_push_leaves_both_repositories_alone(self):
        code, calls, _ = self._run(vault=False, main_push=False, argv=["--no-push"])
        self.assertEqual(code, 0)
        self.assertNotIn("push_vault", calls)
        self.assertNotIn("push_main", calls)

    def test_the_supervisor_hands_the_lane_code_to_the_scheduler(self):
        """The task runs youtube_supervisor.ps1 with -File, so its exit code is
        what LastTaskResult records. It must be the lane's."""
        ps1 = (SCRIPTS / "youtube_supervisor.ps1").read_text(encoding="utf-8")
        self.assertIn("$code = $LASTEXITCODE", ps1)
        self.assertIn("exit $code", ps1)


class InsightManifestSyncTests(unittest.TestCase):
    def test_sync_patches_podcasts_onto_main_and_counts_mains_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "lane" / "dashboard" / "data" / "insights"
            dst = root / "main" / "dashboard" / "data" / "insights"
            src.mkdir(parents=True)
            dst.mkdir(parents=True)
            stale = {
                "generated_at": "2026-10-15T09:13:13Z",
                "event_count": 1539,
                "letter_count": 100,
                "source_health": {
                    "videos": {"items": 1},
                    "podcasts": {"items": 4670, "generated_at": "2026-10-20T11:07:59Z"},
                },
                "provenance": {"event_triage_summary": {"retained_event_count": 1539}},
                "shards": {"podcasts": "data/insights/podcasts.json"},
            }
            current = {
                "generated_at": "2026-10-20T09:30:36Z",
                "event_count": 1539,
                "letter_count": 12865,
                "source_health": {
                    "filing_facts": {"status": "ok"},
                    "videos": {"items": 98, "generated_at": "kept"},
                    "superinvestor_letters": {"items": 12865},
                },
                "provenance": {
                    "other": "keep",
                    "event_triage_summary": {"retained_event_count": 1539, "raw_event_count": 800},
                },
                "shards": {
                    "events": "data/insights/events.json",
                    "video_details": "data/insights/video_details/",
                },
            }
            events = {"events": [
                {"observed_at": "2026-01-01", "tier": "signal", "feed_eligible": True},
                {"observed_at": "2026-01-03", "tier": "context", "feed_eligible": True},
                {"observed_at": "2026-01-02", "tier": "noise", "feed_eligible": False},
            ]}
            (src / "manifest.json").write_text(json.dumps(stale), encoding="utf-8")
            (dst / "manifest.json").write_text(json.dumps(current), encoding="utf-8")
            (dst / "events.json").write_text(json.dumps(events), encoding="utf-8")
            lane._sync_insight_manifest(
                src / "manifest.json", dst / "manifest.json", videos=False, podcasts=True,
            )
            manifest = json.loads((dst / "manifest.json").read_text(encoding="utf-8"))
            summary = manifest["provenance"]["event_triage_summary"]
            self.assertEqual(summary["retained_event_count"], 3)
            self.assertEqual(manifest["event_count"], 3)
            self.assertEqual(manifest["letter_count"], 12865)
            self.assertEqual(manifest["generated_at"], "2026-10-20T09:30:36Z")
            self.assertEqual(manifest["source_health"]["podcasts"]["items"], 4670)
            self.assertEqual(manifest["source_health"]["videos"]["generated_at"], "kept")
            self.assertEqual(manifest["source_health"]["filing_facts"]["status"], "ok")
            self.assertEqual(summary["raw_event_count"], 800)
            self.assertEqual(manifest["provenance"]["other"], "keep")
            self.assertEqual(manifest["shards"]["video_details"], "data/insights/video_details/")
            self.assertEqual(manifest["shards"]["podcasts"], "data/insights/podcasts.json")

    def test_sealed_media_source_contributes_its_fields_without_replacing_the_destination(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp) / "source.json", Path(tmp) / "destination.json"
            src.write_text('{"private_snapshot":true}', encoding="utf-8")
            current = {"event_count": 1, "letter_count": 17, "source_health": {"filings": {"items": 7}}}
            media = {"event_count": 88, "letter_count": 99, "source_health": {"videos": {"items": 3}}}
            with mock.patch.object(lane, "_resolved_manifest", side_effect=lambda p: media if p == src else current), \
                    mock.patch.object(lane, "_events_beside", return_value=[{}]):
                lane._sync_insight_manifest(src, dst, videos=True, podcasts=False)
            result = json.loads(dst.read_text(encoding="utf-8"))
            self.assertEqual(result["source_health"], {"filings": {"items": 7}, "videos": {"items": 3}})
            self.assertEqual((result["letter_count"], result["event_count"]), (17, 1))

    def test_sync_refuses_to_publish_onto_a_stub(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "src"
            dst = root / "dst"
            src.mkdir()
            dst.mkdir()
            (src / "manifest.json").write_text("{}", encoding="utf-8")
            (dst / "manifest.json").write_text(
                json.dumps({"generated_at": "2026-10-19T16:50:44Z", "shards": {}}),
                encoding="utf-8",
            )
            with self.assertRaises(RuntimeError):
                lane._sync_insight_manifest(src / "manifest.json", dst / "manifest.json", videos=True, podcasts=False)

    def test_sync_exports_a_managed_manifest_and_leaves_the_placeholder(self):
        import migrate_dashboard_sources as migration

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            vault = Path(tmp) / "vault"
            (vault / ".git").mkdir(parents=True)
            insights = root / "dashboard" / "data" / "insights"
            insights.mkdir(parents=True)
            full = {
                "generated_at": "2026-10-20T09:30:36Z",
                "event_count": 2,
                "letter_count": 12,
                "source_health": {"filing_facts": {"status": "ok"}, "videos": {"items": 1}},
                "provenance": {"event_triage_summary": {"retained_event_count": 2}},
                "shards": {"events": "data/insights/events.json"},
            }
            events = {"events": [
                {"observed_at": "2026-01-01", "tier": "signal", "feed_eligible": True},
                {"observed_at": "2026-01-02", "tier": "context", "feed_eligible": True},
            ]}
            manifest_path = insights / "manifest.json"
            manifest_path.write_text(json.dumps(full), encoding="utf-8")
            (insights / "events.json").write_text(json.dumps(events), encoding="utf-8")
            with mock.patch.dict(os.environ, {"RESEARCH_VAULT_ROOT": str(vault)}):
                migration.migrate(root, paths=["dashboard/data/insights/manifest.json"])
                public = json.loads(manifest_path.read_text(encoding="utf-8"))
                self.assertIs(public.get("private_snapshot"), True)
                src = Path(tmp) / "src"
                src.mkdir()
                updated = {
                    "source_health": {"podcasts": {"items": 9, "status": "ok"}},
                    "shards": {"podcasts": "data/insights/podcasts.json"},
                }
                (src / "manifest.json").write_text(json.dumps(updated), encoding="utf-8")
                before = manifest_path.read_text(encoding="utf-8")
                lane._sync_insight_manifest(
                    src / "manifest.json", manifest_path, videos=False, podcasts=True,
                )
                published = json.loads(manifest_path.read_text(encoding="utf-8"))
                self.assertIs(published.get("private_snapshot"), True)
                self.assertNotIn("podcasts", manifest_path.read_text(encoding="utf-8"))
                self.assertNotEqual(manifest_path.read_text(encoding="utf-8"), json.dumps(full))
                receipt = json.loads((root / "dashboard" / "private-assets.json").read_text(encoding="utf-8"))
                entry = receipt["assets"]["data/insights/manifest.json"]
                private = vault / "dashboard-private" / "objects" / entry["private_sha256"]
                stored = json.loads(private.read_text(encoding="utf-8"))
                self.assertEqual(stored["source_health"]["podcasts"]["items"], 9)
                self.assertEqual(stored["letter_count"], 12)
                self.assertIs(published.get("private_snapshot"), True)
                self.assertNotIn("source_health", published)
                # A drifted full file is refused instead of being committed.
                manifest_path.write_text(json.dumps(full), encoding="utf-8")
                with self.assertRaises(RuntimeError) as caught:
                    lane._sync_insight_manifest(
                        src / "manifest.json", manifest_path, videos=False, podcasts=True,
                    )
                self.assertIn("Managed dashboard asset changed", str(caught.exception))
                self.assertEqual(json.loads(manifest_path.read_text(encoding="utf-8"))["letter_count"], 12)
            self.assertTrue(before.startswith("{"))

    def test_directory_sync_leaves_a_managed_episode_placeholder(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            episodes = repo / "dashboard" / "data" / "insights" / "podcast_episodes"
            episodes.mkdir(parents=True)
            name = "episode.json"
            placeholder = '{"private_snapshot":true,"source_shape":"object","entry_count":1,"collection_counts":{}}\n'
            (episodes / name).write_text(placeholder, encoding="utf-8")
            receipt = {
                "assets": {
                    f"data/insights/podcast_episodes/{name}": {
                        "public_sha256": "abc",
                        "private_sha256": "def",
                    }
                }
            }
            (repo / "dashboard" / "private-assets.json").write_text(json.dumps(receipt), encoding="utf-8")
            source = Path(tmp) / "src" / "dashboard" / "data" / "insights" / "podcast_episodes"
            source.mkdir(parents=True)
            (source / name).write_text('{"source_file": "secret"}\n', encoding="utf-8")
            lane._sync_directory(source, episodes, repo)
            self.assertEqual((episodes / name).read_text(encoding="utf-8"), placeholder)
            self.assertNotIn("secret", (episodes / name).read_text(encoding="utf-8"))


class InPlaceManagedManifestTests(unittest.TestCase):
    """The Mac Mini lane commits on a checkout of main.

    ed7a50a16bb and the publishes after it replaced the public insights
    manifest with the full document. That path never called the off-main
    worktree export. A managed file staged here has to be exported, and the
    public commit has to stay the placeholder.
    """

    def test_push_from_main_exports_the_manifest_and_keeps_the_placeholder(self):
        import hashlib

        import migrate_dashboard_sources as migration
        from private_dashboard_assets import private_object

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            origin = base / "origin.git"
            repo = base / "ops"
            vault_origin = base / "vault.git"
            vault = base / "vault"
            subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
            subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
            _configure(repo)
            _git(repo, "remote", "add", "origin", str(origin))
            subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(vault_origin)], check=True)
            subprocess.run(["git", "init", "-q", "-b", "main", str(vault)], check=True)
            _configure(vault)
            _git(vault, "remote", "add", "origin", str(vault_origin))

            private_doc = {
                "generated_at": "2026-10-20T09:30:36Z",
                "event_count": 2,
                "letter_count": 12,
                "source_health": {"filing_facts": {"status": "ok"}, "videos": {"items": 1}},
                "provenance": {"event_triage_summary": {"retained_event_count": 2}},
                "shards": {"events": "data/insights/events.json"},
            }
            episode = {"episode_id": "kept", "summary": "private episode text", "tickers": ["A"], "positions": ["A"]}
            episode_rel = "data/insights/podcast_episodes/episode.json"
            with mock.patch.dict(os.environ, {"RESEARCH_VAULT_ROOT": str(vault)}):
                private_text = json.dumps(private_doc, ensure_ascii=False, separators=(",", ":")) + "\n"
                private_hash = hashlib.sha256(private_text.encode()).hexdigest()
                private_path = private_object(vault, private_hash)
                private_path.parent.mkdir(parents=True, exist_ok=True)
                private_path.write_text(private_text, encoding="utf-8")
                episode_text = json.dumps(episode, ensure_ascii=False, separators=(",", ":")) + "\n"
                episode_hash = hashlib.sha256(episode_text.encode()).hexdigest()
                private_object(vault, episode_hash).write_text(episode_text, encoding="utf-8")
                placeholder = json.dumps(migration.public_snapshot(private_doc), separators=(",", ":")) + "\n"
                episode_placeholder = json.dumps(migration.public_snapshot(episode), separators=(",", ":")) + "\n"
                manifest_rel = "dashboard/data/insights/manifest.json"
                _write(repo / manifest_rel, placeholder)
                _write(repo / "dashboard" / episode_rel, episode_placeholder)
                _write(repo / "dashboard/data/insights/events.json", json.dumps({
                    "events": [
                        {"observed_at": "2026-01-01", "tier": "signal", "feed_eligible": True},
                        {"observed_at": "2026-01-02", "tier": "context", "feed_eligible": True},
                    ]
                }))
                _write(repo / "dashboard/data/insights/podcasts.json", "{}\n")
                receipt = {
                    "assets": {
                        "data/insights/manifest.json": {
                            "private_sha256": private_hash,
                            "public_sha256": hashlib.sha256(placeholder.encode()).hexdigest(),
                        },
                        episode_rel: {
                            "private_sha256": episode_hash,
                            "public_sha256": hashlib.sha256(episode_placeholder.encode()).hexdigest(),
                        },
                    }
                }
                _write(repo / "dashboard/private-assets.json",
                       json.dumps(receipt, sort_keys=True, separators=(",", ":")) + "\n")
                _git(repo, "add", "-A")
                _git(repo, "commit", "-qm", "seed")
                _git(repo, "push", "-q", "origin", "main")
                _git(vault, "add", "-A")
                _git(vault, "commit", "-qm", "seed vault")
                _git(vault, "push", "-q", "origin", "main")

                leaked = dict(private_doc)
                leaked["letter_count"] = 1
                leaked["source_health"] = {
                    "filing_facts": {"status": "ok"},
                    "videos": {"items": 1},
                    "podcasts": {"items": 9, "note": "SECRET"},
                }
                _write(repo / manifest_rel, json.dumps(leaked, separators=(",", ":")) + "\n")
                _write(repo / "dashboard" / episode_rel, episode_text)
                lines: list[str] = []
                with mock.patch.object(lane, "ROOT", repo), mock.patch.object(lane, "log", side_effect=lines.append):
                    pushed = lane.push_main(
                        "chore(podcasts): publish analysed episodes test",
                        paths=lane.PODCAST_PATHS,
                        dirs=lane.PODCAST_DIRS,
                    )
                self.assertIs(pushed, True, lines)
                published = json.loads(_git(origin, "show", "main:dashboard/data/insights/manifest.json"))
                self.assertIs(published.get("private_snapshot"), True)
                committed_manifest = _git(origin, "show", "main:dashboard/data/insights/manifest.json")
                self.assertNotIn("SECRET", committed_manifest)
                committed_episode = _git(origin, "show", f"main:dashboard/{episode_rel}")
                self.assertNotIn("private episode text", committed_episode)
                self.assertIn("private_snapshot", committed_episode)
                updated = json.loads(_git(origin, "show", "main:dashboard/private-assets.json"))
                new_hash = updated["assets"]["data/insights/manifest.json"]["private_sha256"]
                self.assertNotEqual(new_hash, private_hash)
                stored = json.loads((vault / "dashboard-private" / "objects" / new_hash).read_text(encoding="utf-8"))
                self.assertEqual(stored["source_health"]["podcasts"]["note"], "SECRET")
                self.assertEqual(stored["letter_count"], 12)
                self.assertEqual(stored["event_count"], 2)


class _MemoryObjects:
    def __init__(self):
        self.data = {}

    def put(self, raw):
        import private_storage

        identity = private_storage.sha(raw)
        self.data[identity] = raw
        return identity

    def get(self, identity, size):
        raw = self.data.get(identity)
        if raw is not None and len(raw) != size:
            raise AssertionError("stored size changed")
        return raw


class _MemoryCatalog:
    def __init__(self):
        self.records = {}

    def fetch(self):
        return "c" * 40

    def read(self, _commit):
        return json.loads(json.dumps(self.records))

    def publish(self, updates, expected):
        self.records.update(json.loads(json.dumps(updates)))
        return "d" * 40


class PrivateStoragePublishTests(unittest.TestCase):
    """Private storage is on, and research-vault refuses every push (its size quota).

    9826d3fdc78, 5dd6115a436, f260661023a and 34b5c1af950 replaced the public
    insights manifest without a receipt CI could resolve. A publish has to put
    the new snapshot where CI reads it, R2 behind the private catalog, before
    the receipt naming it reaches main.
    """

    def setUp(self):
        import hashlib

        import migrate_dashboard_sources as migration
        from private_dashboard_assets import private_object

        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.origin, self.repo = base / "origin.git", base / "ops"
        self.vault_origin, self.vault = base / "vault.git", base / "vault"
        for bare in (self.origin, self.vault_origin):
            subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
        for clone, remote in ((self.repo, self.origin), (self.vault, self.vault_origin)):
            subprocess.run(["git", "init", "-q", "-b", "main", str(clone)], check=True)
            _configure(clone)
            _git(clone, "remote", "add", "origin", str(remote))
        self.env = mock.patch.dict(os.environ, {"RESEARCH_VAULT_ROOT": str(self.vault)})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(self._tmp.cleanup)

        private_doc = {
            "generated_at": "2026-10-20T09:30:36Z",
            "event_count": 2,
            "letter_count": 12,
            "source_health": {"filing_facts": {"status": "ok"}, "videos": {"items": 1}},
            "provenance": {"event_triage_summary": {"retained_event_count": 2}},
            "shards": {"events": "data/insights/events.json"},
        }
        private_text = json.dumps(private_doc, separators=(",", ":")) + "\n"
        self.private_hash = hashlib.sha256(private_text.encode()).hexdigest()
        _write(private_object(self.vault, self.private_hash), private_text)
        self.placeholder = json.dumps(migration.public_snapshot(private_doc), separators=(",", ":")) + "\n"
        self.manifest_rel = "dashboard/data/insights/manifest.json"
        _write(self.repo / self.manifest_rel, self.placeholder)
        _write(self.repo / "dashboard/data/insights/events.json", json.dumps({"events": [
            {"observed_at": "2026-01-01", "tier": "signal", "feed_eligible": True},
            {"observed_at": "2026-01-02", "tier": "context", "feed_eligible": True},
        ]}))
        _write(self.repo / "dashboard/data/insights/videos.json", "{}\n")
        _write(self.repo / "dashboard/private-assets.json", json.dumps({"assets": {
            "data/insights/manifest.json": {
                "private_sha256": self.private_hash,
                "public_sha256": hashlib.sha256(self.placeholder.encode()).hexdigest(),
            },
        }}, sort_keys=True, separators=(",", ":")) + "\n")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-qm", "seed")
        _git(self.repo, "push", "-q", "origin", "main")
        _git(self.vault, "add", "-A")
        _git(self.vault, "commit", "-qm", "seed vault")
        _git(self.vault, "push", "-q", "origin", "main")
        hook = self.vault_origin / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\necho 'repository size quota exceeded' >&2\nexit 1\n")
        hook.chmod(0o755)
        self.vault_head = _git(self.vault_origin, "rev-parse", "main")

        import private_storage

        self.storage = private_storage.PrivateStorage(
            config={}, objects=_MemoryObjects(), catalog=_MemoryCatalog())
        self.lines: list[str] = []
        for patch in (mock.patch.object(lane, "ROOT", self.repo),
                      mock.patch.object(lane, "log", side_effect=self.lines.append),
                      mock.patch.object(lane, "_private_storage_enabled", return_value=True),
                      mock.patch.object(lane, "_private_storage", return_value=self.storage)):
            patch.start()
            self.addCleanup(patch.stop)

    def _publish_update(self) -> None:
        path = self.repo / self.manifest_rel
        updated = lane._resolved_manifest(path)
        updated["source_health"]["videos"] = {"items": 2, "note": "SECRET"}
        lane.write_sealed_manifest(path, updated, videos=True, podcasts=False)

    def test_publish_stores_the_snapshot_in_r2_and_never_pushes_the_vault(self):
        self._publish_update()
        pushed = lane.push_main("chore(videos): publish admitted research test")
        self.assertIs(pushed, True, self.lines)
        published = _git(self.origin, "show", "main:" + self.manifest_rel)
        self.assertNotIn("SECRET", published)
        self.assertEqual(published + "\n", self.placeholder)
        receipt = json.loads(_git(self.origin, "show", "main:dashboard/private-assets.json"))
        new_hash = receipt["assets"]["data/insights/manifest.json"]["private_sha256"]
        self.assertNotEqual(new_hash, self.private_hash)
        stored = self.storage.restore("dashboard-private/objects/" + new_hash)
        self.assertEqual(json.loads(stored)["source_health"]["videos"]["note"], "SECRET")
        self.assertEqual(json.loads(stored)["letter_count"], 12)
        self.assertEqual(_git(self.vault_origin, "rev-parse", "main"), self.vault_head)
        self.assertTrue(any("preserved 1 dashboard snapshot" in line for line in self.lines), self.lines)

    def test_a_snapshot_r2_did_not_accept_keeps_the_receipt_off_main(self):
        import private_storage

        before = _git(self.origin, "rev-parse", "main")
        self._publish_update()
        with mock.patch.object(self.storage, "publish",
                               side_effect=private_storage.StorageError("Private storage PUT failed: HTTP 403")):
            pushed = lane.push_main("chore(videos): publish admitted research test")
        self.assertIs(pushed, False)
        self.assertEqual(_git(self.origin, "rev-parse", "main"), before)
        self.assertTrue(any("not preserved" in line for line in self.lines), self.lines)

    def test_an_unsealed_managed_file_is_never_committed(self):
        before = _git(self.origin, "rev-parse", "main")
        full = json.loads(json.dumps(lane._resolved_manifest(self.repo / self.manifest_rel)))
        full["source_health"]["videos"] = {"note": "SECRET"}
        _write(self.repo / self.manifest_rel, json.dumps(full) + "\n")
        with mock.patch.object(lane, "_seal_in_place_publish"):
            pushed = lane.push_main("chore(videos): publish admitted research test")
        self.assertIs(pushed, False)
        self.assertEqual(_git(self.origin, "rev-parse", "main"), before)
        self.assertEqual(_git(self.repo, "diff", "--cached", "--name-only"), "")

    def test_a_failed_seal_puts_the_previous_bytes_back(self):
        path = self.repo / self.manifest_rel
        updated = lane._resolved_manifest(path)
        updated["source_health"]["videos"] = {"note": "SECRET"}
        with mock.patch.object(lane, "seal_insights_manifest", side_effect=RuntimeError("no vault")):
            with self.assertRaises(SystemExit):
                lane.write_sealed_manifest(path, updated, videos=True, podcasts=False)
        self.assertEqual(path.read_text(encoding="utf-8"), self.placeholder)


if __name__ == "__main__":
    unittest.main(verbosity=2)
