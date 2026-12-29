import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from handoff_ledger_mcp import cli
from handoff_ledger_mcp.auto_session import startup_catalog
from handoff_ledger_mcp.server import build_server, serve
from handoff_ledger_mcp.exchange import Exchange
from test_light_mcp import call


class Startup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.x = Exchange(tmp.name)
        self.path = Path(tmp.name)
        (self.path / 'sample.py').write_text('initial')

    def test_no_picker(self):
        for sub in ('config','serve'):
            with patch('sys.stdout') as out, self.assertRaises(SystemExit):
                cli.build_parser().parse_args([sub,'--help'])
            self.assertNotIn('--profile',str(out.write.call_args_list))
        self.assertNotIn('--profile',str(cli._config_snippet(None,'codex','codex')))
        with patch('handoff_ledger_mcp.server.build_server') as build:
            serve(self.x,client='codex')
            self.assertEqual(build.call_args.kwargs['profile'],'standard')
            serve(self.x,client='codex',profile='observe')
            self.assertEqual(build.call_args.kwargs['profile'],'observe')

    def test_static_batch_grant(self):
        snippet = cli._config_snippet(None, "codex", "codex", codex_batch=True)
        self.assertNotIn('"full"', snippet)
        server = build_server(self.x, client="codex", profile="batch")
        self.assertEqual({t.name for t in asyncio.run(server.list_tools())},
                         {"handoff_status", "task_handoff", "task_propose"})
        self.assertEqual(call(server, "task_handoff", task_id="probe", summary="saved")["revision"], 1)
        with self.assertRaises(Exception):
            call(server, "task_claim", task_id="x")

    def test_bound_and_formal(self):
        self.assertEqual(startup_catalog(self.x),'standard')
        for option in ('home','instance','archive_task','private_home','team_peer'):
            self.assertEqual(startup_catalog(self.x,**{option:'bound'}),'standard')
        task = self.x.enqueue('work','verify',['sample.py'],['test'])
        self.assertEqual(startup_catalog(self.x),'standard')
        s = build_server(self.x, profile=startup_catalog(self.x))
        self.assertNotIn('task_claim', {t.name for t in asyncio.run(s.list_tools())})
        call(s, 'task_resume', task_id=task['id'])
        self.assertIn('task_claim', {t.name for t in asyncio.run(s.list_tools())})

    def test_transparent_tools(self):
        def make(profile):
            return build_server(self.x,client='codex',home=self.path,profile=profile)
        server=make(startup_catalog(self.x))
        def tools(s):
            return {t.name:t.annotations for t in asyncio.run(s.list_tools())}
        expected = tools(make('full'))
        self.assertEqual(set(tools(server)), {'task_resume','task_handoff','handoff_status','project_brief'})
        seen = dict(tools(server))
        for intent in ('提交任务','团队协作','项目记忆','私有笔记','检索归档','资料引用'):
            call(server, 'task_resume', intent=intent)
            seen.update(tools(server))
        self.assertEqual(seen, expected)
        self.x.task_handoff('topic','sample',author='demo',files=['sample.py'])
        self.assertEqual(call(server,'task_resume')['task_id'],'topic')
        self.assertEqual(call(server,'task_resume')['sync'],'unchanged')
        self.assertEqual(call(server,'task_resume',since_revision=0)['changes']['next_revision'],1)
        self.assertIn('sync_receipt',call(server,'project_brief',previous={}))
        self.assertEqual(call(server,'handoff_status')['private_scope'],'persistent')
        self.assertEqual(call(server,'task_handoff',task_id='topic')['revision'],1)
