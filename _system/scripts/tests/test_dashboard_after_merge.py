import json
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dashboard_after_merge import dispatch_release, release_targets


class Release(unittest.TestCase):
    def fake(self, paths, merged=True, fail=False):
        calls = []

        def run(args, **kwargs):
            calls.append((args, kwargs))
            if '--method' in args:
                if fail:
                    raise subprocess.CalledProcessError(1, args)
                return SimpleNamespace(stdout='')
            if '--paginate' in args:
                return SimpleNamespace(stdout=json.dumps([[{'filename': p} for p in page] for page in paths]))
            return SimpleNamespace(stdout=json.dumps({'merged': merged, 'merge_commit_sha': 'a' * 40}))

        return calls, run

    def test_unmerged_or_unrelated_pr_never_dispatches(self):
        calls, run = self.fake([['README.md']])
        self.assertEqual(dispatch_release('owner/repo', 123, run)['status'], 'not_applicable')
        self.assertFalse(any('--method' in args for args, _ in calls))
        calls, run = self.fake([['dashboard/index.html']], merged=False)
        with self.assertRaisesRegex(ValueError, 'unmerged'):
            dispatch_release('owner/repo', 123, run)
        self.assertEqual(len(calls), 1)

    def test_dispatch_failure_is_visible_and_does_not_report_a_release(self):
        _, run = self.fake([['dashboard/index.html']], fail=True)
        with self.assertRaises(subprocess.CalledProcessError):
            dispatch_release('owner/repo', 123, run)

    def test_frontend_only_change_starts_the_dashboard_without_a_collector_event(self):
        calls, run = self.fake([['dashboard/reverse-split-shadow.js']])
        result = dispatch_release('owner/repo', 123, run)
        posts = [(args, kwargs) for args, kwargs in calls if '--method' in args]
        self.assertEqual(len(posts), 1)
        self.assertIn('repos/owner/repo/actions/workflows/dashboard-pages.yml/dispatches', posts[0][0])
        self.assertEqual(result['targets'], {'dashboard': True})
        self.assertFalse(json.loads(posts[0][1]['input'])['inputs']['d1_full_resync'])

    def test_post_merge_release_explicitly_handles_skipped_optional_ancestor_jobs(self):
        root = Path(__file__).resolve().parents[3]
        workflow = yaml.load((root / '.github/workflows/marvin-pr-automerge.yml').read_text(encoding='utf8'), Loader=yaml.BaseLoader)
        condition = workflow['jobs']['release-dashboard']['if']
        # An explicit status check is required: implicit success() includes skipped ancestors.
        self.assertIn('!cancelled()', condition)
        self.assertIn("needs.merge.result == 'success'", condition)
        self.assertIn("needs.merge.outputs.merged == 'true'", condition)


if __name__ == '__main__':
    unittest.main()
