"""Real checks and checkpoints, isolated model transports."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from handoff_ledger_mcp import Exchange, hosts, providers, quota
from handoff_ledger_mcp.cli import main


class Interruptions(unittest.TestCase):
    def test_delta_and_terminal_quota_override_even_complete_looking_edit(self):
        stream = '\n'.join(json.dumps(row) for row in [
            dict(type='item.completed', item=dict(type='agent_message', text='{"edits":[]}')),
            dict(type='turn.failed', error=dict(code='quota_exhausted')),
            dict(type='turn.completed')])
        with patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, stream, '')):
            with self.assertRaises(quota.Exhausted) as caught:
                hosts._codex_with_usage('codex', 'example', '.', 'task')
            self.assertTrue(caught.exception.partial)

    def test_timeout_needs_explicit_terminal_event(self):
        source = b'{"type":"text","part":{"text":"unfinished"}}\n'
        for raw, expected in [(source, ValueError), (source + b'{"type":"error","error":{"code":"quota_exceeded"}}', quota.Exhausted)]:
            with patch.object(subprocess, 'run', side_effect=subprocess.TimeoutExpired('cmd', 1, output=raw)):
                with self.assertRaises(expected) as caught:
                    providers.invoke('opencode', 'opencode', 'default', '.', 'task')
                self.assertIs(type(caught.exception), expected)

    def test_quota_banner_after_partial_edit(self):
        msg = ('{"summary":"unfinished\n⚠ Third-party quota reached. Please switch to Gemini models '
               'or upgrade your subscription to increase your limits. Resets in 1h12m9s.')
        group = dict(name='Claude and GPT models', buckets=[dict(remaining_fraction=0)])
        status = json.dumps(dict(command=dict(data=dict(groups=[group]))))
        with patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, status, '')):
            with self.assertRaises(quota.Exhausted) as caught:
                hosts._check_antigravity_limit('agy', '.', 'claude-sonnet-low', msg)
            self.assertEqual(caught.exception.pool, 'agy-third-party')
            self.assertTrue(caught.exception.partial)


@unittest.skipUnless(shutil.which("git"), "Git needed")
class Cascade(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.source = self.root / "total.py"
        self.source.write_text("def total(a,b): return 0\n", encoding="utf8")
        self.test = self.root / "test_total.py"
        self.test.write_text("import unittest\nfrom total import total\nclass T(unittest.TestCase):\n"
                             "    def test_total(self): self.assertEqual(total(2,3),5)\n", encoding="utf8")
        for args in (["init", "-q"], ["add", "--", "."]):
            subprocess.run(["git", *args], cwd=self.root, capture_output=True, check=True)
        self.calls = []
        self.available = {'claude','gemini','opencode'}
        self.models = []
        self.answers = []
        for ctx in (patch.object(hosts, 'executable', side_effect=lambda h,p: '/x' if h in self.available else None),
                    patch.object(hosts, 'catalog', side_effect=lambda p,h: dict(models=self.models)),
                    patch.object(hosts, '_invoke', side_effect=self.invoke)):
            ctx.start()
            self.addCleanup(ctx.stop)

    def invoke(self, path, host, model, prompt, **kw):
        data = json.loads(prompt.split('\nData:\n', 1)[1])
        self.calls.append((host, model, data))
        if self.answers:
            answer = self.answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer(data)
        edit = dict(old='return 0', new='return a+b')
        if 'sources' in data:
            edit.update(file='total.py')
        return json.dumps(dict(summary="sum", edits=[edit])), None

    def cli(self, *extra, code=0):
        log = io.StringIO()
        with redirect_stdout(log), redirect_stderr(log):
            rc = main(['--project',str(self.root),'code','fix total','--yes',*extra])
        self.assertEqual(rc, code, log.getvalue())
        return log.getvalue()

    def test_default_third_host_without_relay(self):
        self.answers = [quota.Exhausted(partial=True), quota.Exhausted()]
        self.cli()
        self.assertEqual([h for h,_,_ in self.calls], ['claude','gemini','opencode'])
        prior = self.calls[-1][2]['previous']['progress']['attempts']
        self.assertIn('partial response discarded', prior)
        self.assertEqual(prior.count('quota exhausted'), 2)
        self.assertIn('return a+b', self.source.read_text())

    def test_pinned_third_host_and_no_partial_writes(self):
        self.answers = [quota.Exhausted(partial=True), quota.Exhausted()]
        self.cli('--file','total.py','--test','test_total.py')
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(self.calls[0][2]['source'], self.calls[2][2]['source'])

    def test_many_models_of_one_host_and_explicit_boundaries(self):
        self.available = {'codex'}
        self.models = ['m1','m2','m3','m4','m2']
        self.answers = [quota.Exhausted() for _ in range(3)]
        self.cli('--from','codex:m1')
        self.assertEqual([m for _,m,_ in self.calls], ['m1','m2','m3','m4'])

    def test_same_host_explicit_models(self):
        self.answers = [quota.Exhausted(), quota.Exhausted()]
        self.cli('--from','claude:tiny','--to','claude:small','--fallback','claude:large')
        self.assertEqual([m for _,m,_ in self.calls], ['tiny','small','large'])

    def test_operators_limit_the_route(self):
        self.answers = [quota.Exhausted()]
        self.cli('--only','claude',code=1)
        self.assertEqual(len(self.calls), 1)
        self.answers = [quota.Exhausted(),quota.Exhausted()]
        self.cli('--from','claude','--to','gemini',code=1)
        self.assertEqual(len(self.calls), 3)

    def test_bounded_history_and_failed_tests_are_preserved(self):
        self.available = {'codex'}
        self.models = ['model-'+str(i)+'-'+'z'*55 for i in range(27)]
        self.answers = [quota.Exhausted(partial=True) for _ in range(26)]
        self.cli()
        self.assertEqual(len(self.calls), 27)
        self.assertLessEqual(len(self.calls[-1][2]['previous']['progress']['attempts']), 2000)

    def test_no_unknown_retry_or_duplicate_after_pool_exhaustion(self):
        self.answers = [quota.Unavailable(), quota.Exhausted(), ValueError("invalid response")]
        self.cli(code=1)
        self.assertEqual(len(self.calls), 3)
        self.assertIn("return 0", self.source.read_text())
        ex = Exchange(self.root)
        note = ex.task_handoff(ex.list_handoffs()[0]["task_id"])
        self.assertTrue(note['receipt']['verified'])
        self.assertIn('test_total', note['checks'][0]['result'])
