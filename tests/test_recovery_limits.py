import unittest
from unittest.mock import patch
import test_recovery
from handoff_ledger_mcp import recovery, quota, balance


class RecoveryLimits(unittest.TestCase):
    def setUp(self):
        self.case = test_recovery.Recovery()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()

    def test_limit(self):
        c=self.case
        c.queue()
        for field,value in [('runs',6),('deadline',1)]:
            job=c.load()
            job.update(runs=0)
            job[field]=value
            recovery._store(c.folder,job,'waiting')
            with patch.object(balance,'ready') as poll:
                recovery._tick(c.folder,job)
                poll.assert_not_called()
            self.assertEqual(c.load()['state'],'needs-review')
        self.assertEqual(len(c.calls),2)

    def test_restart_inflight(self):
        c=self.case
        c.queue()
        recovery._store(c.folder,c.load(),'running')
        self.assertEqual(c.cli('recovery','revive')[0],0)
        self.assertEqual(c.load()['reason'],'interrupted_in_flight')
        self.assertEqual(c.load()['state'],'needs-review')
        c.spawn.assert_called_once()

    def test_unavailable_opt_in(self):
        c=self.case
        c.responses=[quota.Unavailable(),quota.Unavailable()]
        c.args.append('--retry-preflight')
        c.queue()
        self.assertEqual(c.tick(['gemini:default'])['state'],'passed')
        self.assertEqual(len(c.calls),3)
