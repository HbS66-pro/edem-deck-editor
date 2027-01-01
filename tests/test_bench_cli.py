#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Lightweight tests for benchmarks/run_bench.py and examples/run_demo_without_edem.py.
"""
import os
import subprocess
import sys
import tempfile
import unittest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(TESTS_DIR)
BENCH_PY = os.path.join(REPO_ROOT, 'benchmarks', 'run_bench.py')
DEMO_PY = os.path.join(REPO_ROOT, 'examples', 'run_demo_without_edem.py')


def _run(script_path, args):
    env = dict(os.environ)
    env['PYTHONIOENCODING'] = 'utf-8'
    return subprocess.run(
        [sys.executable, script_path, *args],
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
        env=env,
    )


class TestBenchAndDemoCli(unittest.TestCase):
    def test_help_contains_usage_and_examples(self):
        for script in (BENCH_PY, DEMO_PY):
            proc = _run(script, ['--help'])
            self.assertEqual(proc.returncode, 0, msg=f'{script} --help failed: {proc.stderr}')
            self.assertIn('usage:', proc.stdout.lower())
            self.assertIn('Examples:', proc.stdout)

    def test_bench_invalid_args_exit_2_without_traceback(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad_file = os.path.join(tmp, 'not_a_dir.txt')
            with open(bad_file, 'w', encoding='utf-8') as fp:
                fp.write('x')

            for args in (
                ['--repeats', '0'],
                ['--repeats', 'abc'],
                ['--out-dir', bad_file],
                ['--unknown-flag'],
            ):
                proc = _run(BENCH_PY, args)
                self.assertEqual(proc.returncode, 2, msg=f'args={args} stderr={proc.stderr}')
                self.assertNotIn('Traceback', proc.stderr)

    def test_demo_without_edem_smoke(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = os.path.join(tmp, 'demo_out')
            proc = _run(DEMO_PY, ['--out-dir', out_dir])
            self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
            self.assertNotIn('Traceback', proc.stderr)
            self.assertIn('[OK] Demo completed: 3/3', proc.stdout)
            for cid in ('D01', 'D02', 'D03'):
                self.assertTrue(os.path.isfile(os.path.join(out_dir, 'batch', cid, f'{cid}.dem')))


if __name__ == '__main__':
    unittest.main()
