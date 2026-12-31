#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Direct tests for scripts/edem_batch_from_xlsx.py and CLI boundary/error handling
across edem_set_param.py, edem_batch.py, and edem_batch_from_xlsx.py.
"""
import csv
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import h5py

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(TESTS_DIR)
SCRIPTS_DIR = os.path.join(REPO_ROOT, 'scripts')
if TESTS_DIR not in sys.path:
    sys.path.insert(0, TESTS_DIR)
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import edem_batch  # noqa: E402
from test_edem_deck_editor import create_synthetic_deck  # noqa: E402

SET_PARAM_PY = os.path.join(SCRIPTS_DIR, 'edem_set_param.py')
BATCH_PY = os.path.join(SCRIPTS_DIR, 'edem_batch.py')
BATCH_XLSX_PY = os.path.join(SCRIPTS_DIR, 'edem_batch_from_xlsx.py')


def run_cli(script_path, args):
    """Run a CLI script as a subprocess and return CompletedProcess."""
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


class TestBatchFromXlsxAndHelp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_help_contains_usage_and_examples(self):
        for script in (SET_PARAM_PY, BATCH_PY, BATCH_XLSX_PY):
            proc = run_cli(script, ['--help'])
            self.assertEqual(proc.returncode, 0, msg=f"{script} --help failed: {proc.stderr}")
            self.assertIn('usage:', proc.stdout.lower())
            self.assertIn('示例', proc.stdout)

    def test_edem_batch_from_xlsx_end_to_end(self):
        try:
            import openpyxl
        except ImportError:
            self.skipTest('openpyxl not installed')

        dem, _, _ = create_synthetic_deck(self.tmp.name)
        xlsx_path = os.path.join(self.tmp.name, 'sweep.xlsx')
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'Sweep'
        ws.append(['case_id', 'rpm', 'd_mm:Steel', 'count:Steel_factory', 'sf:Steel~Wall', 'timestep_us', 'sim_time_s'])
        ws.append(['X01', 30, 22, 400, 0.55, 5.0, 8.0])
        ws.append(['X02', 45, 24, 0, 0.65, 6.0, 8.0])
        wb.save(xlsx_path)

        out_dir = os.path.join(self.tmp.name, 'xlsx_out')
        proc = run_cli(BATCH_XLSX_PY, [
            '--template', dem,
            '--xlsx', xlsx_path,
            '--sheet', 'Sweep',
            '--out-dir', out_dir,
            '--shell', 'both',
        ])
        self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
        self.assertNotIn('Traceback', proc.stderr)
        self.assertTrue(os.path.exists(os.path.join(out_dir, 'X01', 'X01.dem')))
        self.assertTrue(os.path.exists(os.path.join(out_dir, 'X02', 'X02.dem')))
        self.assertTrue(os.path.exists(os.path.join(out_dir, 'run_batch_edem.ps1')))
        self.assertTrue(os.path.exists(os.path.join(out_dir, 'run_batch_edem.sh')))

        with h5py.File(os.path.join(out_dir, 'X01', 'X01_data', '0.h5'), 'r') as f:
            cd = f['CreatorData/0']
            self.assertAlmostEqual(float(cd['ParticleTypes/0/spheres'][0]['physicalRadius']), 0.011)
            self.assertEqual(int(cd['GeometryGroups/1/Factories/Steel_factory'].attrs['num to create']), 400)
            inter = cd['Interactions'][()]
            row = [r for r in inter if r['key'] == b'Steel~Wall'][0]
            self.assertAlmostEqual(float(row['staticFriction']), 0.55)

        with h5py.File(os.path.join(out_dir, 'X02', 'X02_data', '0.h5'), 'r') as f:
            cd = f['CreatorData/0']
            self.assertEqual(int(cd['GeometryGroups/1/Factories/Steel_factory'].attrs['enabled']), 0)

    def test_missing_openpyxl_gives_clear_error(self):
        xlsx_path = os.path.join(self.tmp.name, 'dummy.xlsx')
        with open(xlsx_path, 'wb') as fp:
            fp.write(b'not-a-real-xlsx')
        with mock.patch.dict(sys.modules, {'openpyxl': None}):
            with self.assertRaises(SystemExit) as ctx:
                edem_batch.load_cases(xlsx_path, legacy_cfg={
                    'steel_factory': 'Steel_factory',
                    'ceramic_factory': 'Ceramic_factory',
                    'steel_material': 'Steel',
                    'ceramic_material': 'Ceramic',
                })
        msg = str(ctx.exception)
        self.assertIn('openpyxl', msg)
        self.assertIn('pip install', msg)


class TestCliBoundaries(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def assertCleanCliError(self, proc, expected_substr=None):
        self.assertNotEqual(proc.returncode, 0, msg=f"Expected failure, got 0. stdout={proc.stdout}")
        self.assertNotIn('Traceback', proc.stderr, msg=f"Raw traceback leaked:\n{proc.stderr}")
        self.assertIn('[ERROR]', proc.stderr, msg=f"Missing [ERROR] prefix:\n{proc.stderr}")
        if expected_substr:
            self.assertIn(expected_substr, proc.stderr, msg=f"Expected {expected_substr!r} in:\n{proc.stderr}")

    def test_set_param_missing_dem_and_missing_h5(self):
        missing_dem = os.path.join(self.tmp.name, 'nope.dem')
        self.assertCleanCliError(run_cli(SET_PARAM_PY, [missing_dem, '--list']), '不存在')

        # .dem exists without _data/0.h5
        orphan_dem = os.path.join(self.tmp.name, 'orphan.dem')
        with h5py.File(orphan_dem, 'w') as fd:
            fd.attrs['num timesteps'] = 1
        self.assertCleanCliError(run_cli(SET_PARAM_PY, [orphan_dem, '--list']), '0.h5')

    def test_set_param_corrupt_files_and_missing_creator(self):
        bad_dem = os.path.join(self.tmp.name, 'bad.dem')
        bad_data = os.path.join(self.tmp.name, 'bad_data')
        os.makedirs(bad_data, exist_ok=True)
        with open(bad_dem, 'wb') as fp:
            fp.write(b'not hdf5 data')
        with open(os.path.join(bad_data, '0.h5'), 'wb') as fp:
            fp.write(b'not hdf5 data')

        self.assertCleanCliError(run_cli(SET_PARAM_PY, [bad_dem, '--list']), 'HDF5')
        # Edit mode must fail BEFORE creating _edem_backup/
        self.assertCleanCliError(run_cli(SET_PARAM_PY, [bad_dem, '--rpm', '30']), 'HDF5')
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, '_edem_backup')))

        # Valid HDF5 structure without CreatorData/0
        dem2 = os.path.join(self.tmp.name, 'empty_schema.dem')
        data2 = os.path.join(self.tmp.name, 'empty_schema_data')
        os.makedirs(data2, exist_ok=True)
        with h5py.File(dem2, 'w'):
            pass
        with h5py.File(os.path.join(data2, '0.h5'), 'w'):
            pass
        self.assertCleanCliError(run_cli(SET_PARAM_PY, [dem2, '--list']), 'CreatorData/0')

    def test_set_param_unknown_targets_and_invalid_numbers(self):
        dem, _, _ = create_synthetic_deck(self.tmp.name)
        cases = [
            (['--no-backup', '--ball-count', 'NoSuchFactory=10'], '找不到工厂'),
            (['--no-backup', '--ball-count', 'Steel_factory=-5'], '不能为负数'),
            (['--no-backup', '--factory-mass', 'Ceramic_factory=-1'], '不能为负数'),
            (['--no-backup', '--material-density', 'NoSuchMat=5000'], '找不到材料'),
            (['--no-backup', '--material-density', 'Steel=0'], '必须大于 0'),
            (['--no-backup', '--material-poisson', 'Steel=0.8'], 'poisson'),
            (['--no-backup', '--interaction', 'No~Pair=0.5,0.4,0.1'], '找不到接触对'),
            (['--no-backup', '--interaction', 'Steel~Wall=0.5,0.4'], 'e,sf,rf'),
            (['--no-backup', '--geometry', 'NoSuchGeom', '--rpm', '30'], '找不到匹配'),
            (['--no-backup', '--radius', '-0.01'], '必须大于 0'),
            (['--no-backup', '--scale', '0'], '必须大于 0'),
            (['--no-backup', '--diameter-mm', 'abc'], None),
            (['--no-backup', '--periodic', 'z=2'], '只能是 0 或 1'),
            (['--no-backup', '--gravity', '0,-9.81'], '3 个逗号分隔'),
            (['--no-backup', '--timestep', '0'], '必须大于 0'),
            (['--no-backup', '--threads', '-2'], '正整数'),
        ]
        for extra_args, expected in cases:
            proc = run_cli(SET_PARAM_PY, [dem, *extra_args])
            if expected is None:
                self.assertNotEqual(proc.returncode, 0)
                self.assertNotIn('Traceback', proc.stderr)
            else:
                self.assertCleanCliError(proc, expected)

    def test_batch_missing_empty_corrupt_matrix_and_sheet(self):
        dem, _, _ = create_synthetic_deck(self.tmp.name)
        out_dir = os.path.join(self.tmp.name, 'out')

        # Missing matrix
        self.assertCleanCliError(
            run_cli(BATCH_PY, ['--template', dem, '--matrix', os.path.join(self.tmp.name, 'missing.csv'), '--out-dir', out_dir]),
            '不存在',
        )

        # Empty CSV
        empty_csv = os.path.join(self.tmp.name, 'empty.csv')
        with open(empty_csv, 'w', encoding='utf-8'):
            pass
        self.assertCleanCliError(
            run_cli(BATCH_PY, ['--template', dem, '--matrix', empty_csv, '--out-dir', out_dir]),
            '为空',
        )

        # Missing case_id column
        no_id_csv = os.path.join(self.tmp.name, 'no_id.csv')
        with open(no_id_csv, 'w', encoding='utf-8', newline='') as fp:
            w = csv.writer(fp)
            w.writerow(['rpm', 'sim_time_s'])
            w.writerow([30, 5.0])
        self.assertCleanCliError(
            run_cli(BATCH_PY, ['--template', dem, '--matrix', no_id_csv, '--out-dir', out_dir]),
            'case_id',
        )

        # Only case_id column, no recognized parameters
        only_id_csv = os.path.join(self.tmp.name, 'only_id.csv')
        with open(only_id_csv, 'w', encoding='utf-8', newline='') as fp:
            w = csv.writer(fp)
            w.writerow(['case_id', 'unknown_col'])
            w.writerow(['C01', 123])
        self.assertCleanCliError(
            run_cli(BATCH_PY, ['--template', dem, '--matrix', only_id_csv, '--out-dir', out_dir]),
            '有效参数列',
        )

        # Corrupt .xlsx
        bad_xlsx = os.path.join(self.tmp.name, 'corrupt.xlsx')
        with open(bad_xlsx, 'wb') as fp:
            fp.write(b'not a zip archive')
        self.assertCleanCliError(
            run_cli(BATCH_XLSX_PY, ['--template', dem, '--xlsx', bad_xlsx, '--out-dir', out_dir]),
            'Excel',
        )

        # Missing --sheet name in valid .xlsx
        try:
            import openpyxl
        except ImportError:
            return
        good_xlsx = os.path.join(self.tmp.name, 'sheets.xlsx')
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'RealSheet'
        ws.append(['case_id', 'rpm'])
        ws.append(['A01', 30])
        wb.save(good_xlsx)
        self.assertCleanCliError(
            run_cli(BATCH_XLSX_PY, ['--template', dem, '--xlsx', good_xlsx, '--sheet', 'WrongSheet', '--out-dir', out_dir]),
            'RealSheet',
        )

        # Empty .xlsx sheet
        empty_xlsx = os.path.join(self.tmp.name, 'empty.xlsx')
        wb2 = openpyxl.Workbook()
        wb2.save(empty_xlsx)
        self.assertCleanCliError(
            run_cli(BATCH_PY, ['--template', dem, '--matrix', empty_xlsx, '--out-dir', out_dir]),
            '为空',
        )

    def test_batch_duplicate_id_invalid_values_unknown_col_warn_and_corrupt_template(self):
        dem, _, _ = create_synthetic_deck(self.tmp.name)
        out_dir = os.path.join(self.tmp.name, 'b_out')

        # Duplicate case_id
        dup_csv = os.path.join(self.tmp.name, 'dup.csv')
        with open(dup_csv, 'w', encoding='utf-8', newline='') as fp:
            w = csv.writer(fp)
            w.writerow(['case_id', 'rpm'])
            w.writerow(['C01', 30])
            w.writerow(['C01', 40])
        self.assertCleanCliError(
            run_cli(BATCH_PY, ['--template', dem, '--matrix', dup_csv, '--out-dir', out_dir]),
            '重复 case_id',
        )

        # Non-positive timestep_us
        bad_dt_csv = os.path.join(self.tmp.name, 'bad_dt.csv')
        with open(bad_dt_csv, 'w', encoding='utf-8', newline='') as fp:
            w = csv.writer(fp)
            w.writerow(['case_id', 'timestep_us'])
            w.writerow(['C01', -1.5])
        self.assertCleanCliError(
            run_cli(BATCH_PY, ['--template', dem, '--matrix', bad_dt_csv, '--out-dir', out_dir]),
            '必须大于 0',
        )

        # Non-numeric value
        nan_csv = os.path.join(self.tmp.name, 'nan.csv')
        with open(nan_csv, 'w', encoding='utf-8', newline='') as fp:
            w = csv.writer(fp)
            w.writerow(['case_id', 'rpm'])
            w.writerow(['C01', 'fast'])
        self.assertCleanCliError(
            run_cli(BATCH_PY, ['--template', dem, '--matrix', nan_csv, '--out-dir', out_dir]),
            '有效数字',
        )

        # Unknown column alongside valid column -> warns on stderr, still succeeds on dry-run
        warn_csv = os.path.join(self.tmp.name, 'warn.csv')
        with open(warn_csv, 'w', encoding='utf-8', newline='') as fp:
            w = csv.writer(fp)
            w.writerow(['case_id', 'rpm', 'rmp_typo'])
            w.writerow(['C01', 30, 40])
        proc = run_cli(BATCH_PY, ['--template', dem, '--matrix', warn_csv, '--out-dir', out_dir, '--dry-run'])
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn('[WARN]', proc.stderr)
        self.assertIn('rmp_typo', proc.stderr)

        # Corrupt template deck -> fails cleanly before creating out_dir
        bad_tpl = os.path.join(self.tmp.name, 'bad_tpl.dem')
        bad_tpl_data = os.path.join(self.tmp.name, 'bad_tpl_data')
        os.makedirs(bad_tpl_data, exist_ok=True)
        with open(bad_tpl, 'wb') as fp:
            fp.write(b'corrupt')
        with open(os.path.join(bad_tpl_data, '0.h5'), 'wb') as fp:
            fp.write(b'corrupt')
        ok_csv = os.path.join(self.tmp.name, 'ok.csv')
        with open(ok_csv, 'w', encoding='utf-8', newline='') as fp:
            w = csv.writer(fp)
            w.writerow(['case_id', 'rpm'])
            w.writerow(['C01', 30])
        corrupt_out = os.path.join(self.tmp.name, 'corrupt_out')
        self.assertCleanCliError(
            run_cli(BATCH_PY, ['--template', bad_tpl, '--matrix', ok_csv, '--out-dir', corrupt_out]),
            'HDF5',
        )
        self.assertFalse(os.path.exists(corrupt_out))


if __name__ == '__main__':
    unittest.main()
