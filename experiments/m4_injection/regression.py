"""Visible regression progress and bounded traceback diagnostics, no raw data."""

import argparse
import faulthandler
import json
from pathlib import Path
import time
import unittest


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--pattern',default='test*.py');args=parser.parse_args()
    root=Path('artifacts');root.mkdir(exist_ok=True)
    state={'started_at':time.time(),'running':None,'completed':0,'failures':0,'errors':0,'skipped':0}
    def save():(root/'m4-regression-progress.json').write_text(json.dumps(state,indent=2),encoding='utf-8')
    class Result(unittest.TextTestResult):
        def startTest(self,test):
            state['running']=test.id();save();super().startTest(test)
        def stopTest(self,test):
            state.update(completed=self.testsRun,failures=len(self.failures),errors=len(self.errors),skipped=len(self.skipped));save();super().stopTest(test)
    with (root/'m4-regression-stacks.log').open('w',encoding='utf-8') as stacks:
        faulthandler.dump_traceback_later(120,repeat=True,file=stacks)
        try:
            suite=unittest.defaultTestLoader.discover('tests',pattern=args.pattern)
            result=unittest.TextTestRunner(verbosity=2,resultclass=Result).run(suite)
            state.update(running=None,finished_at=time.time(),success=result.wasSuccessful());save()
        finally:faulthandler.cancel_dump_traceback_later()
    raise SystemExit(0 if result.wasSuccessful() else 1)


if __name__=='__main__':main()
