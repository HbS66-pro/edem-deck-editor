#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Self-contained demo for edem-deck-editor that runs without Altair EDEM installed.

Builds a minimal synthetic EDEM 2022.1 template deck (.dem + _data/0.h5 + .dfg),
writes a 3-case CSV parameter matrix, runs scripts/edem_batch.py to generate clean
0-second decks, verifies HDF5 and .dfg readback, and prints a concise summary.

Examples:
  python examples/run_demo_without_edem.py
  python examples/run_demo_without_edem.py --out-dir ./demo_out
"""
import argparse
import csv
import math
import os
import subprocess
import sys
import tempfile

import h5py
import numpy as np

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS_DIR = os.path.join(REPO_ROOT, 'scripts')
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import edem_set_param as esp  # noqa: E402

BATCH_PY = os.path.join(SCRIPTS_DIR, 'edem_batch.py')

MAT_DTYPE = np.dtype([
    ('name', 'S256'),
    ('poisson', '<f8'),
    ('shearMod', '<f8'),
    ('density', '<f8'),
    ('workFunction', '<f8'),
    ('type', '<u4'),
    ('dbId', '<i4'),
])

INTER_DTYPE = np.dtype([
    ('key', 'S512'),
    ('restitution', '<f8'),
    ('staticFriction', '<f8'),
    ('rollingFriction', '<f8'),
])

SPHERE_DTYPE = np.dtype({
    'names': ['name', 'contactRadius', 'physicalRadius', 'pos'],
    'formats': ['S256', '<f8', '<f8', ('<f8', (3,))],
    'offsets': [0, 512, 520, 528],
    'itemsize': 552,
})

PT3_DTYPE = np.dtype([('xyz', '<f8', (3,))])


def create_demo_template(base_dir, name='demo_template'):
    """Create a minimal synthetic EDEM 2022.1 template deck for the demo."""
    dem_path = os.path.join(base_dir, f'{name}.dem')
    data_dir = os.path.join(base_dir, f'{name}_data')
    os.makedirs(data_dir, exist_ok=True)
    h5_path = os.path.join(data_dir, '0.h5')
    dfg_path = os.path.join(base_dir, f'{name}.dfg')

    with h5py.File(dem_path, 'w') as fd:
        fd.attrs['current file version'] = np.uint32(2622234)
        fd.attrs['original file version'] = np.uint32(2622234)
        fd.attrs['num timesteps'] = np.int32(3)

    with h5py.File(os.path.join(data_dir, '1.h5'), 'w') as f1:
        f1.attrs['dummy'] = 1

    dt_ascii = h5py.string_dtype(encoding='ascii', length=None)

    with h5py.File(h5_path, 'w') as f:
        cd = f.create_group('CreatorData/0')
        cd.attrs['gravity'] = np.array([0.0, -9.81, 0.0], dtype=np.float64)

        mats = np.zeros(3, dtype=MAT_DTYPE)
        mats[0] = (b'Steel', 0.30, 7.0e10, 7800.0, 0.0, 0, 1)
        mats[1] = (b'Ceramic', 0.25, 1.0e11, 3600.0, 0.0, 0, 2)
        mats[2] = (b'Wall', 0.30, 7.0e10, 7800.0, 0.0, 1, 3)
        cd.create_dataset('Materials', data=mats)

        inters = np.zeros(3, dtype=INTER_DTYPE)
        inters[0] = (b'Steel~Steel', 0.5, 0.5, 0.01)
        inters[1] = (b'Steel~Wall', 0.5, 0.4, 0.02)
        inters[2] = (b'Ceramic~Wall', 0.4, 0.3, 0.05)
        cd.create_dataset('Interactions', data=inters)

        dom = cd.create_group('Domain')
        dom.attrs['domain min'] = np.array([-0.5, -0.5, -0.5], dtype=np.float64)
        dom.attrs['domain max'] = np.array([0.5, 0.5, 0.5], dtype=np.float64)
        dom.attrs['domain xPeriodic'] = np.uint8(0)
        dom.attrs['domain yPeriodic'] = np.uint8(0)
        dom.attrs['domain zPeriodic'] = np.uint8(1)

        pts = cd.create_group('ParticleTypes')
        p0 = pts.create_group('0')
        p0.attrs['name'] = np.bytes_(b'Steel_Ball')
        p0.attrs['material name'] = np.bytes_(b'Steel')
        p0.attrs['auto properties'] = np.uint8(1)
        p0.attrs['calc props'] = np.uint8(1)
        s0 = np.zeros(1, dtype=SPHERE_DTYPE)
        s0[0] = (b'sphere 0', 0.01, 0.01, [0.0, 0.0, 0.0])
        p0.create_dataset('spheres', data=s0)
        esp._sync_single_sphere_props(p0, 0.01, 7800.0)

        p1 = pts.create_group('1')
        p1.attrs['name'] = np.bytes_(b'Ceramic_Ball')
        p1.attrs['material name'] = np.bytes_(b'Ceramic')
        p1.attrs['auto properties'] = np.uint8(1)
        p1.attrs['calc props'] = np.uint8(1)
        s1 = np.zeros(1, dtype=SPHERE_DTYPE)
        s1[0] = (b'sphere 0', 0.008, 0.008, [0.0, 0.0, 0.0])
        p1.create_dataset('spheres', data=s1)
        esp._sync_single_sphere_props(p1, 0.008, 3600.0)

        ggs = cd.create_group('GeometryGroups')
        g0 = ggs.create_group('0')
        g0.attrs['name'] = np.bytes_(b'Drum')
        g0.attrs['material name'] = np.bytes_(b'Wall')
        k0 = g0.create_group('Kinematics/0')
        k0.attrs['name'] = np.bytes_(b'DrumRot')
        k0.attrs['type'] = np.bytes_(b'Linear Rotation')
        k0.attrs['enabled'] = np.uint8(1)
        k0.attrs['initial angular velocity'] = np.float64(2.0)
        k0.attrs['start time'] = np.float64(0.0)
        k0.attrs['end time'] = np.float64(9999.0)
        sp = np.zeros((), dtype=PT3_DTYPE)
        sp['xyz'] = [0.0, 0.0, 0.0]
        ep = np.zeros((), dtype=PT3_DTYPE)
        ep['xyz'] = [0.0, 0.0, 1.0]
        k0.create_dataset('start point', data=sp)
        k0.create_dataset('end point', data=ep)

        for idx, (fname, pname) in enumerate([('Steel_factory', 'Steel_Ball'), ('Ceramic_factory', 'Ceramic_Ball')], 1):
            gf = ggs.create_group(str(idx))
            gf.attrs['name'] = np.bytes_(fname.encode('ascii'))
            fac = gf.create_group(f'Factories/{fname}')
            fac.attrs['enabled'] = np.uint8(1)
            fac.attrs['unlimited'] = np.uint8(0)
            fac.attrs['is mass creation'] = np.uint8(0)
            fac.attrs['num to create'] = np.int32(500)
            fac.attrs['mass to create'] = np.float64(10.0)
            fac.attrs['creation rate'] = np.float64(1000.0)
            fac.attrs['creation time'] = np.float64(0.0)
            ft = fac.create_group('FactType')
            ft.create_dataset('type names', data=pname.encode('ascii'), dtype=dt_ascii)
            fs = fac.create_group(f'FactSize/{pname}')
            fs.attrs['type'] = np.bytes_(b'fixed')

    dfg_text = "\r\n".join([
        "!format=KEYPATHVALUE",
        "!file-version=30.0.3",
        "PROCESSOR:GENERAL:AUTO TIMESTEP=BOOLEAN:FALSE",
        "PROCESSOR:GENERAL:FIXED TIMESTEP=DOUBLE:1.0e-06",
        "PROCESSOR:GENERAL:AUTO GRIDCELL=BOOLEAN:FALSE",
        "PROCESSOR:GENERAL:GRID CELL SIZE=DOUBLE:0.02",
        "PROCESSOR:GENERAL:TRACK COLLISIONS=BOOLEAN:FALSE",
        "PROCESSOR:GENERAL:NUM THREADS=INT:4",
        "PROCESSOR:WRITE:SELECTIVE SAVE=BOOLEAN:FALSE",
        "PROCESSOR:WRITE:INTERVAL=DOUBLE:0.05",
        "PROCESSOR:WRITE:TOTAL=DOUBLE:10",
        "",
    ])
    with open(dfg_path, 'w', encoding='utf-8', newline='') as fp:
        fp.write(dfg_text)

    return dem_path


def run_demo(out_dir):
    tpl_dir = os.path.join(out_dir, 'template')
    batch_dir = os.path.join(out_dir, 'batch')
    os.makedirs(tpl_dir, exist_ok=True)
    dem_path = create_demo_template(tpl_dir)

    matrix_path = os.path.join(out_dir, 'demo_matrix.csv')
    demo_rows = [
        ('D01', 30, 20, 0, 500, 0, 0.45, 7.5),
        ('D02', 40, 0, 14, 0, 800, 0.55, 5.0),
        ('D03', 45, 18, 16, 300, 600, 0.60, 4.5),
    ]
    with open(matrix_path, 'w', encoding='utf-8', newline='') as fp:
        w = csv.writer(fp)
        w.writerow([
            'case_id', 'rpm', 'd_mm:Steel', 'd_mm:Ceramic',
            'count:Steel_factory', 'count:Ceramic_factory',
            'sf:Steel~Wall', 'timestep_us',
        ])
        w.writerows(demo_rows)

    env = dict(os.environ)
    env['PYTHONIOENCODING'] = 'utf-8'
    proc = subprocess.run(
        [
            sys.executable, BATCH_PY,
            '--template', dem_path,
            '--matrix', matrix_path,
            '--out-dir', batch_dir,
            '--clockwise',
            '--shell', 'both',
        ],
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
        env=env,
    )
    if proc.returncode != 0:
        print('[ERROR] edem_batch.py failed during demo:', file=sys.stderr)
        print(proc.stderr, file=sys.stderr)
        return 1

    print('Verified 3 synthetic cases (no EDEM installation required):')
    print('case_id | rpm | steel_en | ceramic_en | sf(Steel~Wall) | dt_us | timesteps')
    for cid, rpm, d_s, d_c, n_s, n_c, sf, dt_us in demo_rows:
        c_dem = os.path.join(batch_dir, cid, f'{cid}.dem')
        c_h5 = os.path.join(batch_dir, cid, f'{cid}_data', '0.h5')
        c_dfg = os.path.join(batch_dir, cid, f'{cid}.dfg')
        with h5py.File(c_dem, 'r') as fd:
            num_ts = int(fd.attrs['num timesteps'])
            if num_ts != 1:
                print(f'[ERROR] {cid}: expected num timesteps=1, got {num_ts}', file=sys.stderr)
                return 1
        with h5py.File(c_h5, 'r') as f:
            cd = f['CreatorData/0']
            omega = float(cd['GeometryGroups/0/Kinematics/0'].attrs['initial angular velocity'])
            exp_omega = -rpm * 2.0 * math.pi / 60.0
            if abs(omega - exp_omega) > 1e-6:
                print(f'[ERROR] {cid}: angular velocity mismatch', file=sys.stderr)
                return 1
            st_en = int(cd['GeometryGroups/1/Factories/Steel_factory'].attrs['enabled'])
            ce_en = int(cd['GeometryGroups/2/Factories/Ceramic_factory'].attrs['enabled'])
            inter = cd['Interactions'][()]
            row = [r for r in inter if r['key'] == b'Steel~Wall'][0]
            got_sf = float(row['staticFriction'])
            if abs(got_sf - sf) > 1e-9:
                print(f'[ERROR] {cid}: staticFriction mismatch', file=sys.stderr)
                return 1
            if d_s > 0:
                got_r = float(cd['ParticleTypes/0/spheres'][0]['physicalRadius'])
                if abs(got_r - d_s / 2000.0) > 1e-9:
                    print(f'[ERROR] {cid}: Steel radius mismatch', file=sys.stderr)
                    return 1
            if d_c > 0:
                got_r = float(cd['ParticleTypes/1/spheres'][0]['physicalRadius'])
                if abs(got_r - d_c / 2000.0) > 1e-9:
                    print(f'[ERROR] {cid}: Ceramic radius mismatch', file=sys.stderr)
                    return 1
        dfg = esp.read_dfg_summary(c_dfg)
        got_dt_us = esp.parse_dfg_typed_value(dfg['PROCESSOR:GENERAL:FIXED TIMESTEP']) * 1e6
        if abs(got_dt_us - dt_us) > 1e-4:
            print(f'[ERROR] {cid}: timestep mismatch', file=sys.stderr)
            return 1
        print(f'{cid:7s} | {rpm:3d} | {st_en:8d} | {ce_en:10d} | {got_sf:14.2f} | {got_dt_us:5.2f} | {num_ts}')

    print('[OK] Demo completed: 3/3 decks passed HDF5 and .dfg readback.')
    print('     Note: running the generated queue scripts still requires a licensed Altair EDEM installation.')
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        description='Run a self-contained edem-deck-editor demo without Altair EDEM installed.',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            'Examples:\n'
            '  python examples/run_demo_without_edem.py\n'
            '  python examples/run_demo_without_edem.py --out-dir ./demo_out\n'
        ),
    )
    parser.add_argument(
        '--out-dir',
        default=None,
        help='Optional output directory to keep generated demo decks (defaults to a temporary directory).',
    )
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.out_dir is None:
            with tempfile.TemporaryDirectory(prefix='edem_demo_') as tmp_dir:
                return run_demo(tmp_dir)
        if os.path.exists(args.out_dir) and not os.path.isdir(args.out_dir):
            print(f'[ERROR] --out-dir is not a directory: {args.out_dir}', file=sys.stderr)
            return 2
        os.makedirs(args.out_dir, exist_ok=True)
        return run_demo(args.out_dir)
    except OSError as exc:
        print(f'[ERROR] I/O error during demo: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
