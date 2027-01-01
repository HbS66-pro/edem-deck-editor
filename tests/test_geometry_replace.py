#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Unit tests for edem-deck-editor v0.2.0 geometry replacement, --geometry ALL,
--reset-zero creator-frame guard, and --promote-creator-frame.
"""
import contextlib
import csv
import io
import math
import os
import struct
import sys
import tempfile
import unittest

import h5py
import numpy as np

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS_DIR = os.path.join(REPO_ROOT, 'scripts')
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import edem_batch  # noqa: E402
import edem_geometry as egeo  # noqa: E402
import edem_set_param as esp  # noqa: E402

try:
    import build123d as b3d  # noqa: F401
    import OCP  # noqa: F401
    HAS_OCCT = True
except ImportError:
    HAS_OCCT = False

PT3_DTYPE = np.dtype([('xyz', '<f8', (3,))])


def _cube_triangles(bounds_mm=(0.0, 100.0, 0.0, 100.0, 0.0, 100.0), inward=False):
    x0, x1, y0, y1, z0, z1 = bounds_mm
    v = np.array([
        [x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
        [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1],
    ], dtype=np.float64)
    # Outward right-hand winding
    t = np.array([
        [0, 2, 1], [0, 3, 2],  # -Z
        [4, 5, 6], [4, 6, 7],  # +Z
        [0, 1, 5], [0, 5, 4],  # -Y
        [2, 3, 7], [2, 7, 6],  # +Y
        [0, 4, 7], [0, 7, 3],  # -X
        [1, 2, 6], [1, 6, 5],  # +X
    ], dtype=np.uint32)
    if inward:
        t = t[:, [0, 2, 1]]
    return v, t


def _write_binary_stl(path, verts, tris, extra_degenerate=False, solid_prefix=False):
    tri_list = list(tris)
    if extra_degenerate:
        tri_list.append([0, 0, 1])
    header = b'solid misleading_binary_header' if solid_prefix else b'binary stl test'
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
    lines = ['solid test_cube']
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
    lines.append('endsolid test_cube')
    with open(path, 'w', encoding='utf-8') as fp:
        fp.write('\n'.join(lines) + '\n')


def _create_geom_deck(base_dir, name='deck', num_ts=1, multi_rot=False,
                      factory_bbox=None, old_origin_z=0.085, factory_ts0_z=0.085):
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
    if factory_bbox is None:
        factory_bbox = np.array([[0.02, 0.02, 0.02], [0.08, 0.08, 0.08]], dtype=np.float64)
    else:
        factory_bbox = np.asarray(factory_bbox, dtype=np.float64)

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

        # GG/0: primary geometry with legacy origin & TS0 offset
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

        # GG/1: factory geometry (must NOT have TS0 global transform zeroed!)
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

        if multi_rot:
            g2 = gg_root.create_group('2')
            g2.attrs['name'] = np.bytes_(b'EndCap')
            g2.attrs['origin'] = np.zeros(3, dtype=np.float64)
            g2.attrs['reset velocities'] = np.uint8(1)
            g2.create_dataset('coords', data=v_init)
            g2.create_dataset('triangle nodes', data=t_init)
            g2.create_dataset('vertex ids', data=np.arange(500, 500 + len(v_init), dtype=np.uint32))
            g2.create_dataset('triangle ids', data=np.arange(600, 600 + len(t_init), dtype=np.uint32))
            g2.create_dataset('bounding box', data=np.vstack([v_init.min(0), v_init.max(0)]))
            k2 = g2.create_group('Kinematics/0')
            k2.attrs['name'] = np.bytes_(b'Rot_End')
            k2.attrs['type'] = np.bytes_(b'Linear Rotation')
            k2.attrs['initial angular velocity'] = np.float64(1.0)
            sp2 = np.zeros((), dtype=PT3_DTYPE)
            sp2['xyz'] = [0.0, 0.0, 0.0]
            ep2 = np.zeros((), dtype=PT3_DTYPE)
            ep2['xyz'] = [0.0, 0.0, 1.0]
            k2.create_dataset('start point', data=sp2)
            k2.create_dataset('end point', data=ep2)

    with open(dfg_path, 'w', encoding='utf-8') as dfg:
        dfg.write("file-version=30.0.3\n")
        dfg.write("PROCESSOR:GENERAL:FIXED TIMESTEP=DOUBLE:1.500000e-06\n")
        dfg.write("PROCESSOR:WRITE:TOTAL=DOUBLE:1\n")
    return dem_path, data_dir, h5_path, dfg_path


class TestGeometryLoadAndValidate(unittest.TestCase):
    def test_binary_and_ascii_stl_welding_and_degenerate_removal(self):
        v, t = _cube_triangles((0.0, 100.0, 0.0, 100.0, 0.0, 100.0))
        with tempfile.TemporaryDirectory() as tmp:
            bin_path = os.path.join(tmp, 'cube_bin.stl')
            asc_path = os.path.join(tmp, 'cube_asc.stl')
            _write_binary_stl(bin_path, v, t, extra_degenerate=True, solid_prefix=True)
            _write_ascii_stl(asc_path, v, t, extra_degenerate=True)

            for path in (bin_path, asc_path):
                parts = egeo.load_stl(path, units='mm')
                self.assertEqual(len(parts), 1)
                res = egeo.build_combined_mesh(parts)
                self.assertEqual(res['n_verts'], 8)
                self.assertEqual(res['n_tris'], 12)
                self.assertEqual(res['closed'], 1)
                self.assertEqual(res['open_edges'], 0)
                self.assertEqual(res['non_manifold_edges'], 0)
                self.assertEqual(res['orient_mismatch'], 0)
                self.assertEqual(res['dropped_degenerate'], 1)
                self.assertFalse(res['flipped'])
                self.assertAlmostEqual(res['surface_magnitude'], 0.06, places=9)
                self.assertAlmostEqual(res['enclosed_magnitude'], 0.001, places=9)
                np.testing.assert_allclose(res['centre_of_mass'], [0.05, 0.05, 0.05], atol=1e-9)

    def test_inward_normals_auto_flip(self):
        v, t = _cube_triangles((0.0, 100.0, 0.0, 100.0, 0.0, 100.0), inward=True)
        with tempfile.TemporaryDirectory() as tmp:
            stl_path = os.path.join(tmp, 'inward.stl')
            _write_binary_stl(stl_path, v, t)
            parts = egeo.load_stl(stl_path, units='mm')
            res = egeo.build_combined_mesh(parts)
            self.assertEqual(res['closed'], 1)
            self.assertTrue(res['flipped'])
            self.assertAlmostEqual(res['enclosed_magnitude'], 0.001, places=9)
            self.assertEqual(res['orient_mismatch'], 0)

    def test_orientation_mismatch_rejected(self):
        v, t = _cube_triangles((0.0, 1.0, 0.0, 1.0, 0.0, 1.0))
        # Flip only triangle 0 to create local directed-edge conflict
        t_bad = t.copy()
        t_bad[0] = t_bad[0, [0, 2, 1]]
        with self.assertRaises(ValueError) as ctx:
            egeo.process_single_mesh(v, t_bad)
        self.assertIn('orientation_mismatch', str(ctx.exception))

    @unittest.skipUnless(HAS_OCCT, "build123d / OCP not installed")
    def test_step_single_and_multibody_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            box_single = b3d.Box(100, 100, 100)
            single_path = os.path.join(tmp, 'single.step')
            b3d.export_step(box_single, single_path)
            parts = egeo.load_mesh_file(single_path, units='mm', mesh_tol=0.5, mesh_angle=0.2618)
            res = egeo.build_combined_mesh(parts)
            self.assertEqual(res['closed'], 1)
            self.assertAlmostEqual(res['enclosed_magnitude'], 0.001, delta=1e-6)

            # Two touching solids sharing a plane -> must not report cross-body non-manifold
            s1 = b3d.Box(100, 100, 100)
            s1.label = 'Body_A'
            s2 = b3d.Pos(100, 0, 0) * b3d.Box(100, 100, 100)
            s2.label = 'Body_B'
            asm = b3d.Compound(children=[s1, s2], label='TwoBoxAsm')
            multi_path = os.path.join(tmp, 'multi.step')
            b3d.export_step(asm, multi_path)

            all_parts = egeo.load_mesh_file(multi_path, units='mm')
            self.assertEqual(len(all_parts), 2)
            mres = egeo.build_combined_mesh(all_parts)
            self.assertEqual(mres['closed'], 1)
            self.assertEqual(mres['non_manifold_edges'], 0)
            self.assertAlmostEqual(mres['enclosed_magnitude'], 0.002, delta=1e-6)

            # #SolidName filter
            filtered = egeo.load_mesh_file(f'{multi_path}#Body_B', units='mm')
            self.assertEqual(len(filtered), 1)
            self.assertEqual(filtered[0][0], 'Body_B')
            fres = egeo.build_combined_mesh(filtered)
            self.assertAlmostEqual(fres['centre_of_mass'][0], 0.1, delta=1e-5)


class TestGeometryReplaceAndPromotion(unittest.TestCase):
    def test_replace_geometry_ids_ts0_factory_protection_and_domain(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Factory bbox [0.02..0.08] exceeds new smaller cube [0.0..0.05] -> expect [WARN]
            dem, _, h5_path, _ = _create_geom_deck(
                tmp, name='rep', num_ts=1,
                factory_bbox=[[0.02, 0.02, 0.02], [0.08, 0.08, 0.08]],
                old_origin_z=0.085, factory_ts0_z=0.085,
            )
            v_new, t_new = _cube_triangles((0.0, 250.0, 0.0, 250.0, 0.0, 250.0))
            stl_path = os.path.join(tmp, 'big_box.stl')
            _write_binary_stl(stl_path, v_new, t_new)

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                esp.main([dem, '--replace-geometry', f'mill={stl_path}', '--no-backup'])
            out = buf.getvalue()
            self.assertIn('[OK]', out)

            with h5py.File(h5_path, 'r') as f:
                g0 = f['CreatorData/0/GeometryGroups/0']
                g1 = f['CreatorData/0/GeometryGroups/1']
                v0 = set(g0['vertex ids'][()].tolist())
                v1 = set(g1['vertex ids'][()].tolist())
                t0 = set(g0['triangle ids'][()].tolist())
                t1 = set(g1['triangle ids'][()].tolist())
                self.assertFalse(v0 & v1, "vertex ids overlapped with factory!")
                self.assertFalse(t0 & t1, "triangle ids overlapped with factory!")
                np.testing.assert_allclose(g0.attrs['origin'], [0, 0, 0])
                np.testing.assert_allclose(g0.attrs['translation'], [0, 0, 0])
                np.testing.assert_allclose(g0.attrs['velocity'], [0, 0, 0])
                np.testing.assert_allclose(g0['user transform'][()], np.eye(4))
                np.testing.assert_allclose(g0['simulation transform'][()], np.eye(4))
                self.assertEqual(g0.attrs['closed'], 1)
                self.assertAlmostEqual(float(g0.attrs['enclosed magnitude']), 0.25 ** 3, places=9)

                # TS0/GG/0 reset to identity, size synced
                tg0 = f['TimestepData/0/GeometryGroups/0']
                self.assertEqual(int(tg0.attrs['size']), 12)
                self.assertEqual(tg0['force torque'].shape, (12, 7))
                np.testing.assert_allclose(tg0['force torque'][()], 0.0)
                np.testing.assert_allclose(tg0['global transform'][()], np.eye(4))
                np.testing.assert_allclose(tg0['Kinematics/0/global transform'][()], np.eye(4))

                # TS0/GG/1 (factory) MUST retain z=+0.085 offset
                tg1 = f['TimestepData/0/GeometryGroups/1']
                np.testing.assert_allclose(tg1['global transform'][()][:3, 3], [0.0, 0.0, 0.085])

                # Domain expanded outward (0.25 + max(0.005, 0.002) = 0.255) and min not shrunk (-0.05)
                dom = f['CreatorData/0/Domain']
                np.testing.assert_allclose(dom.attrs['domain min'], [-0.05, -0.05, -0.05])
                np.testing.assert_allclose(dom.attrs['domain max'], [0.255, 0.255, 0.255])

            # Now replace with smaller cube to trigger factory clearance [WARN]
            v_small, t_small = _cube_triangles((0.0, 50.0, 0.0, 50.0, 0.0, 50.0))
            stl_small = os.path.join(tmp, 'small_box.stl')
            _write_binary_stl(stl_small, v_small, t_small)
            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                esp.main([dem, '--replace-geometry', f'mill={stl_small}', '--no-backup'])
            self.assertIn('[WARN]', buf2.getvalue())

    def test_geometry_all_and_batch_integration(self):
        with tempfile.TemporaryDirectory() as tmp:
            dem, _, h5_path, _ = _create_geom_deck(tmp, name='mrot', num_ts=1, multi_rot=True)

            # Without --geometry, multi-rotation must still error out
            with self.assertRaises(SystemExit):
                esp.main([dem, '--rpm', '40', '--no-backup'])

            # With --geometry ALL, both Linear Rotation kinematics update
            esp.main([dem, '--geometry', 'ALL', '--rpm', '40', '--clockwise', '--no-backup'])
            expected = -40.0 * 2.0 * math.pi / 60.0
            with h5py.File(h5_path, 'r') as f:
                w0 = float(f['CreatorData/0/GeometryGroups/0/Kinematics/0'].attrs['initial angular velocity'])
                w2 = float(f['CreatorData/0/GeometryGroups/2/Kinematics/0'].attrs['initial angular velocity'])
                self.assertAlmostEqual(w0, expected, places=9)
                self.assertAlmostEqual(w2, expected, places=9)

            # edem_batch.py with --geometry ALL (bare rpm col) and rpm:ALL col
            csv1 = os.path.join(tmp, 'batch1.csv')
            with open(csv1, 'w', encoding='utf-8', newline='') as fp:
                w = csv.writer(fp)
                w.writerow(['case_id', 'rpm'])
                w.writerow(['C01', '30'])
            out1 = os.path.join(tmp, 'out1')
            edem_batch.main(['--template', dem, '--matrix', csv1, '--out-dir', out1,
                             '--geometry', 'ALL', '--clockwise', '--shell', 'none'])
            with h5py.File(os.path.join(out1, 'C01', 'C01_data', '0.h5'), 'r') as f:
                exp30 = -30.0 * 2.0 * math.pi / 60.0
                self.assertAlmostEqual(float(f['CreatorData/0/GeometryGroups/0/Kinematics/0'].attrs['initial angular velocity']), exp30, places=9)
                self.assertAlmostEqual(float(f['CreatorData/0/GeometryGroups/2/Kinematics/0'].attrs['initial angular velocity']), exp30, places=9)

            csv2 = os.path.join(tmp, 'batch2.csv')
            with open(csv2, 'w', encoding='utf-8', newline='') as fp:
                w = csv.writer(fp)
                w.writerow(['case_id', 'rpm:ALL'])
                w.writerow(['C02', '60'])
            out2 = os.path.join(tmp, 'out2')
            edem_batch.main(['--template', dem, '--matrix', csv2, '--out-dir', out2,
                             '--clockwise', '--shell', 'none'])
            with h5py.File(os.path.join(out2, 'C02', 'C02_data', '0.h5'), 'r') as f:
                exp60 = -60.0 * 2.0 * math.pi / 60.0
                self.assertAlmostEqual(float(f['CreatorData/0/GeometryGroups/0/Kinematics/0'].attrs['initial angular velocity']), exp60, places=9)
                self.assertAlmostEqual(float(f['CreatorData/0/GeometryGroups/2/Kinematics/0'].attrs['initial angular velocity']), exp60, places=9)

    def test_reset_zero_guard_and_promote_creator_frame(self):
        with tempfile.TemporaryDirectory() as tmp:
            dem, data_dir, h5_path, _ = _create_geom_deck(
                tmp, name='promo', num_ts=6, old_origin_z=0.085, factory_ts0_z=0.085
            )
            # 1.h5 has CreatorData/1 identical to CreatorData/0 except reset velocities = 0 (must NOT trigger block!)
            h5_1 = os.path.join(data_dir, '1.h5')
            with h5py.File(h5_path, 'r') as f0, h5py.File(h5_1, 'w') as f1:
                c_root = f1.create_group('CreatorData')
                f0.copy('CreatorData/0', c_root, name='1')
                c_root['1/GeometryGroups/0'].attrs['reset velocities'] = np.uint8(0)
            # 5.h5 has an EMPTY CreatorData group (must NOT trigger block)
            h5_empty = os.path.join(data_dir, '2.h5')
            with h5py.File(h5_empty, 'w') as f2:
                f2.create_group('CreatorData')

            mods = egeo.detect_modified_creator_frames(data_dir, h5_path)
            self.assertEqual(mods, [])

            # Now add 5.h5 with genuinely changed GG/0 geometry & origin=[0,0,0]
            h5_5 = os.path.join(data_dir, '5.h5')
            v_new, t_new = _cube_triangles((0.0, 0.3, 0.0, 0.3, 0.0, 0.3))
            # Subdivide one triangle just to make tri count differ (12 -> 14)
            v_new = np.vstack([v_new, np.array([[0.15, 0.15, 0.0]])])
            t_new = np.vstack([t_new[1:], np.array([[0, 8, 1], [0, 2, 8]], dtype=np.uint32)])
            with h5py.File(h5_path, 'r') as f0, h5py.File(h5_5, 'w') as f5:
                c_root = f5.create_group('CreatorData')
                f0.copy('CreatorData/0', c_root, name='5')
                g0 = c_root['5/GeometryGroups/0']
                del g0['coords']
                del g0['triangle nodes']
                del g0['bounding box']
                g0.create_dataset('coords', data=v_new)
                g0.create_dataset('triangle nodes', data=t_new)
                g0.create_dataset('bounding box', data=np.vstack([v_new.min(0), v_new.max(0)]))
                g0.attrs['origin'] = np.zeros(3, dtype=np.float64)
                g0.attrs['reset velocities'] = np.uint8(0)
                c_root['5/Domain'].attrs['domain max'] = np.array([0.32, 0.32, 0.32], dtype=np.float64)

            # --reset-zero without force must BLOCK
            with self.assertRaises(SystemExit) as ctx:
                esp.main([dem, '--reset-zero', '--no-backup'])
            self.assertIn('--promote-creator-frame 5', str(ctx.exception))
            self.assertTrue(os.path.exists(h5_5))

            # --promote-creator-frame 5 must promote GG/0 & Domain, reset TS0/GG/0, keep TS0/GG/1 offset
            esp.main([dem, '--promote-creator-frame', '5', '--no-backup'])
            self.assertEqual(sorted(os.listdir(data_dir)), ['0.h5'])
            with h5py.File(dem, 'r') as fd:
                self.assertEqual(int(fd.attrs['num timesteps']), 1)
            with h5py.File(h5_path, 'r') as f0:
                g0 = f0['CreatorData/0/GeometryGroups/0']
                self.assertEqual(g0['triangle nodes'].shape[0], 13)
                np.testing.assert_allclose(g0.attrs['origin'], [0, 0, 0])
                self.assertEqual(int(g0.attrs['reset velocities']), 1)
                np.testing.assert_allclose(f0['CreatorData/0/Domain'].attrs['domain max'], [0.32, 0.32, 0.32])
                np.testing.assert_allclose(f0['TimestepData/0/GeometryGroups/0/global transform'][()], np.eye(4))
                self.assertEqual(int(f0['TimestepData/0/GeometryGroups/0'].attrs['size']), 13)
                np.testing.assert_allclose(f0['TimestepData/0/GeometryGroups/1/global transform'][()][:3, 3], [0, 0, 0.085])

    def test_force_discard_creator_frames(self):
        with tempfile.TemporaryDirectory() as tmp:
            dem, data_dir, h5_path, _ = _create_geom_deck(tmp, name='disc', num_ts=3)
            h5_2 = os.path.join(data_dir, '2.h5')
            with h5py.File(h5_path, 'r') as f0, h5py.File(h5_2, 'w') as f2:
                c_root = f2.create_group('CreatorData')
                f0.copy('CreatorData/0', c_root, name='2')
                c_root['2/Domain'].attrs['domain max'] = np.array([0.99, 0.99, 0.99])

            esp.main([dem, '--reset-zero', '--force-discard-creator-frames', '--no-backup'])
            self.assertEqual(sorted(os.listdir(data_dir)), ['0.h5'])
            with h5py.File(dem, 'r') as fd:
                self.assertEqual(int(fd.attrs['num timesteps']), 1)

    def test_bad_geom_name_with_reset_zero_leaves_shards_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            dem, data_dir, _, _ = _create_geom_deck(tmp, name='safe', num_ts=4)
            h5_1 = os.path.join(data_dir, '1.h5')
            with h5py.File(h5_1, 'w') as f1:
                f1.attrs['dummy'] = 1
            v, t = _cube_triangles((0.0, 100.0, 0.0, 100.0, 0.0, 100.0))
            stl_path = os.path.join(tmp, 'cube.stl')
            _write_binary_stl(stl_path, v, t)

            with self.assertRaises(SystemExit) as ctx:
                esp.main([dem, '--replace-geometry', f'nonexistent={stl_path}', '--reset-zero', '--no-backup'])
            self.assertIn('预校验目标几何失败', str(ctx.exception))
            self.assertTrue(os.path.exists(h5_1), "Shard 1.h5 must NOT be deleted on target error!")
            with h5py.File(dem, 'r') as fd:
                self.assertEqual(int(fd.attrs['num timesteps']), 4)

    def test_missing_path_with_hash_in_dir_is_not_truncated(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = os.path.join(tmp, 'dir#1', 'missing.step')
            left, right = egeo._split_step_spec(missing)
            self.assertEqual(left, missing)
            self.assertIsNone(right)
            with self.assertRaises(FileNotFoundError) as ctx:
                egeo.load_mesh_file(missing)
            self.assertIn(missing, str(ctx.exception))

    def test_promote_clears_force_torque_and_syncs_new_kinematic(self):
        with tempfile.TemporaryDirectory() as tmp:
            dem, data_dir, h5_path, _ = _create_geom_deck(tmp, name='kinp', num_ts=6)
            h5_5 = os.path.join(data_dir, '5.h5')
            v_new, t_new = _cube_triangles((0.0, 0.25, 0.0, 0.25, 0.0, 0.25))
            with h5py.File(h5_path, 'r') as f0, h5py.File(h5_5, 'w') as f5:
                c_root = f5.create_group('CreatorData')
                f0.copy('CreatorData/0', c_root, name='5')
                g0 = c_root['5/GeometryGroups/0']
                del g0['coords']
                del g0['bounding box']
                del g0['force torque']
                g0.create_dataset('coords', data=v_new)
                g0.create_dataset('bounding box', data=np.vstack([v_new.min(0), v_new.max(0)]))
                g0.create_dataset('force torque', data=np.full((len(t_new), 7), 42.0, dtype=np.float64))
                g0.attrs['origin'] = np.zeros(3, dtype=np.float64)
                k1 = g0.create_group('Kinematics/1')
                k1.attrs['name'] = np.bytes_(b'Rot_Extra')
                k1.attrs['type'] = np.bytes_(b'Linear Rotation')
                k1.create_dataset('local transform', data=np.eye(4, dtype=np.float64))

            esp.main([dem, '--promote-creator-frame', '5', '--no-backup'])
            with h5py.File(h5_path, 'r') as f0:
                ft = f0['CreatorData/0/GeometryGroups/0/force torque'][()]
                np.testing.assert_allclose(ft, 0.0)
                tk1_gt = f0['TimestepData/0/GeometryGroups/0/Kinematics/1/global transform'][()]
                np.testing.assert_allclose(tk1_gt, np.eye(4))


if __name__ == '__main__':
    unittest.main()
