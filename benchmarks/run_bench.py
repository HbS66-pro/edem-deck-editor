#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Reproducible pure-Python benchmark suite for edem-deck-editor.

Benchmarks HDF5 deck editing, CSV/XLSX batch generation (including legacy Chinese
headers and a 100-case sweep), STL preprocessing/replacement, and negative CLI
boundary guards using synthetic decks inside a temporary directory.

Scope boundary: this suite does NOT invoke the commercial Altair EDEM solver or
launch the EDEM GUI, and does NOT measure DEM solve speed or optional STEP/OCP
tessellation.

Examples:
  python benchmarks/run_bench.py
  python benchmarks/run_bench.py --out-dir benchmarks --repeats 5
"""
import argparse
import contextlib
import csv
import hashlib
import importlib.util
import io
import json
import math
import os
import platform
import struct
import subprocess
import sys
import tempfile
import time

import h5py
import numpy as np

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS_DIR = os.path.join(REPO_ROOT, 'scripts')
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import edem_batch  # noqa: E402
import edem_geometry as egeo  # noqa: E402
import edem_set_param as esp  # noqa: E402

SET_PARAM_PY = os.path.join(SCRIPTS_DIR, 'edem_set_param.py')
BATCH_PY = os.path.join(SCRIPTS_DIR, 'edem_batch.py')
BATCH_XLSX_PY = os.path.join(SCRIPTS_DIR, 'edem_batch_from_xlsx.py')

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, 'reconfigure'):
        _stream.reconfigure(errors='replace')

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


# ---------------------------------------------------------------- Helpers

def _env_info():
    """Return strictly non-identifying runtime metadata."""
    return {
        'os': platform.system(),
        'arch': platform.machine(),
        'cpu_count': os.cpu_count() or 1,
        'python_version': platform.python_version(),
    }


def _sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as fp:
        for chunk in iter(lambda: fp.read(65536), b''):
            h.update(chunk)
    return h.hexdigest()


def _snapshot_hashes(file_map):
    return {label: _sha256(path) for label, path in file_map.items() if os.path.isfile(path)}


def _hashes_match(before, after):
    return bool(before) and before == after


def _percentile(values, pct):
    ordered = sorted(values)
    if not ordered:
        return 0.0
    if len(ordered) == 1:
        return ordered[0]
    rank = (pct / 100.0) * (len(ordered) - 1)
    lo = int(math.floor(rank))
    hi = int(math.ceil(rank))
    if lo == hi:
        return ordered[lo]
    frac = rank - lo
    return ordered[lo] * (1.0 - frac) + ordered[hi] * frac


def _stats_ms(samples_s):
    ms = [s * 1000.0 for s in samples_s]
    return {
        'runs': len(ms),
        'median_ms': round(_percentile(ms, 50), 3),
        'p95_ms': round(_percentile(ms, 95), 3),
        'min_ms': round(min(ms), 3),
        'max_ms': round(max(ms), 3),
    }


def _stats_s(samples_s, cases=None):
    med = _percentile(samples_s, 50)
    out = {
        'runs': len(samples_s),
        'median_s': round(med, 4),
        'p95_s': round(_percentile(samples_s, 95), 4),
        'min_s': round(min(samples_s), 4),
        'max_s': round(max(samples_s), 4),
    }
    if cases is not None and med > 0:
        out['cases'] = int(cases)
        out['cases_per_s'] = round(cases / med, 2)
    return out


def _run_cli(script_path, args):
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


def _quiet_call(fn, *args, **kwargs):
    buf_out = io.StringIO()
    buf_err = io.StringIO()
    with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
        return fn(*args, **kwargs)


# ---------------------------------------------------------------- Synthetic builders

def create_synthetic_deck(base_dir, name='template', multi_sphere=False):
    """Build a minimal EDEM 2022.1 synthetic deck (.dem, _data/0.h5, _data/1.h5, .dfg)."""
    dem_path = os.path.join(base_dir, f'{name}.dem')
    data_dir = os.path.join(base_dir, f'{name}_data')
    os.makedirs(data_dir, exist_ok=True)
    h5_path = os.path.join(data_dir, '0.h5')
    shard1_path = os.path.join(data_dir, '1.h5')
    dfg_path = os.path.join(base_dir, f'{name}.dfg')

    with h5py.File(dem_path, 'w') as fd:
        fd.attrs['current file version'] = np.uint32(2622234)
        fd.attrs['original file version'] = np.uint32(2622234)
        fd.attrs['num timesteps'] = np.int32(5)

    with h5py.File(shard1_path, 'w') as f1:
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
        if multi_sphere:
            s1 = np.zeros(2, dtype=SPHERE_DTYPE)
            s1[0] = (b'sphere 0', 0.008, 0.008, [-0.005, 0.0, 0.0])
            s1[1] = (b'sphere 1', 0.006, 0.006, [0.005, 0.0, 0.0])
            p1.create_dataset('spheres', data=s1)
            p1.attrs['raw volume'] = np.float64(0.0)
            p1.attrs['raw mass'] = np.float64(0.0)
            p1.attrs['raw inertia'] = np.zeros(3, dtype=np.float64)
        else:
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

        pm = cd.create_group('PhysicsModels')
        for cat in ('SurfaceSurface', 'SurfaceGeometry'):
            cg = pm.create_group(cat)
            cg.create_group('Hertz-Mindlin (no slip)')
            rf = cg.create_group('Standard Rolling Friction')
            rf.attrs['enable rolling friction'] = np.uint8(0)
            cg.create_dataset('order', data=np.array([b'Hertz-Mindlin (no slip)'], dtype=dt_ascii))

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

    return dem_path, data_dir, h5_path, dfg_path


def _cube_triangles(bounds_mm=(0.0, 100.0, 0.0, 100.0, 0.0, 100.0), inward=False):
    x0, x1, y0, y1, z0, z1 = bounds_mm
    v = np.array([
        [x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
        [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1],
    ], dtype=np.float64)
    t = np.array([
        [0, 2, 1], [0, 3, 2],
        [4, 5, 6], [4, 6, 7],
        [0, 1, 5], [0, 5, 4],
        [2, 3, 7], [2, 7, 6],
        [0, 4, 7], [0, 7, 3],
        [1, 2, 6], [1, 6, 5],
    ], dtype=np.uint32)
    if inward:
        t = t[:, [0, 2, 1]]
    return v, t


def _write_binary_stl(path, verts, tris, extra_degenerate=False, solid_prefix=False):
    tri_list = list(tris)
    if extra_degenerate:
        tri_list.append([0, 0, 1])
    header = b'solid misleading_binary_header' if solid_prefix else b'binary stl bench'
    header = header.ljust(80, b'\x00')[:80]
    with open(path, 'wb') as fp:
        fp.write(header)
        fp.write(struct.pack('<I', len(tri_list)))
        for idx in tri_list:
            p0, p1, p2 = verts[idx[0]], verts[idx[1]], verts[idx[2]]
            n = np.cross(p1 - p0, p2 - p0)
            norm = np.linalg.norm(n)
            if norm > 0:
                n = n / norm
            fp.write(struct.pack('<3f', float(n[0]), float(n[1]), float(n[2])))
            for pt in (p0, p1, p2):
                fp.write(struct.pack('<3f', float(pt[0]), float(pt[1]), float(pt[2])))
            fp.write(struct.pack('<H', 0))


def _write_ascii_stl(path, verts, tris, extra_degenerate=False):
    lines = ['solid bench_cube']
    tri_list = list(tris)
    if extra_degenerate:
        tri_list.append([1, 1, 2])
    for idx in tri_list:
        p0, p1, p2 = verts[idx[0]], verts[idx[1]], verts[idx[2]]
        lines.append('  facet normal 0 0 0')
        lines.append('    outer loop')
        for pt in (p0, p1, p2):
            lines.append(f'      vertex {pt[0]:.8f} {pt[1]:.8f} {pt[2]:.8f}')
        lines.append('    endloop')
        lines.append('  endfacet')
    lines.append('endsolid bench_cube')
    with open(path, 'w', encoding='utf-8') as fp:
        fp.write('\n'.join(lines) + '\n')


def _create_geom_deck(base_dir, name='gdeck', num_ts=1, old_origin_z=0.085, factory_ts0_z=0.085):
    dem_path = os.path.join(base_dir, f'{name}.dem')
    data_dir = os.path.join(base_dir, f'{name}_data')
    os.makedirs(data_dir, exist_ok=True)
    h5_path = os.path.join(data_dir, '0.h5')
    dfg_path = os.path.join(base_dir, f'{name}.dfg')

    with h5py.File(dem_path, 'w') as fd:
        fd.attrs['current file version'] = np.uint32(2622234)
        fd.attrs['original file version'] = np.uint32(2622234)
        fd.attrs['num timesteps'] = np.int32(num_ts)

    v_init, t_init = _cube_triangles((0.0, 0.2, 0.0, 0.2, 0.0, 0.2))
    factory_bbox = np.array([[0.02, 0.02, 0.02], [0.08, 0.08, 0.08]], dtype=np.float64)

    old_gt = np.eye(4, dtype=np.float64)
    old_gt[2, 3] = old_origin_z
    fac_gt = np.eye(4, dtype=np.float64)
    fac_gt[2, 3] = factory_ts0_z

    with h5py.File(h5_path, 'w') as f:
        cd = f.create_group('CreatorData/0')
        cd.attrs['gravity'] = np.array([0.0, -9.81, 0.0], dtype=np.float64)

        dom = cd.create_group('Domain')
        dom.attrs['domain min'] = np.array([-0.05, -0.05, -0.05], dtype=np.float64)
        dom.attrs['domain max'] = np.array([0.15, 0.15, 0.15], dtype=np.float64)
        dom.attrs['domain xPeriodic'] = np.uint8(0)
        dom.attrs['domain yPeriodic'] = np.uint8(0)
        dom.attrs['domain zPeriodic'] = np.uint8(1)

        gg_root = cd.create_group('GeometryGroups')
        ts_gg_root = f.create_group('TimestepData/0/GeometryGroups')

        g0 = gg_root.create_group('0')
        g0.attrs['name'] = np.bytes_(b'mill')
        g0.attrs['material name'] = np.bytes_(b'Wall')
        g0.attrs['origin'] = np.array([0.0, 0.0, old_origin_z], dtype=np.float64)
        g0.attrs['translation'] = np.array([0.0, 0.0, 0.01], dtype=np.float64)
        g0.attrs['velocity'] = np.array([0.0, 0.0, 0.02], dtype=np.float64)
        g0.attrs['centre of mass'] = np.zeros(3, dtype=np.float64)
        g0.attrs['point of action'] = np.zeros(3, dtype=np.float64)
        g0.attrs['reset velocities'] = np.uint8(1)
        g0.attrs['closed'] = np.uint8(1)
        g0.attrs['mass'] = np.float64(10.0)
        g0.attrs['mass auto calc'] = np.uint8(1)
        g0.attrs['moi auto calc'] = np.uint8(1)
        g0.create_dataset('coords', data=v_init)
        g0.create_dataset('triangle nodes', data=t_init)
        g0.create_dataset('vertex ids', data=np.arange(1000, 1000 + len(v_init), dtype=np.uint32))
        g0.create_dataset('triangle ids', data=np.arange(2000, 2000 + len(t_init), dtype=np.uint32))
        g0.create_dataset('bounding box', data=np.vstack([v_init.min(0), v_init.max(0)]))
        g0.create_dataset('force torque', data=np.zeros((len(t_init), 7), dtype=np.float64))
        g0.create_dataset('moment of inertia', data=np.ones(6, dtype=np.float64))
        g0.create_dataset('user transform', data=old_gt)
        g0.create_dataset('simulation transform', data=np.eye(4, dtype=np.float64))
        g0.create_group('Factories')
        k0 = g0.create_group('Kinematics/0')
        k0.attrs['name'] = np.bytes_(b'Rot_0')
        k0.attrs['type'] = np.bytes_(b'Linear Rotation')
        k0.attrs['initial angular velocity'] = np.float64(-2.0)
        sp0 = np.zeros((), dtype=PT3_DTYPE)
        sp0['xyz'] = [0.0, 0.0, 0.0]
        ep0 = np.zeros((), dtype=PT3_DTYPE)
        ep0['xyz'] = [0.0, 0.0, 1.0]
        k0.create_dataset('start point', data=sp0)
        k0.create_dataset('end point', data=ep0)

        tg0 = ts_gg_root.create_group('0')
        tg0.attrs['size'] = np.uint32(len(t_init))
        tg0.attrs['centre of mass'] = np.zeros(3, dtype=np.float64)
        tg0.attrs['point of action'] = np.zeros(3, dtype=np.float64)
        tg0.attrs['translation'] = np.zeros(3, dtype=np.float64)
        tg0.attrs['velocity'] = np.zeros(3, dtype=np.float64)
        tg0.create_dataset('force torque', data=np.ones((len(t_init), 7), dtype=np.float64))
        tg0.create_dataset('global transform', data=old_gt)
        tg0.create_dataset('simulation transform', data=np.eye(4, dtype=np.float64))
        tk0 = tg0.create_group('Kinematics/0')
        tk0.create_dataset('global transform', data=old_gt)

        g1 = gg_root.create_group('1')
        g1.attrs['name'] = np.bytes_(b'Ball_factory')
        g1.attrs['origin'] = np.zeros(3, dtype=np.float64)
        g1.attrs['reset velocities'] = np.uint8(1)
        g1.create_dataset('coords', data=v_init * 0.1)
        g1.create_dataset('triangle nodes', data=t_init)
        g1.create_dataset('vertex ids', data=np.arange(100, 100 + len(v_init), dtype=np.uint32))
        g1.create_dataset('triangle ids', data=np.arange(200, 200 + len(t_init), dtype=np.uint32))
        g1.create_dataset('bounding box', data=factory_bbox)
        g1.create_dataset('force torque', data=np.zeros((len(t_init), 7), dtype=np.float64))
        g1.create_dataset('moment of inertia', data=np.zeros(6, dtype=np.float64))
        g1.create_dataset('user transform', data=np.eye(4, dtype=np.float64))
        g1.create_dataset('simulation transform', data=np.eye(4, dtype=np.float64))
        g1.create_group('Factories/Ball_factory')
        g1.create_group('Kinematics')

        tg1 = ts_gg_root.create_group('1')
        tg1.attrs['size'] = np.uint32(len(t_init))
        tg1.attrs['centre of mass'] = np.zeros(3, dtype=np.float64)
        tg1.attrs['point of action'] = np.zeros(3, dtype=np.float64)
        tg1.create_dataset('force torque', data=np.zeros((len(t_init), 7), dtype=np.float64))
        tg1.create_dataset('global transform', data=fac_gt)
        tg1.create_dataset('simulation transform', data=np.eye(4, dtype=np.float64))

    with open(dfg_path, 'w', encoding='utf-8') as dfg:
        dfg.write("file-version=30.0.3\n")
        dfg.write("PROCESSOR:GENERAL:FIXED TIMESTEP=DOUBLE:1.500000e-06\n")
        dfg.write("PROCESSOR:WRITE:TOTAL=DOUBLE:1\n")
    return dem_path, data_dir, h5_path, dfg_path


# ---------------------------------------------------------------- Positive benchmarks

def bench_single_deck(root_dir, repeats):
    samples_single = []
    samples_multi = []
    passed = True
    details = {}

    for i in range(repeats):
        d1 = os.path.join(root_dir, f'single_r{i}')
        os.makedirs(d1, exist_ok=True)
        dem, data_dir, h5p, dfgp = create_synthetic_deck(d1, name='case')
        t0 = time.perf_counter()
        _quiet_call(esp.main, [
            dem, '--no-backup', '--reset-zero',
            '--rpm', '60', '--clockwise',
            '--diameter-mm', '20', '--radius-material', 'Steel',
            '--material-density', 'Steel=8000',
            '--interaction-sf', 'Steel~Wall=0.62',
            '--interaction-rf', 'Wall~Steel=0.08',
            '--factory-mass', 'Ceramic_factory=3.5', '--fill-duration', '0.5',
            '--ball-count', 'Steel_factory=0',
            '--model-enable', 'SurfaceGeometry=Standard Rolling Friction',
            '--periodic', 'z=0',
            '--timestep', '2.5e-6', '--sim-time', '15',
        ])
        samples_single.append(time.perf_counter() - t0)

        with h5py.File(dem, 'r') as fd:
            ok_ts = int(fd.attrs['num timesteps']) == 1
        ok_shard = not os.path.exists(os.path.join(data_dir, '1.h5'))
        with h5py.File(h5p, 'r') as f:
            cd = f['CreatorData/0']
            omega = float(cd['GeometryGroups/0/Kinematics/0'].attrs['initial angular velocity'])
            ok_omega = abs(omega - (-2.0 * math.pi)) < 1e-6
            p0 = cd['ParticleTypes/0']
            exp_vol = (4.0 / 3.0) * math.pi * (0.01 ** 3)
            exp_mass = 8000.0 * exp_vol
            ok_mass = abs(float(p0.attrs['raw mass']) - exp_mass) < 1e-9
            ok_inertia = abs(float(p0.attrs['raw inertia'][0]) - (0.4 * exp_mass * (0.01 ** 2))) < 1e-12
            f_steel = cd['GeometryGroups/1/Factories/Steel_factory']
            f_cer = cd['GeometryGroups/2/Factories/Ceramic_factory']
            ok_fac = (
                int(f_steel.attrs['enabled']) == 0
                and int(f_cer.attrs['enabled']) == 1
                and int(f_cer.attrs['is mass creation']) == 1
                and abs(float(f_cer.attrs['mass to create']) - 3.5) < 1e-9
                and abs(float(f_cer.attrs['creation rate']) - 7.0) < 1e-9
            )
            inter = cd['Interactions'][()]
            row = [r for r in inter if r['key'] == b'Steel~Wall'][0]
            ok_inter = (
                abs(float(row['restitution']) - 0.5) < 1e-9
                and abs(float(row['staticFriction']) - 0.62) < 1e-9
                and abs(float(row['rollingFriction']) - 0.08) < 1e-9
            )
            ok_periodic = int(cd['Domain'].attrs['domain zPeriodic']) == 0
            ok_model = int(cd['PhysicsModels/SurfaceGeometry/Standard Rolling Friction'].attrs['enable rolling friction']) == 1

        dfg = esp.read_dfg_summary(dfgp)
        ok_dfg = (
            abs(esp.parse_dfg_typed_value(dfg['PROCESSOR:GENERAL:FIXED TIMESTEP']) - 2.5e-6) < 1e-12
            and abs(esp.parse_dfg_typed_value(dfg['PROCESSOR:WRITE:TOTAL']) - 15.0) < 1e-9
        )
        run_ok = all([ok_ts, ok_shard, ok_omega, ok_mass, ok_inertia, ok_fac, ok_inter, ok_periodic, ok_model, ok_dfg])
        passed = passed and run_ok
        details = {
            'density_sync_ok': bool(ok_mass and ok_inertia),
            'interaction_sync_ok': bool(ok_inter),
            'periodic_boundary_ok': bool(ok_periodic),
            'factory_and_model_ok': bool(ok_fac and ok_model),
            'dfg_readback_ok': bool(ok_dfg),
            'reset_zero_ok': bool(ok_ts and ok_shard),
        }

        d2 = os.path.join(root_dir, f'multi_r{i}')
        os.makedirs(d2, exist_ok=True)
        dem_m, _, h5p_m, _ = create_synthetic_deck(d2, name='mcase', multi_sphere=True)
        t1 = time.perf_counter()
        _quiet_call(esp.main, [dem_m, '--no-backup', '--scale', '1.5', '--radius-material', 'Ceramic_Ball'])
        samples_multi.append(time.perf_counter() - t1)

        with h5py.File(h5p_m, 'r') as f:
            sp = f['CreatorData/0/ParticleTypes/1/spheres'][()]
            ok_ms = (
                abs(float(sp[0]['physicalRadius']) - 0.012) < 1e-9
                and abs(float(sp[1]['physicalRadius']) - 0.009) < 1e-9
                and abs(float(sp[0]['pos'][0]) - (-0.0075)) < 1e-9
                and abs(float(sp[1]['pos'][0]) - 0.0075) < 1e-9
            )
        passed = passed and ok_ms
        details['multi_sphere_scale_ok'] = bool(ok_ms)

    return [
        {
            'id': 'single_deck_density_contact_periodic',
            'script': 'scripts/edem_set_param.py',
            'mode': 'in_process',
            'passed': bool(passed and details.get('density_sync_ok') and details.get('interaction_sync_ok') and details.get('periodic_boundary_ok')),
            'timing': _stats_ms(samples_single),
            'checks': {k: v for k, v in details.items() if k != 'multi_sphere_scale_ok'},
        },
        {
            'id': 'single_deck_multi_sphere_scaling',
            'script': 'scripts/edem_set_param.py',
            'mode': 'in_process',
            'passed': bool(details.get('multi_sphere_scale_ok', False)),
            'timing': _stats_ms(samples_multi),
            'checks': {'multi_sphere_scale_ok': details.get('multi_sphere_scale_ok', False)},
        },
    ]


def _write_csv_matrix(path, n_cases):
    rows = []
    with open(path, 'w', encoding='utf-8', newline='') as fp:
        w = csv.writer(fp)
        w.writerow([
            'case_id', 'rpm', 'd_mm:Steel', 'd_mm:Ceramic',
            'count:Steel_factory', 'count:Ceramic_factory',
            'sf:Steel~Wall', 'timestep_us',
        ])
        for idx in range(1, n_cases + 1):
            cid = f'C{idx:03d}'
            rpm = 20 + (idx % 35)
            d_s = 16 + (idx % 10)
            d_c = 12 + (idx % 8) if idx % 5 != 0 else 0
            n_s = 400 + idx * 3
            n_c = 0 if d_c == 0 else (600 + idx * 2)
            sf = round(0.30 + (idx % 40) * 0.01, 2)
            dt_us = round(3.5 + (idx % 10) * 0.4, 2)
            w.writerow([cid, rpm, d_s, d_c, n_s, n_c, sf, dt_us])
            rows.append((cid, rpm, d_s, d_c, n_s, n_c, sf, dt_us))
    return rows


def _verify_csv_batch(out_dir, expected_rows):
    ok_count = 0
    for cid, rpm, d_s, d_c, n_s, n_c, sf, dt_us in expected_rows:
        h5p = os.path.join(out_dir, cid, f'{cid}_data', '0.h5')
        dfgp = os.path.join(out_dir, cid, f'{cid}.dfg')
        if not (os.path.isfile(h5p) and os.path.isfile(dfgp)):
            continue
        with h5py.File(h5p, 'r') as f:
            cd = f['CreatorData/0']
            omega = float(cd['GeometryGroups/0/Kinematics/0'].attrs['initial angular velocity'])
            exp_omega = -rpm * 2.0 * math.pi / 60.0
            ok_w = abs(omega - exp_omega) < 1e-6
            ok_rs = abs(float(cd['ParticleTypes/0/spheres'][0]['physicalRadius']) - (d_s / 2000.0)) < 1e-9
            ok_fs = int(cd['GeometryGroups/1/Factories/Steel_factory'].attrs['num to create']) == n_s
            fc = cd['GeometryGroups/2/Factories/Ceramic_factory']
            ok_fc = (int(fc.attrs['enabled']) == 0) if n_c == 0 else (int(fc.attrs['num to create']) == n_c)
            ok_pz = int(cd['Domain'].attrs['domain zPeriodic']) == 1
            inter = cd['Interactions'][()]
            row = [r for r in inter if r['key'] == b'Steel~Wall'][0]
            ok_sf = abs(float(row['staticFriction']) - sf) < 1e-9
        dfg = esp.read_dfg_summary(dfgp)
        ok_dt = abs(esp.parse_dfg_typed_value(dfg['PROCESSOR:GENERAL:FIXED TIMESTEP']) - (dt_us * 1e-6)) < 1e-11
        if all([ok_w, ok_rs, ok_fs, ok_fc, ok_pz, ok_sf, ok_dt]):
            ok_count += 1
    return ok_count


def bench_batch(root_dir, repeats):
    results = []
    tpl_dir = os.path.join(root_dir, 'batch_tpl')
    os.makedirs(tpl_dir, exist_ok=True)
    dem, _, h5p, dfgp = create_synthetic_deck(tpl_dir, name='template')
    tpl_files = {'dem': dem, '0.h5': h5p, 'dfg': dfgp}
    tpl_before = _snapshot_hashes(tpl_files)

    # 1) 20-case CSV
    csv20 = os.path.join(root_dir, 'matrix_20.csv')
    rows20 = _write_csv_matrix(csv20, 20)
    t_csv20 = []
    ok_csv20 = 0
    for i in range(repeats):
        out_dir = os.path.join(root_dir, f'out_csv20_r{i}')
        t0 = time.perf_counter()
        _quiet_call(edem_batch.main, [
            '--template', dem, '--matrix', csv20, '--out-dir', out_dir,
            '--clockwise', '--shell', 'both',
        ])
        t_csv20.append(time.perf_counter() - t0)
        ok_csv20 = _verify_csv_batch(out_dir, rows20)

    results.append({
        'id': 'batch_csv_20_cases',
        'script': 'scripts/edem_batch.py',
        'mode': 'in_process',
        'passed': ok_csv20 == 20 and _hashes_match(tpl_before, _snapshot_hashes(tpl_files)),
        'timing': _stats_s(t_csv20, cases=20),
        'readback_verified': f'{ok_csv20}/20',
        'template_sha256_unchanged': _hashes_match(tpl_before, _snapshot_hashes(tpl_files)),
    })

    # 2) 20-case XLSX with legacy Chinese headers (via edem_batch_from_xlsx.py wrapper)
    try:
        import openpyxl
        has_openpyxl = True
    except ImportError:
        has_openpyxl = False

    if has_openpyxl:
        xlsx20 = os.path.join(root_dir, 'matrix_20_legacy_zh.xlsx')
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = '工况矩阵'
        ws.append(['工况编号', '目标转速 N (r/min)', '钢球直径 d_s (mm)', '瓷球直径 d_c (mm)', '钢球数量 (颗)', '瓷球数量 (颗)', '最小 15%T_R 步长 (μs)'])
        expected_xlsx = []
        for idx in range(1, 21):
            cid = f'L{idx:02d}'
            rpm = 25 + idx
            d_s = 20 + (idx % 6)
            d_c = 14 + (idx % 5)
            n_s = 300 + idx * 10
            n_c = 900 + idx * 15
            dt_us = round(0.70 + idx * 0.05, 2)
            ws.append([cid, rpm, d_s, d_c, n_s, n_c, dt_us])
            expected_xlsx.append((cid, n_s, n_c, dt_us))
        wb.save(xlsx20)

        t_xlsx20 = []
        ok_xlsx20 = 0
        for i in range(repeats):
            out_dir = os.path.join(root_dir, f'out_xlsx20_r{i}')
            t0 = time.perf_counter()
            proc = _run_cli(BATCH_XLSX_PY, [
                '--template', dem, '--xlsx', xlsx20, '--sheet', '工况矩阵',
                '--out-dir', out_dir, '--periodic', 'z=0', '--fill-duration', '0.5',
                '--shell', 'ps1',
            ])
            t_xlsx20.append(time.perf_counter() - t0)
            if proc.returncode != 0 or 'Traceback' in proc.stderr:
                ok_xlsx20 = -1
                break
            ok_xlsx20 = 0
            for cid, n_s, n_c, dt_us in expected_xlsx:
                h5_c = os.path.join(out_dir, cid, f'{cid}_data', '0.h5')
                dfg_c = os.path.join(out_dir, cid, f'{cid}.dfg')
                with h5py.File(h5_c, 'r') as f:
                    cd = f['CreatorData/0']
                    c_ok = (
                        int(cd['GeometryGroups/1/Factories/Steel_factory'].attrs['num to create']) == n_s
                        and int(cd['GeometryGroups/2/Factories/Ceramic_factory'].attrs['num to create']) == n_c
                        and int(cd['Domain'].attrs['domain zPeriodic']) == 0
                    )
                dfg = esp.read_dfg_summary(dfg_c)
                c_ok = c_ok and abs(esp.parse_dfg_typed_value(dfg['PROCESSOR:GENERAL:FIXED TIMESTEP']) - (dt_us * 1e-6)) < 1e-11
                if c_ok:
                    ok_xlsx20 += 1

        results.append({
            'id': 'batch_xlsx_20_cases_legacy_zh',
            'script': 'scripts/edem_batch_from_xlsx.py',
            'mode': 'subprocess',
            'passed': ok_xlsx20 == 20 and _hashes_match(tpl_before, _snapshot_hashes(tpl_files)),
            'timing': _stats_s(t_xlsx20, cases=20),
            'readback_verified': f'{max(ok_xlsx20, 0)}/20',
            'template_sha256_unchanged': _hashes_match(tpl_before, _snapshot_hashes(tpl_files)),
        })
    else:
        results.append({
            'id': 'batch_xlsx_20_cases_legacy_zh',
            'script': 'scripts/edem_batch_from_xlsx.py',
            'mode': 'skipped',
            'passed': None,
            'reason': 'openpyxl not installed',
        })

    # 3) 100-case CSV sweep throughput
    csv100 = os.path.join(root_dir, 'matrix_100.csv')
    rows100 = _write_csv_matrix(csv100, 100)
    t_csv100 = []
    ok_csv100 = 0
    for i in range(repeats):
        out_dir = os.path.join(root_dir, f'out_csv100_r{i}')
        t0 = time.perf_counter()
        _quiet_call(edem_batch.main, [
            '--template', dem, '--matrix', csv100, '--out-dir', out_dir,
            '--clockwise', '--shell', 'both',
        ])
        t_csv100.append(time.perf_counter() - t0)
        ok_csv100 = _verify_csv_batch(out_dir, rows100)

    tpl_unchanged = _hashes_match(tpl_before, _snapshot_hashes(tpl_files))
    results.append({
        'id': 'batch_csv_100_cases_sweep',
        'script': 'scripts/edem_batch.py',
        'mode': 'in_process',
        'passed': ok_csv100 == 100 and tpl_unchanged,
        'timing': _stats_s(t_csv100, cases=100),
        'readback_verified': f'{ok_csv100}/100',
        'template_sha256_unchanged': tpl_unchanged,
    })

    return results


def bench_geometry(root_dir, repeats):
    v_out, t_out = _cube_triangles((0.0, 100.0, 0.0, 100.0, 0.0, 100.0), inward=False)
    v_in, t_in = _cube_triangles((0.0, 100.0, 0.0, 100.0, 0.0, 100.0), inward=True)
    v_big, t_big = _cube_triangles((0.0, 250.0, 0.0, 250.0, 0.0, 250.0), inward=False)

    stl_dir = os.path.join(root_dir, 'stl')
    os.makedirs(stl_dir, exist_ok=True)
    bin_path = os.path.join(stl_dir, 'cube_bin.stl')
    asc_path = os.path.join(stl_dir, 'cube_asc.stl')
    inward_path = os.path.join(stl_dir, 'cube_inward.stl')
    big_path = os.path.join(stl_dir, 'cube_big.stl')

    _write_binary_stl(bin_path, v_out, t_out, extra_degenerate=True, solid_prefix=True)
    _write_ascii_stl(asc_path, v_out, t_out, extra_degenerate=True)
    _write_binary_stl(inward_path, v_in, t_in)
    _write_binary_stl(big_path, v_big, t_big)

    t_stl = []
    stl_ok = True
    for _ in range(repeats):
        t0 = time.perf_counter()
        for path in (asc_path, bin_path):
            parts = egeo.load_stl(path, units='mm')
            res = egeo.build_combined_mesh(parts)
            stl_ok = stl_ok and (
                res['n_verts'] == 8
                and res['n_tris'] == 12
                and res['closed'] == 1
                and res['dropped_degenerate'] == 1
                and res['orient_mismatch'] == 0
                and not res['flipped']
                and abs(res['surface_magnitude'] - 0.06) < 1e-9
                and abs(res['enclosed_magnitude'] - 0.001) < 1e-9
            )
        in_parts = egeo.load_stl(inward_path, units='mm')
        in_res = egeo.build_combined_mesh(in_parts)
        stl_ok = stl_ok and (
            in_res['closed'] == 1
            and in_res['flipped'] is True
            and in_res['orient_mismatch'] == 0
            and abs(in_res['enclosed_magnitude'] - 0.001) < 1e-9
        )
        t_stl.append(time.perf_counter() - t0)

    t_replace = []
    rep_ok = True
    for i in range(repeats):
        gd = os.path.join(root_dir, f'geom_rep_r{i}')
        os.makedirs(gd, exist_ok=True)
        dem, data_dir, h5p, _ = _create_geom_deck(gd, name='rep', num_ts=1, old_origin_z=0.085, factory_ts0_z=0.085)

        t0 = time.perf_counter()
        _quiet_call(esp.main, [dem, '--replace-geometry', f'mill={big_path}', '--no-backup'])
        t_replace.append(time.perf_counter() - t0)

        with h5py.File(h5p, 'r') as f:
            g0 = f['CreatorData/0/GeometryGroups/0']
            g1 = f['CreatorData/0/GeometryGroups/1']
            ids_disjoint = (
                not (set(g0['vertex ids'][()].tolist()) & set(g1['vertex ids'][()].tolist()))
                and not (set(g0['triangle ids'][()].tolist()) & set(g1['triangle ids'][()].tolist()))
            )
            tg0 = f['TimestepData/0/GeometryGroups/0']
            tg1 = f['TimestepData/0/GeometryGroups/1']
            ts0_ok = (
                int(tg0.attrs['size']) == 12
                and np.allclose(tg0['global transform'][()], np.eye(4))
                and np.allclose(tg1['global transform'][()][:3, 3], [0.0, 0.0, 0.085])
            )
            dom = f['CreatorData/0/Domain']
            dom_ok = (
                np.allclose(dom.attrs['domain min'], [-0.05, -0.05, -0.05])
                and np.allclose(dom.attrs['domain max'], [0.255, 0.255, 0.255])
            )
            rep_ok = rep_ok and ids_disjoint and ts0_ok and dom_ok

    # Creator frame promotion preservation check
    pd = os.path.join(root_dir, 'geom_promote')
    os.makedirs(pd, exist_ok=True)
    dem_p, data_p, h5_p, _ = _create_geom_deck(pd, name='promo', num_ts=6, old_origin_z=0.085, factory_ts0_z=0.085)
    h5_5 = os.path.join(data_p, '5.h5')
    v_p, t_p = _cube_triangles((0.0, 0.3, 0.0, 0.3, 0.0, 0.3))
    v_p = np.vstack([v_p, np.array([[0.15, 0.15, 0.0]])])
    t_p = np.vstack([t_p[1:], np.array([[0, 8, 1], [0, 2, 8]], dtype=np.uint32)])
    with h5py.File(h5_p, 'r') as f0, h5py.File(h5_5, 'w') as f5:
        c_root = f5.create_group('CreatorData')
        f0.copy('CreatorData/0', c_root, name='5')
        g0 = c_root['5/GeometryGroups/0']
        for k in ('coords', 'triangle nodes', 'bounding box'):
            del g0[k]
        g0.create_dataset('coords', data=v_p)
        g0.create_dataset('triangle nodes', data=t_p)
        g0.create_dataset('bounding box', data=np.vstack([v_p.min(0), v_p.max(0)]))
        g0.attrs['origin'] = np.zeros(3, dtype=np.float64)
        c_root['5/Domain'].attrs['domain max'] = np.array([0.32, 0.32, 0.32], dtype=np.float64)

    t_promo = time.perf_counter()
    _quiet_call(esp.main, [dem_p, '--promote-creator-frame', '5', '--no-backup'])
    promo_ms = round((time.perf_counter() - t_promo) * 1000.0, 3)

    with h5py.File(h5_p, 'r') as f0:
        promo_ok = (
            sorted(os.listdir(data_p)) == ['0.h5']
            and f0['CreatorData/0/GeometryGroups/0/triangle nodes'].shape[0] == 13
            and np.allclose(f0['CreatorData/0/Domain'].attrs['domain max'], [0.32, 0.32, 0.32])
            and np.allclose(f0['TimestepData/0/GeometryGroups/1/global transform'][()][:3, 3], [0.0, 0.0, 0.085])
        )

    return [
        {
            'id': 'geometry_stl_weld_and_normal_flip',
            'script': 'scripts/edem_geometry.py',
            'mode': 'in_process',
            'passed': bool(stl_ok),
            'timing': _stats_ms(t_stl),
            'checks': {
                'ascii_and_binary_weld': bool(stl_ok),
                'degenerate_removed': bool(stl_ok),
                'inward_normal_auto_flip': bool(stl_ok),
            },
        },
        {
            'id': 'geometry_deck_replace_and_frame_preserve',
            'script': 'scripts/edem_set_param.py',
            'mode': 'in_process',
            'passed': bool(rep_ok and promo_ok),
            'timing': _stats_ms(t_replace),
            'checks': {
                'non_overlapping_ids_and_domain_expand': bool(rep_ok),
                'factory_ts0_offset_preserved': bool(rep_ok),
                'creator_frame_promotion_ok': bool(promo_ok),
            },
            'promote_creator_frame_ms': promo_ms,
        },
    ]


# ---------------------------------------------------------------- Negative boundary suite

def bench_negative_boundaries(root_dir):
    neg_dir = os.path.join(root_dir, 'negative')
    os.makedirs(neg_dir, exist_ok=True)
    dem, data_dir, h5p, dfgp = create_synthetic_deck(neg_dir, name='tpl')
    tpl_files = {'dem': dem, '0.h5': h5p, '1.h5': os.path.join(data_dir, '1.h5'), 'dfg': dfgp}
    out_dir = os.path.join(neg_dir, 'out')

    # Orphan .dem without _data/0.h5
    orphan_dem = os.path.join(neg_dir, 'orphan.dem')
    with h5py.File(orphan_dem, 'w') as fd:
        fd.attrs['num timesteps'] = 1

    # Corrupt HDF5
    bad_dem = os.path.join(neg_dir, 'corrupt.dem')
    bad_data = os.path.join(neg_dir, 'corrupt_data')
    os.makedirs(bad_data, exist_ok=True)
    bad_h5 = os.path.join(bad_data, '0.h5')
    with open(bad_dem, 'wb') as fp:
        fp.write(b'not hdf5 data')
    with open(bad_h5, 'wb') as fp:
        fp.write(b'not hdf5 data')

    # Empty CSV
    empty_csv = os.path.join(neg_dir, 'empty.csv')
    with open(empty_csv, 'w', encoding='utf-8'):
        pass

    # Duplicate case IDs CSV
    dup_csv = os.path.join(neg_dir, 'dup.csv')
    with open(dup_csv, 'w', encoding='utf-8', newline='') as fp:
        w = csv.writer(fp)
        w.writerow(['case_id', 'rpm'])
        w.writerow(['C01', 30])
        w.writerow(['C01', 40])

    # Invalid numeric CSV
    bad_num_csv = os.path.join(neg_dir, 'bad_num.csv')
    with open(bad_num_csv, 'w', encoding='utf-8', newline='') as fp:
        w = csv.writer(fp)
        w.writerow(['case_id', 'rpm'])
        w.writerow(['C01', 'fast'])

    # Orientation-mismatch STL + clean geometry deck
    v_cube, t_cube = _cube_triangles((0.0, 100.0, 0.0, 100.0, 0.0, 100.0))
    t_bad = t_cube.copy()
    t_bad[0] = t_bad[0, [0, 2, 1]]
    bad_stl = os.path.join(neg_dir, 'orient_mismatch.stl')
    _write_binary_stl(bad_stl, v_cube, t_bad)
    good_stl = os.path.join(neg_dir, 'good_cube.stl')
    _write_binary_stl(good_stl, v_cube, t_cube)

    g_dem, g_data, g_h5, g_dfg = _create_geom_deck(neg_dir, name='gneg', num_ts=4)
    g_shard = os.path.join(g_data, '1.h5')
    with h5py.File(g_shard, 'w') as f1:
        f1.attrs['dummy'] = 1
    g_files = {'dem': g_dem, '0.h5': g_h5, '1.h5': g_shard, 'dfg': g_dfg}

    cases = [
        ('missing_dem', SET_PARAM_PY, [os.path.join(neg_dir, 'missing.dem'), '--list'], None),
        ('missing_h5', SET_PARAM_PY, [orphan_dem, '--list'], {'orphan.dem': orphan_dem}),
        ('corrupt_hdf5', SET_PARAM_PY, [bad_dem, '--list'], {'corrupt.dem': bad_dem, 'corrupt_0.h5': bad_h5}),
        ('empty_csv', BATCH_PY, ['--template', dem, '--matrix', empty_csv, '--out-dir', out_dir], tpl_files),
        ('duplicate_case_ids', BATCH_PY, ['--template', dem, '--matrix', dup_csv, '--out-dir', out_dir], tpl_files),
        ('invalid_numeric_set_param', SET_PARAM_PY, [dem, '--no-backup', '--material-density', 'Steel=0'], tpl_files),
        ('invalid_numeric_batch_rpm', BATCH_PY, ['--template', dem, '--matrix', bad_num_csv, '--out-dir', out_dir], tpl_files),
        ('orientation_mismatch_stl', SET_PARAM_PY, [g_dem, '--replace-geometry', f'mill={bad_stl}', '--no-backup'], g_files),
        ('bad_geom_name_with_reset_zero', SET_PARAM_PY, [g_dem, '--replace-geometry', f'nonexistent={good_stl}', '--reset-zero', '--no-backup'], g_files),
    ]

    if importlib.util.find_spec('openpyxl') is not None:
        import openpyxl
        empty_xlsx = os.path.join(neg_dir, 'empty.xlsx')
        wb = openpyxl.Workbook()
        wb.save(empty_xlsx)
        cases.append(('empty_xlsx', BATCH_PY, ['--template', dem, '--matrix', empty_xlsx, '--out-dir', out_dir], tpl_files))

        sheets_xlsx = os.path.join(neg_dir, 'sheets.xlsx')
        wb2 = openpyxl.Workbook()
        ws = wb2.active
        ws.title = 'RealSheet'
        ws.append(['case_id', 'rpm'])
        ws.append(['A01', 30])
        wb2.save(sheets_xlsx)
        cases.append(('unknown_xlsx_sheet', BATCH_XLSX_PY, ['--template', dem, '--xlsx', sheets_xlsx, '--sheet', 'WrongSheet', '--out-dir', out_dir], tpl_files))

    records = []
    for cid, script, args, watch_files in cases:
        before = _snapshot_hashes(watch_files) if watch_files else None
        t0 = time.perf_counter()
        proc = _run_cli(script, args)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        after = _snapshot_hashes(watch_files) if watch_files else None
        sha_ok = _hashes_match(before, after) if watch_files else None
        no_tb = 'Traceback' not in proc.stderr
        nonzero = proc.returncode != 0
        passed = nonzero and no_tb and (sha_ok is not False)
        records.append({
            'id': cid,
            'script': os.path.relpath(script, REPO_ROOT).replace(os.sep, '/'),
            'exit_code': proc.returncode,
            'no_traceback': no_tb,
            'template_sha256_unchanged': sha_ok,
            'elapsed_ms': elapsed_ms,
            'passed': passed,
        })

    return records


# ---------------------------------------------------------------- Report renderer

def render_report(data):
    env = data['env']
    s = data['summary']
    lines = [
        '# edem-deck-editor Benchmark Report',
        '',
        'Generated directly by `benchmarks/run_bench.py` from `benchmarks/results.json`.',
        '',
        '## Scope and Honesty Boundary',
        '',
        'This benchmark measures pure-Python HDF5 deck editing, CSV/XLSX batch generation, and STL mesh preprocessing on synthetic EDEM 2022.1 decks.',
        'It does NOT invoke the commercial Altair EDEM solver, does NOT launch the EDEM GUI, and does NOT measure DEM simulation speed.',
        'Optional `.step`/`.stp` tessellation via `build123d`/`OCP` is also excluded from this benchmark.',
        '',
        '## Environment',
        '',
        '| Key | Value |',
        '|---|---|',
        f"| OS | `{env['os']}` |",
        f"| Arch | `{env['arch']}` |",
        f"| CPU count | `{env['cpu_count']}` |",
        f"| Python | `{env['python_version']}` |",
        f"| Repeats | `{data['repeats']}` |",
        '',
        '## Summary',
        '',
        '| Metric | Result |',
        '|---|---|',
        f"| Positive checks passed | `{s['positive_passed']}/{s['positive_total']}` |",
        f"| Positive checks skipped | `{s['positive_skipped']}` |",
        f"| Negative boundary guards passed | `{s['negative_passed']}/{s['negative_total']}` |",
        f"| Template SHA-256 unchanged (watched negative cases) | `{s['sha256_unchanged_passed']}/{s['sha256_unchanged_total']}` |",
        f"| 100-case CSV batch throughput | `{s['batch_100_cases_per_s']} cases/s` (`{s['batch_100_median_s']} s` median) |",
        '',
        '## Positive Suite',
        '',
        'Single-deck, CSV batch, and STL benchmarks run in-process to avoid Python startup noise.',
        'The legacy Chinese-header `.xlsx` benchmark runs `scripts/edem_batch_from_xlsx.py` as a subprocess to verify wrapper CLI behavior.',
        '',
        '| Case | Script | Mode | Median | P95 | Throughput / Verification | Pass |',
        '|---|---|---|---|---|---|---|',
    ]

    for item in data['positive']:
        if item.get('mode') == 'skipped':
            lines.append(f"| `{item['id']}` | `{item['script']}` | skipped | - | - | {item.get('reason', '')} | SKIP |")
            continue
        t = item['timing']
        if 'median_s' in t:
            med_s = f"{t['median_s']} s"
            p95_s = f"{t['p95_s']} s"
            extra = f"{t['cases_per_s']} cases/s; readback {item['readback_verified']}"
        else:
            med_s = f"{t['median_ms']} ms"
            p95_s = f"{t['p95_ms']} ms"
            if 'promote_creator_frame_ms' in item:
                extra = f"promote frame {item['promote_creator_frame_ms']} ms"
            elif item['id'] == 'geometry_stl_weld_and_normal_flip':
                extra = 'STL weld, degenerate drop, normal flip verified'
            else:
                extra = 'HDF5 readback verified'
        status = 'PASS' if item['passed'] else 'FAIL'
        lines.append(f"| `{item['id']}` | `{item['script']}` | {item['mode']} | {med_s} | {p95_s} | {extra} | {status} |")

    lines.extend([
        '',
        '## Negative Boundary Suite',
        '',
        'Each negative case runs as a real CLI subprocess and must exit non-zero without a `Traceback`.',
        'For every case that targets an existing file or template deck, SHA-256 hashes are compared before and after execution.',
        '',
        '| Case | Script | Exit code | No Traceback | SHA-256 unchanged | Elapsed (ms) | Pass |',
        '|---|---|---|---|---|---|---|',
    ])
    for item in data['negative']:
        sha = 'n/a' if item['template_sha256_unchanged'] is None else ('yes' if item['template_sha256_unchanged'] else 'NO')
        tb = 'yes' if item['no_traceback'] else 'NO'
        status = 'PASS' if item['passed'] else 'FAIL'
        lines.append(f"| `{item['id']}` | `{item['script']}` | {item['exit_code']} | {tb} | {sha} | {item['elapsed_ms']} | {status} |")

    lines.extend([
        '',
        '## Reproduction',
        '',
        '```bash',
        f"python benchmarks/run_bench.py --out-dir benchmarks --repeats {data['repeats']}",
        '```',
        '',
        'All temporary decks, matrices, and STL files are generated inside `tempfile.TemporaryDirectory()` and removed on exit.',
        '',
    ])
    return '\n'.join(lines)


# ---------------------------------------------------------------- CLI

def build_parser():
    parser = argparse.ArgumentParser(
        description='Run reproducible pure-Python benchmarks for edem-deck-editor.',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            'Examples:\n'
            '  python benchmarks/run_bench.py\n'
            '  python benchmarks/run_bench.py --out-dir benchmarks --repeats 5\n'
        ),
    )
    parser.add_argument(
        '--out-dir',
        default='benchmarks',
        help='Directory where results.json and REPORT.md are written (default: benchmarks).',
    )
    parser.add_argument(
        '--repeats',
        type=int,
        default=3,
        help='Number of timed repeats for positive benchmarks (default: 3).',
    )
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.repeats < 1:
        print(f'[ERROR] --repeats must be >= 1, got {args.repeats}', file=sys.stderr)
        return 2

    out_dir = args.out_dir
    if os.path.exists(out_dir) and not os.path.isdir(out_dir):
        print(f'[ERROR] --out-dir is not a directory: {out_dir}', file=sys.stderr)
        return 2
    try:
        os.makedirs(out_dir, exist_ok=True)
    except OSError as exc:
        print(f'[ERROR] Cannot create --out-dir: {exc}', file=sys.stderr)
        return 2

    # Probe write permission before running the suite
    probe_path = os.path.join(out_dir, '.bench_write_probe')
    try:
        with open(probe_path, 'w', encoding='utf-8') as fp:
            fp.write('ok')
        os.remove(probe_path)
    except OSError as exc:
        print(f'[ERROR] --out-dir is not writable: {exc}', file=sys.stderr)
        return 2

    with tempfile.TemporaryDirectory(prefix='edem_bench_') as tmp_root:
        positive = []
        positive.extend(bench_single_deck(tmp_root, args.repeats))
        positive.extend(bench_batch(tmp_root, args.repeats))
        positive.extend(bench_geometry(tmp_root, args.repeats))
        negative = bench_negative_boundaries(tmp_root)

    pos_executed = [p for p in positive if p.get('mode') != 'skipped']
    pos_skipped = len(positive) - len(pos_executed)
    pos_passed = sum(1 for p in pos_executed if p['passed'])
    neg_passed = sum(1 for n in negative if n['passed'])
    sha_watched = [n for n in negative if n['template_sha256_unchanged'] is not None]
    sha_passed = sum(1 for n in sha_watched if n['template_sha256_unchanged'])

    b100 = next((p for p in positive if p['id'] == 'batch_csv_100_cases_sweep'), None)
    summary = {
        'positive_passed': pos_passed,
        'positive_total': len(pos_executed),
        'positive_skipped': pos_skipped,
        'negative_passed': neg_passed,
        'negative_total': len(negative),
        'sha256_unchanged_passed': sha_passed,
        'sha256_unchanged_total': len(sha_watched),
        'batch_100_cases_per_s': b100['timing']['cases_per_s'] if b100 else 0.0,
        'batch_100_median_s': b100['timing']['median_s'] if b100 else 0.0,
    }

    data = {
        'schema_version': '1.0',
        'tool': 'edem-deck-editor',
        'scope': 'pure-Python HDF5 deck editing, CSV/XLSX batch generation, and STL preprocessing (no commercial EDEM solver)',
        'env': _env_info(),
        'repeats': args.repeats,
        'outputs': {
            'results_json': 'benchmarks/results.json',
            'report_md': 'benchmarks/REPORT.md',
        },
        'summary': summary,
        'positive': positive,
        'negative': negative,
    }

    results_path = os.path.join(out_dir, 'results.json')
    report_path = os.path.join(out_dir, 'REPORT.md')
    try:
        with open(results_path, 'w', encoding='utf-8', newline='\n') as fp:
            json.dump(data, fp, indent=2, ensure_ascii=False)
            fp.write('\n')
        with open(report_path, 'w', encoding='utf-8', newline='\n') as fp:
            fp.write(render_report(data))
    except OSError as exc:
        print(f'[ERROR] Failed to write benchmark outputs: {exc}', file=sys.stderr)
        return 2

    all_ok = (pos_passed == len(pos_executed)) and (neg_passed == len(negative))
    status = 'PASS' if all_ok else 'FAIL'
    print(
        f"[{status}] positive={pos_passed}/{len(pos_executed)} "
        f"(skipped={pos_skipped}), negative={neg_passed}/{len(negative)}, "
        f"sha256_unchanged={sha_passed}/{len(sha_watched)}, "
        f"100-case={summary['batch_100_cases_per_s']} cases/s ({summary['batch_100_median_s']} s)"
    )
    return 0 if all_ok else 1


if __name__ == '__main__':
    sys.exit(main())
