import tempfile
import unittest
from pathlib import Path

from handoff_ledger_mcp import layers, board
from handoff_ledger_mcp.exchange import Exchange
from handoff_ledger_mcp.server import build_server
from handoff_ledger_mcp.context_budget import memory_budget, compact_handoff
from handoff_ledger_mcp.memory_flow import MemoryFlow
from test_light_mcp import call


class Adaptive(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.x = Exchange(root.name)
        Path(root.name, 'x.py').write_text('initial')
        self.text = 'Goal keep CLI\n' + 'log entry\n'*100 + 'Risk preserve revisions\nNext verify'
        self.x.task_handoff('code-demo', self.text, author='owner', files=['x.py'])
        self.s = build_server(self.x, client='codex', profile='observe')

    def test_pressure(self):
        self.assertEqual(memory_budget({}, 'a'*700, usage={'used':79,'size':100}),1200)
        self.assertEqual(memory_budget({}, 'a'*700, usage={'used':80,'size':100}),240)
        self.assertEqual(memory_budget({}, 'a'*700, 40, usage={'used':80,'size':100}),10)
        with self.assertRaises(ValueError):
            memory_budget({}, usage={'used':5,'size':4})
        brief = call(self.s, 'project_brief', question='x'*700, context_usage={'used':80,'size':100})
        self.assertEqual(brief['memory_body_budget'],240)

    def test_summary_and_live_warning(self):
        read = lambda **kw: call(self.s, 'task_resume', task_id='code-demo', **kw)
        short = read(previous={})
        self.assertTrue(short['summary_truncated'])
        self.assertIn('Risk preserve revisions', short['summary'])
        self.assertLess(len(short['summary']), 240)
        self.assertEqual(read(adaptive=False)['summary'],self.text)
        Path(self.x.project, 'x.py').write_text('edited')
        warning = read(previous=short['sync_receipt'], since_revision=0)
        self.assertIn('handoff_files_changed',warning['warnings'])
        self.assertEqual(warning['summary'], self.text)
        self.assertEqual(warning['changes']['items'][0]['summary_ref'],'summary')

    def test_unsafe_excerpt_falls_back(self):
        for text in ['plain '*400, 'Goal:\n' + 'test\n'*300, 'Must keep '+ 'x'*2000]:
            self.assertEqual(compact_handoff({'summary':text},'demo')['summary'],text)

    def test_layer_conflicts_and_duplicates(self):
        obj = dict(layer='short', target='code-demo', title='Policy', body='Use A', share=True)
        for _ in range(2):
            layers.save(self.x,obj)
        self.assertEqual(len(layers.context(self.x,'code-demo','policy',[])),1)
        layers.save(self.x,dict(obj,body='Use B'))
        self.assertEqual(layers.context(self.x,'code-demo','policy',[]),[])
        layers.save(self.x,dict(obj,title='Local note',body='Do not inject',share=False))
        result=call(self.s,'task_resume',task_id='code-demo',after_seq=0)
        self.assertNotIn('Do not inject',str(result))
        self.assertEqual(result['conflict_topics'],1)
        self.assertEqual(MemoryFlow(self.x.project).indexed_entries(scopes=['task:other'])[1],[])

    def test_board_counters(self):
        from handoff_ledger_mcp import token_budget
        self.assertIsNone(board.snapshot(self.x)['usage']['measured'])
        first=call(self.s,'task_resume',task_id='code-demo',previous={})
        call(self.s,'task_resume',task_id='code-demo',previous=first['sync_receipt'])
        call(self.s,'memory_search',query='absent')
        with self.x.connect() as db:
            token_budget.initialize(db)
            for i,usage in enumerate([dict(input_tokens=120,output_tokens=20,cached_input_tokens=50),None]):
                token_budget.record_reservation(db,plan='a',topic='topic',agent='host',revision=i,
                                                model='demo',reserved_tokens=500,est_input_tokens=30)
                token_budget.reconcile(db,'a','topic','host',i,raw_usage=usage)
            rows=list(db.execute("SELECT * FROM context_cost"))
            self.assertNotIn('keep CLI',str([tuple(row) for row in rows]))
        u=board.snapshot(self.x)['usage']
        self.assertEqual((u['repeated'],u['reads'],u['resumes']),(1,2,2))
        self.assertEqual((u['searches'],u['hits']),(1,0))
        self.assertGreater(u['baseline'],u['sent'])
        self.assertEqual((u['measured'],u['reported_calls'],u['settled']),(140,1,2))
        self.assertGreaterEqual(u['estimated'],30)
