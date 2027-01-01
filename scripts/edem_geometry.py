#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
EDEM geometry mesh loading, validation, HDF5 replacement, and CreatorData frame
detection / promotion utilities for edem-deck-editor v0.2.0.

Core dependencies: standard library, numpy, h5py.
Optional dependency: build123d / OCP (lazy-imported only when reading .step / .stp).
"""
import math
import os
import struct

import h5py
import numpy as np


# ---------------------------------------------------------------- Helpers

def _dec(v):
    if isinstance(v, (bytes, np.bytes_)):
        return v.decode('utf-8', errors='replace')
    return str(v)


def _match_name(query, *candidates):
    q = query.strip().lower()
    return any(c is not None and str(c).strip().lower() == q for c in candidates)


def _replace_dataset(grp, key, data):
    """Replace an HDF5 dataset cleanly (delete if exists, then recreate)."""
    if key in grp:
        del grp[key]
    return grp.create_dataset(key, data=data)


def _unit_scale(units):
    u = str(units).strip().lower()
    if u == 'mm':
        return 1e-3
    if u == 'm':
        return 1.0
    raise ValueError(f"不支持的几何单位 {units!r}，仅支持 'mm' 或 'm'。")


def _list_shard_files(data_dir):
    """Return sorted list of (frame_idx, full_path) for numeric k.h5 shards with k > 0."""
    shards = []
    if not os.path.isdir(data_dir):
        return shards
    for fn in os.listdir(data_dir):
        if not fn.lower().endswith('.h5') or fn == '0.h5':
            continue
        stem = fn[:-3]
        if stem.isdigit():
            idx = int(stem)
            if idx > 0:
                shards.append((idx, os.path.join(data_dir, fn)))
    shards.sort(key=lambda item: item[0])
    return shards


def _origin_transform(origin):
    mat = np.eye(4, dtype=np.float64)
    arr = np.asarray(origin, dtype=np.float64).reshape(3)
    mat[:3, 3] = arr
    return mat


# ---------------------------------------------------------------- Mesh loaders

def _parse_stl_ascii(text, scale):
    verts = []
    tris = []
    cur = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.lower().startswith('vertex'):
            parts = line.split()
            if len(parts) < 4:
                raise ValueError(f"ASCII STL vertex 行格式错误: {raw_line!r}")
            cur.append((float(parts[1]) * scale, float(parts[2]) * scale, float(parts[3]) * scale))
            if len(cur) == 3:
                base = len(verts)
                verts.extend(cur)
                tris.append((base, base + 1, base + 2))
                cur = []
    if cur:
        raise ValueError("ASCII STL 文件截断：末尾存在不足 3 个顶点的三角面。")
    return np.asarray(verts, dtype=np.float64), np.asarray(tris, dtype=np.uint32)


def _parse_stl_binary(data, scale):
    n_tris = struct.unpack_from('<I', data, 80)[0]
    if n_tris == 0:
        return np.zeros((0, 3), dtype=np.float64), np.zeros((0, 3), dtype=np.uint32)
    dtype = np.dtype([
        ('normal', '<f4', (3,)),
        ('v', '<f4', (3, 3)),
        ('attr', '<u2'),
    ])
    records = np.frombuffer(data, dtype=dtype, count=n_tris, offset=84)
    verts = records['v'].reshape(-1, 3).astype(np.float64) * scale
    tris = np.arange(n_tris * 3, dtype=np.uint32).reshape(n_tris, 3)
    return verts, tris


def load_stl(path, units='mm'):
    """Read a binary or ASCII STL file. Returns [(stem, verts_m, tris)]."""
    if not os.path.isfile(path):
        raise FileNotFoundError(f"STL 文件不存在: {path}")
    scale = _unit_scale(units)
    with open(path, 'rb') as fp:
        data = fp.read()
    is_binary = False
    if len(data) >= 84:
        n_tris = struct.unpack_from('<I', data, 80)[0]
        if 84 + 50 * n_tris == len(data):
            is_binary = True
    if is_binary:
        verts, tris = _parse_stl_binary(data, scale)
    else:
        try:
            text = data.decode('utf-8')
        except UnicodeDecodeError:
            text = data.decode('latin-1', errors='replace')
        verts, tris = _parse_stl_ascii(text, scale)
    if len(tris) == 0:
        raise ValueError(f"STL 文件不包含任何有效三角形: {path}")
    stem = os.path.splitext(os.path.basename(path))[0]
    return [(stem, verts, tris)]


def _split_step_spec(path_spec):
    """Split 'file.step#SolidName' safely without breaking directories containing '#'."""
    if os.path.exists(path_spec):
        return path_spec, None
    if '#' in path_spec:
        left, right = path_spec.rsplit('#', 1)
        if os.path.exists(left) or os.path.splitext(left)[1].lower() in ('.step', '.stp', '.stl'):
            return left, right.strip() or None
    return path_spec, None


def _collect_named_solids(shape_obj, fallback_prefix='solid'):
    """Recursively collect (label, shape_obj) preserving Compound.children labels."""
    collected = []

    def _walk(node, idx_box):
        children = list(getattr(node, 'children', None) or ())
        if children:
            for ch in children:
                _walk(ch, idx_box)
            return
        wrapped = getattr(node, 'wrapped', None)
        if wrapped is None:
            return
        label = (getattr(node, 'label', None) or '').strip()
        if not label:
            idx_box[0] += 1
            label = f"{fallback_prefix}_{idx_box[0]}"
        collected.append((label, node))

    _walk(shape_obj, [0])
    if not collected and getattr(shape_obj, 'wrapped', None) is not None:
        label = (getattr(shape_obj, 'label', None) or '').strip() or fallback_prefix
        collected.append((label, shape_obj))
    return collected


def _tessellate_occt_shape(shape, mesh_tol, mesh_angle, scale, occt):
    BRepMesh_IncrementalMesh = occt['BRepMesh_IncrementalMesh']
    TopExp_Explorer = occt['TopExp_Explorer']
    TopAbs_FACE = occt['TopAbs_FACE']
    TopAbs_REVERSED = occt['TopAbs_REVERSED']
    BRep_Tool = occt['BRep_Tool']
    TopLoc_Location = occt['TopLoc_Location']
    TopoDS = occt['TopoDS']

    BRepMesh_IncrementalMesh(shape, float(mesh_tol), False, float(mesh_angle), True)

    verts = []
    tris = []
    v_offset = 0
    exp = TopExp_Explorer(shape, TopAbs_FACE)
    while exp.More():
        face = TopoDS.Face_s(exp.Current())
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(face, loc)
        if tri is not None:
            trsf = loc.Transformation()
            n_nodes = tri.NbNodes()
            for i in range(1, n_nodes + 1):
                pt = tri.Node(i)
                pt.Transform(trsf)
                verts.append((pt.X() * scale, pt.Y() * scale, pt.Z() * scale))
            rev = (face.Orientation() == TopAbs_REVERSED)
            n_tris = tri.NbTriangles()
            for i in range(1, n_tris + 1):
                t = tri.Triangle(i)
                n1, n2, n3 = t.Get()
                i1 = v_offset + n1 - 1
                i2 = v_offset + n2 - 1
                i3 = v_offset + n3 - 1
                if rev:
                    tris.append((i1, i3, i2))
                else:
                    tris.append((i1, i2, i3))
            v_offset += n_nodes
        exp.Next()
    return np.asarray(verts, dtype=np.float64), np.asarray(tris, dtype=np.uint32)


def load_step(path_spec, units='mm', mesh_tol=0.5, mesh_angle=0.2618):
    """Read and tessellate a STEP/STP file (optional '#SolidName' filter).

    Lazily imports build123d and OCP so non-STEP workflows remain lightweight.
    Returns [(solid_name, verts_m, tris), ...].
    """
    step_path, solid_filter = _split_step_spec(path_spec)
    if not os.path.isfile(step_path):
        raise FileNotFoundError(f"STEP 文件不存在: {step_path}")
    if mesh_tol <= 0 or not math.isfinite(mesh_tol):
        raise ValueError(f"mesh_tol 必须为正有限数，当前: {mesh_tol}")
    if mesh_angle <= 0 or not math.isfinite(mesh_angle):
        raise ValueError(f"mesh_angle 必须为正有限数，当前: {mesh_angle}")
    scale = _unit_scale(units)

    try:
        import build123d as b3d
        from OCP.BRep import BRep_Tool
        from OCP.BRepMesh import BRepMesh_IncrementalMesh
        from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED
        from OCP.TopExp import TopExp_Explorer
        from OCP.TopLoc import TopLoc_Location
        from OCP.TopoDS import TopoDS
    except ImportError as exc:
        raise RuntimeError(
            f"读取 .step/.stp 需要可选依赖 build123d / OCP（缺少: {exc.name}）。\n"
            f"请安装: pip install build123d   或先将 CAD 导出为 .stl 后再使用 --replace-geometry。"
        ) from exc

    occt = {
        'BRepMesh_IncrementalMesh': BRepMesh_IncrementalMesh,
        'TopExp_Explorer': TopExp_Explorer,
        'TopAbs_FACE': TopAbs_FACE,
        'TopAbs_REVERSED': TopAbs_REVERSED,
        'BRep_Tool': BRep_Tool,
        'TopLoc_Location': TopLoc_Location,
        'TopoDS': TopoDS,
    }

    obj = b3d.import_step(step_path)
    stem = os.path.splitext(os.path.basename(step_path))[0]
    named_solids = _collect_named_solids(obj, fallback_prefix=stem)
    if not named_solids:
        raise ValueError(f"STEP 文件未提取到任何实体: {step_path}")

    if solid_filter:
        hits = [(lbl, node) for lbl, node in named_solids if lbl.lower() == solid_filter.lower()]
        if not hits:
            avail = [lbl for lbl, _ in named_solids]
            raise ValueError(
                f"STEP 文件 '{os.path.basename(step_path)}' 中找不到实体 '{solid_filter}'。"
                f"可用实体: {avail}"
            )
        named_solids = hits

    parts = []
    for lbl, node in named_solids:
        verts, tris = _tessellate_occt_shape(node.wrapped, mesh_tol, mesh_angle, scale, occt)
        if len(tris) == 0:
            raise ValueError(f"STEP 实体 '{lbl}' 离散后未产生任何三角面: {step_path}")
        parts.append((lbl, verts, tris))
    return parts


def load_mesh_file(path_spec, units='mm', mesh_tol=0.5, mesh_angle=0.2618):
    """Dispatch .stl or .step/.stp mesh loading."""
    base_path, _ = _split_step_spec(path_spec)
    ext = os.path.splitext(base_path)[1].lower()
    if ext == '.stl':
        return load_stl(base_path, units=units)
    if ext in ('.step', '.stp'):
        return load_step(path_spec, units=units, mesh_tol=mesh_tol, mesh_angle=mesh_angle)
    raise ValueError(
        f"不支持的几何文件格式 '{ext}' ({path_spec})，仅支持 .stl / .step / .stp。"
    )


# ---------------------------------------------------------------- Mesh validation & physics

def process_single_mesh(verts, tris, weld_tol=None):
    """Weld duplicate vertices, drop degenerates, verify manifold/orientation, compute properties."""
    verts = np.asarray(verts, dtype=np.float64)
    tris = np.asarray(tris, dtype=np.int64)
    if verts.ndim != 2 or verts.shape[1] != 3 or len(verts) == 0:
        raise ValueError("网格顶点数组为空或形状不是 (N, 3)。")
    if tris.ndim != 2 or tris.shape[1] != 3 or len(tris) == 0:
        raise ValueError("网格三角形数组为空或形状不是 (M, 3)。")
    if not np.all(np.isfinite(verts)):
        raise ValueError("网格顶点包含 NaN 或 Inf。")

    if weld_tol is None:
        bbox_diag = float(np.linalg.norm(verts.max(axis=0) - verts.min(axis=0)))
        weld_tol = max(1e-9, 1e-7 * bbox_diag)
    if weld_tol <= 0:
        raise ValueError(f"weld_tol 必须大于 0，当前: {weld_tol}")

    # Quantized vertex welding with group mean position
    keys = np.round(verts / weld_tol).astype(np.int64)
    uniq_keys, inv = np.unique(keys, axis=0, return_inverse=True)
    counts = np.bincount(inv)
    welded_v = np.zeros((len(uniq_keys), 3), dtype=np.float64)
    for ax in range(3):
        welded_v[:, ax] = np.bincount(inv, weights=verts[:, ax]) / counts
    welded_t = inv[tris]

    # Remove degenerate triangles (repeated vertices or tiny area)
    p0 = welded_v[welded_t[:, 0]]
    p1 = welded_v[welded_t[:, 1]]
    p2 = welded_v[welded_t[:, 2]]
    cross = np.cross(p1 - p0, p2 - p0)
    areas = 0.5 * np.linalg.norm(cross, axis=1)
    keep = (
        (welded_t[:, 0] != welded_t[:, 1])
        & (welded_t[:, 1] != welded_t[:, 2])
        & (welded_t[:, 2] != welded_t[:, 0])
        & (areas >= 1e-12)
    )
    dropped = int(np.sum(~keep))
    welded_t = welded_t[keep]
    areas = areas[keep]
    if len(welded_t) == 0:
        raise ValueError("剔除退化三角形后无有效三角面。")

    # Compact unreferenced vertices
    used_old, compact_inv = np.unique(welded_t.reshape(-1), return_inverse=True)
    coords = welded_v[used_old].astype(np.float64)
    tnodes = compact_inv.reshape(-1, 3).astype(np.uint32)

    # Edge manifold & directed-edge orientation checks
    e01 = np.stack([tnodes[:, 0], tnodes[:, 1]], axis=1)
    e12 = np.stack([tnodes[:, 1], tnodes[:, 2]], axis=1)
    e20 = np.stack([tnodes[:, 2], tnodes[:, 0]], axis=1)
    dir_edges = np.vstack([e01, e12, e20])
    undir_edges = np.sort(dir_edges, axis=1)

    _, u_cnt = np.unique(undir_edges, axis=0, return_counts=True)
    open_edges = int(np.sum(u_cnt == 1))
    non_manifold_edges = int(np.sum(u_cnt > 2))
    closed = (open_edges == 0 and non_manifold_edges == 0)

    _, d_cnt = np.unique(dir_edges, axis=0, return_counts=True)
    orient_mismatch = int(np.sum(d_cnt > 1))

    if closed and orient_mismatch > 0:
        raise ValueError(
            f"闭合网格存在相邻三角形绕序反向冲突（orientation_mismatch={orient_mismatch} 条有向边重复），"
            f"拒绝写入损坏法线的几何。请检查源 CAD/STL 法线一致性。"
        )

    # Compute signed volume (shifted by local mean for numerical stability)
    ref = coords.mean(axis=0)
    p0 = coords[tnodes[:, 0]] - ref
    p1 = coords[tnodes[:, 1]] - ref
    p2 = coords[tnodes[:, 2]] - ref
    tet_vols = np.einsum('ij,ij->i', p0, np.cross(p1, p2)) / 6.0
    signed_vol = float(np.sum(tet_vols))

    flipped = False
    if closed and signed_vol < 0.0:
        tnodes[:, [1, 2]] = tnodes[:, [2, 1]]
        tet_vols = -tet_vols
        signed_vol = -signed_vol
        flipped = True

    surface_area = float(np.sum(areas))
    p0_w = coords[tnodes[:, 0]]
    p1_w = coords[tnodes[:, 1]]
    p2_w = coords[tnodes[:, 2]]

    if closed and abs(signed_vol) > 1e-18:
        tet_centroids = (p0 + p1 + p2) / 4.0
        com = ref + np.sum(tet_vols[:, None] * tet_centroids, axis=0) / signed_vol
        enclosed_mag = float(signed_vol)
    else:
        tri_centroids = (p0_w + p1_w + p2_w) / 3.0
        com = np.sum(areas[:, None] * tri_centroids, axis=0) / surface_area
        enclosed_mag = 0.0

    bbox = np.vstack([coords.min(axis=0), coords.max(axis=0)]).astype(np.float64)
    return {
        'coords': coords,
        'triangle_nodes': tnodes,
        'bounding_box': bbox,
        'surface_magnitude': surface_area,
        'enclosed_magnitude': enclosed_mag,
        'centre_of_mass': com.astype(np.float64),
        'closed': 1 if closed else 0,
        'open_edges': open_edges,
        'non_manifold_edges': non_manifold_edges,
        'orient_mismatch': orient_mismatch,
        'flipped': flipped,
        'dropped_degenerate': dropped,
        'n_verts': len(coords),
        'n_tris': len(tnodes),
    }


def build_combined_mesh(mesh_parts, weld_tol=None):
    """Validate each solid independently, then concatenate without cross-body welding."""
    if not mesh_parts:
        raise ValueError("未提供任何几何实体。")
    processed = []
    part_summaries = []
    for name, verts, tris in mesh_parts:
        res = process_single_mesh(verts, tris, weld_tol=weld_tol)
        processed.append(res)
        part_summaries.append({
            'name': name,
            'n_verts': res['n_verts'],
            'n_tris': res['n_tris'],
            'closed': res['closed'],
            'flipped': res['flipped'],
            'open_edges': res['open_edges'],
            'non_manifold_edges': res['non_manifold_edges'],
            'surface_magnitude': res['surface_magnitude'],
            'enclosed_magnitude': res['enclosed_magnitude'],
        })

    if len(processed) == 1:
        out = dict(processed[0])
        out['parts'] = part_summaries
        return out

    all_coords = []
    all_tris = []
    v_offset = 0
    for res in processed:
        all_coords.append(res['coords'])
        all_tris.append(res['triangle_nodes'] + np.uint32(v_offset))
        v_offset += res['n_verts']

    coords = np.vstack(all_coords).astype(np.float64)
    tnodes = np.vstack(all_tris).astype(np.uint32)
    bbox = np.vstack([coords.min(axis=0), coords.max(axis=0)]).astype(np.float64)
    total_area = float(sum(r['surface_magnitude'] for r in processed))
    all_closed = all(r['closed'] == 1 for r in processed)
    total_vol = float(sum(r['enclosed_magnitude'] for r in processed)) if all_closed else 0.0

    if all_closed and total_vol > 1e-18:
        com = sum(r['enclosed_magnitude'] * r['centre_of_mass'] for r in processed) / total_vol
    else:
        com = sum(r['surface_magnitude'] * r['centre_of_mass'] for r in processed) / total_area

    return {
        'coords': coords,
        'triangle_nodes': tnodes,
        'bounding_box': bbox,
        'surface_magnitude': total_area,
        'enclosed_magnitude': total_vol,
        'centre_of_mass': np.asarray(com, dtype=np.float64),
        'closed': 1 if all_closed else 0,
        'open_edges': sum(r['open_edges'] for r in processed),
        'non_manifold_edges': sum(r['non_manifold_edges'] for r in processed),
        'orient_mismatch': sum(r['orient_mismatch'] for r in processed),
        'flipped': any(r['flipped'] for r in processed),
        'dropped_degenerate': sum(r['dropped_degenerate'] for r in processed),
        'n_verts': len(coords),
        'n_tris': len(tnodes),
        'parts': part_summaries,
    }


# ---------------------------------------------------------------- HDF5 replacement

def allocate_global_ids(creator_group, exclude_gks):
    """Allocate conflict-free starting (vertex_id, triangle_id) across GeometryGroups."""
    exclude = set(exclude_gks)
    max_vid = -1
    max_tid = -1
    gg = creator_group.get('GeometryGroups')
    if gg is not None:
        for gk in gg.keys():
            if gk in exclude:
                continue
            node = gg[gk]
            if 'vertex ids' in node and node['vertex ids'].size > 0:
                max_vid = max(max_vid, int(np.max(node['vertex ids'][()])))
            if 'triangle ids' in node and node['triangle ids'].size > 0:
                max_tid = max(max_tid, int(np.max(node['triangle ids'][()])))
    return max_vid + 1, max_tid + 1


def _find_target_geometry_key(creator_group, geom_name):
    gg = creator_group.get('GeometryGroups')
    if gg is None or len(gg) == 0:
        raise ValueError("deck 中没有任何 GeometryGroups。")
    hits = []
    avail = []
    for gk in gg.keys():
        name = _dec(gg[gk].attrs.get('name', b''))
        avail.append(f"{name} (key={gk})")
        if _match_name(geom_name, gk, name):
            hits.append((gk, name))
    if not hits:
        raise ValueError(f"找不到匹配 '{geom_name}' 的几何体。可用几何: {avail}")
    if len(hits) > 1:
        raise ValueError(f"'{geom_name}' 匹配到多个几何体: {hits}，请使用更精确的键名。")
    return hits[0]


def _sync_ts0_geometry_node(ts_gg_node, n_tris, com, origin=None, src_gg_node=None):
    """Synchronize a single TimestepData/0/GeometryGroups/{gk} node."""
    ts_gg_node.attrs['size'] = np.uint32(n_tris)
    ts_gg_node.attrs['centre of mass'] = np.asarray(com, dtype=np.float64)
    ts_gg_node.attrs['point of action'] = np.asarray(com, dtype=np.float64)
    ts_gg_node.attrs['translation'] = np.zeros(3, dtype=np.float64)
    ts_gg_node.attrs['velocity'] = np.zeros(3, dtype=np.float64)
    _replace_dataset(ts_gg_node, 'force torque', np.zeros((n_tris, 7), dtype=np.float64))
    gt = _origin_transform(origin) if origin is not None else np.eye(4, dtype=np.float64)
    _replace_dataset(ts_gg_node, 'global transform', gt)
    _replace_dataset(ts_gg_node, 'simulation transform', np.eye(4, dtype=np.float64))
    if src_gg_node is not None and 'Kinematics' in src_gg_node:
        src_kin_root = src_gg_node['Kinematics']
        ts_kin_root = ts_gg_node['Kinematics'] if 'Kinematics' in ts_gg_node else ts_gg_node.create_group('Kinematics')
        src_kkeys = set(src_kin_root.keys())
        for old_kk in list(ts_kin_root.keys()):
            if old_kk not in src_kkeys:
                del ts_kin_root[old_kk]
        for kk in src_kin_root.keys():
            src_kn = src_kin_root[kk]
            if kk not in ts_kin_root:
                dst_kn = ts_kin_root.create_group(kk)
                dst_kn.create_dataset('global transform', data=gt)
                if 'local transform' in src_kn:
                    dst_kn.create_dataset('local transform', data=src_kn['local transform'][()])
                if 'point of action' in src_kn:
                    dst_kn.create_dataset('point of action', data=src_kn['point of action'][()])
            else:
                _replace_dataset(ts_kin_root[kk], 'global transform', gt)
    elif 'Kinematics' in ts_gg_node:
        for kk in ts_gg_node['Kinematics'].keys():
            kn = ts_gg_node['Kinematics'][kk]
            if 'global transform' in kn:
                _replace_dataset(kn, 'global transform', gt)


def _expand_domain_if_needed(creator_group, bbox):
    """Expand CreatorData/0/Domain outward to enclose bbox with >= 2% or 2 mm margin."""
    if 'Domain' not in creator_group:
        return None
    dom = creator_group['Domain']
    if 'domain min' not in dom.attrs or 'domain max' not in dom.attrs:
        return None
    old_min = np.asarray(dom.attrs['domain min'], dtype=np.float64)
    old_max = np.asarray(dom.attrs['domain max'], dtype=np.float64)
    span = np.maximum(bbox[1] - bbox[0], 0.0)
    margin = np.maximum(0.02 * span, 0.002)
    new_min = np.minimum(old_min, bbox[0] - margin)
    new_max = np.maximum(old_max, bbox[1] + margin)
    changed = not (np.allclose(old_min, new_min, atol=1e-12) and np.allclose(old_max, new_max, atol=1e-12))
    if changed:
        dom.attrs['domain min'] = new_min
        dom.attrs['domain max'] = new_max
    return {'changed': changed, 'old_min': old_min, 'old_max': old_max, 'new_min': new_min, 'new_max': new_max}


def _check_factory_clearances(creator_group, target_gk, target_bbox, clearance_tol=0.001):
    """Warn if any factory geometry bbox exceeds or approaches the replaced geometry bbox."""
    warnings = []
    gg = creator_group.get('GeometryGroups')
    if gg is None:
        return warnings
    t_min, t_max = target_bbox[0], target_bbox[1]
    for gk in gg.keys():
        if gk == target_gk:
            continue
        node = gg[gk]
        facs = node.get('Factories')
        if facs is None or len(facs) == 0:
            continue
        if 'bounding box' not in node:
            continue
        f_bbox = np.asarray(node['bounding box'][()], dtype=np.float64)
        f_min, f_max = f_bbox[0], f_bbox[1]
        fname = _dec(node.attrs.get('name', b''))
        if np.any(f_min < t_min + clearance_tol) or np.any(f_max > t_max - clearance_tol):
            msg = (
                f"[WARN] 工厂几何 '{fname}' (GG/{gk}) 的 bounding box "
                f"[{f_min.round(4).tolist()} .. {f_max.round(4).tolist()}] "
                f"超出或过于接近新几何 bbox [{t_min.round(4).tolist()} .. {t_max.round(4).tolist()}] "
                f"（余量 < {clearance_tol * 1e3:.1f} mm），请核对工厂位置避免切壁或生成失败。"
            )
            warnings.append(msg)
    return warnings


def replace_geometry_in_h5(h5_file, geom_name, mesh_data, auto_domain=True):
    """Replace a target geometry's mesh inside CreatorData/0 and sync TimestepData/0."""
    if 'CreatorData/0' not in h5_file:
        raise ValueError("0.h5 缺少 'CreatorData/0' 数据组。")
    cd = h5_file['CreatorData/0']
    gk, real_name = _find_target_geometry_key(cd, geom_name)
    gg_node = cd[f'GeometryGroups/{gk}']

    coords = np.asarray(mesh_data['coords'], dtype=np.float64)
    tnodes = np.asarray(mesh_data['triangle_nodes'], dtype=np.uint32)
    bbox = np.asarray(mesh_data['bounding_box'], dtype=np.float64)
    com = np.asarray(mesh_data['centre_of_mass'], dtype=np.float64)
    area = float(mesh_data['surface_magnitude'])
    vol = float(mesh_data['enclosed_magnitude'])
    closed = int(mesh_data['closed'])
    n_verts = len(coords)
    n_tris = len(tnodes)

    next_vid, next_tid = allocate_global_ids(cd, exclude_gks=[gk])
    vids = np.arange(next_vid, next_vid + n_verts, dtype=np.uint32)
    tids = np.arange(next_tid, next_tid + n_tris, dtype=np.uint32)

    old_tris = int(gg_node['triangle nodes'].shape[0]) if 'triangle nodes' in gg_node else 0
    old_origin = np.asarray(gg_node.attrs.get('origin', np.zeros(3)), dtype=np.float64).tolist()

    # Write CreatorData/0/GeometryGroups/{gk}
    _replace_dataset(gg_node, 'coords', coords)
    _replace_dataset(gg_node, 'triangle nodes', tnodes)
    _replace_dataset(gg_node, 'vertex ids', vids)
    _replace_dataset(gg_node, 'triangle ids', tids)
    _replace_dataset(gg_node, 'bounding box', bbox)
    _replace_dataset(gg_node, 'force torque', np.zeros((n_tris, 7), dtype=np.float64))
    _replace_dataset(gg_node, 'moment of inertia', np.zeros(6, dtype=np.float64))
    _replace_dataset(gg_node, 'user transform', np.eye(4, dtype=np.float64))
    _replace_dataset(gg_node, 'simulation transform', np.eye(4, dtype=np.float64))

    gg_node.attrs['origin'] = np.zeros(3, dtype=np.float64)
    gg_node.attrs['translation'] = np.zeros(3, dtype=np.float64)
    gg_node.attrs['velocity'] = np.zeros(3, dtype=np.float64)
    gg_node.attrs['centre of mass'] = com
    gg_node.attrs['point of action'] = com
    gg_node.attrs['surface magnitude'] = np.float64(area)
    gg_node.attrs['enclosed magnitude'] = np.float64(vol)
    gg_node.attrs['closed'] = np.uint8(closed)
    gg_node.attrs['mass'] = np.float64(0.0)

    # Targeted sync of TimestepData/0/GeometryGroups/{gk} ONLY
    ts_synced = False
    ts_path = f'TimestepData/0/GeometryGroups/{gk}'
    if ts_path in h5_file:
        _sync_ts0_geometry_node(h5_file[ts_path], n_tris, com, origin=np.zeros(3))
        ts_synced = True

    kin_summary = []
    if 'Kinematics' in gg_node:
        for kk in gg_node['Kinematics'].keys():
            kn = gg_node['Kinematics'][kk]
            kname = _dec(kn.attrs.get('name', b''))
            ktype = _dec(kn.attrs.get('type', b''))
            sp = kn['start point'][()]['xyz'].tolist() if 'start point' in kn else None
            ep = kn['end point'][()]['xyz'].tolist() if 'end point' in kn else None
            kin_summary.append(f"{kname} ({ktype}): start={sp}, end={ep}")

    dom_info = _expand_domain_if_needed(cd, bbox) if auto_domain else None
    warnings = _check_factory_clearances(cd, gk, bbox)

    return {
        'gk': gk,
        'name': real_name,
        'old_tris': old_tris,
        'new_tris': n_tris,
        'n_verts': n_verts,
        'vid_range': (int(vids[0]), int(vids[-1])),
        'tid_range': (int(tids[0]), int(tids[-1])),
        'old_origin': old_origin,
        'closed': closed,
        'flipped': bool(mesh_data.get('flipped', False)),
        'surface_magnitude': area,
        'enclosed_magnitude': vol,
        'centre_of_mass': com.tolist(),
        'bounding_box': bbox.tolist(),
        'ts_synced': ts_synced,
        'kin_summary': kin_summary,
        'domain_info': dom_info,
        'warnings': warnings,
    }


# ---------------------------------------------------------------- CreatorData frame detection & promotion

def _extract_creator_fingerprint(creator_group):
    """Extract structural geometry + domain fingerprint ignoring solver runtime flags."""
    gg = creator_group.get('GeometryGroups')
    geom_fp = {}
    if gg is not None:
        for gk in sorted(gg.keys()):
            node = gg[gk]
            name = _dec(node.attrs.get('name', b''))
            coords = np.asarray(node['coords'][()], dtype=np.float64) if 'coords' in node else None
            tris = np.asarray(node['triangle nodes'][()], dtype=np.uint32) if 'triangle nodes' in node else None
            bbox = np.asarray(node['bounding box'][()], dtype=np.float64) if 'bounding box' in node else None
            origin = np.asarray(node.attrs.get('origin', np.zeros(3)), dtype=np.float64)
            geom_fp[gk] = (name, coords, tris, bbox, origin)

    dom_min = None
    dom_max = None
    if 'Domain' in creator_group:
        dom = creator_group['Domain']
        if 'domain min' in dom.attrs:
            dom_min = np.asarray(dom.attrs['domain min'], dtype=np.float64)
        if 'domain max' in dom.attrs:
            dom_max = np.asarray(dom.attrs['domain max'], dtype=np.float64)
    return geom_fp, dom_min, dom_max


def _diff_creator_fingerprints(base_fp, cand_fp):
    """Return list of human-readable geometry/domain differences (empty if identical)."""
    b_gg, b_dmin, b_dmax = base_fp
    c_gg, c_dmin, c_dmax = cand_fp
    diffs = []

    b_keys = set(b_gg.keys())
    c_keys = set(c_gg.keys())
    if b_keys != c_keys:
        added = sorted(c_keys - b_keys)
        removed = sorted(b_keys - c_keys)
        if added:
            diffs.append(f"新增几何键 {added}")
        if removed:
            diffs.append(f"删除几何键 {removed}")

    for gk in sorted(b_keys & c_keys):
        b_name, b_c, b_t, b_bb, b_orig = b_gg[gk]
        c_name, c_c, c_t, c_bb, c_orig = c_gg[gk]
        if b_name != c_name:
            diffs.append(f"GG/{gk} 名称 {b_name!r} -> {c_name!r}")
        if (b_c is None) != (c_c is None) or (b_c is not None and (b_c.shape != c_c.shape or not np.allclose(b_c, c_c, atol=1e-12, rtol=0.0))):
            b_n = b_c.shape[0] if b_c is not None else 0
            c_n = c_c.shape[0] if c_c is not None else 0
            diffs.append(f"GG/{gk}({c_name}) coords {b_n} -> {c_n}")
        if (b_t is None) != (c_t is None) or (b_t is not None and (b_t.shape != c_t.shape or not np.array_equal(b_t, c_t))):
            b_n = b_t.shape[0] if b_t is not None else 0
            c_n = c_t.shape[0] if c_t is not None else 0
            diffs.append(f"GG/{gk}({c_name}) tris {b_n} -> {c_n}")
        if (b_bb is None) != (c_bb is None) or (b_bb is not None and not np.allclose(b_bb, c_bb, atol=1e-12, rtol=0.0)):
            diffs.append(f"GG/{gk}({c_name}) bbox 变化")
        if not np.allclose(b_orig, c_orig, atol=1e-12, rtol=0.0):
            diffs.append(f"GG/{gk}({c_name}) origin {b_orig.round(6).tolist()} -> {c_orig.round(6).tolist()}")

    if (b_dmin is None) != (c_dmin is None) or (b_dmin is not None and not np.allclose(b_dmin, c_dmin, atol=1e-12, rtol=0.0)):
        diffs.append("Domain min 变化")
    if (b_dmax is None) != (c_dmax is None) or (b_dmax is not None and not np.allclose(b_dmax, c_dmax, atol=1e-12, rtol=0.0)):
        diffs.append("Domain max 变化")

    return diffs


def detect_modified_creator_frames(data_dir, h5_0_path):
    """Scan all numeric k.h5 (k > 0) shards for CreatorData geometry/domain changes vs 0.h5."""
    with h5py.File(h5_0_path, 'r') as f0:
        if 'CreatorData/0' not in f0:
            return []
        base_fp = _extract_creator_fingerprint(f0['CreatorData/0'])

    modified = []
    for frame_idx, path in _list_shard_files(data_dir):
        try:
            with h5py.File(path, 'r') as fk:
                if 'CreatorData' not in fk or len(fk['CreatorData']) == 0:
                    continue
                for ck in sorted(fk['CreatorData'].keys()):
                    cand_fp = _extract_creator_fingerprint(fk['CreatorData'][ck])
                    diffs = _diff_creator_fingerprints(base_fp, cand_fp)
                    if diffs:
                        modified.append({
                            'frame': frame_idx,
                            'creator_key': ck,
                            'path': path,
                            'diffs': diffs,
                        })
        except OSError:
            continue
    return modified


def _geom_changed(node0, node_n):
    """Check whether GeometryGroups/{gk} geometry or origin changed between 0.h5 and frame N."""
    if node0 is None:
        return True
    name0 = _dec(node0.attrs.get('name', b''))
    name_n = _dec(node_n.attrs.get('name', b''))
    if name0 != name_n:
        return True
    orig0 = np.asarray(node0.attrs.get('origin', np.zeros(3)), dtype=np.float64)
    orig_n = np.asarray(node_n.attrs.get('origin', np.zeros(3)), dtype=np.float64)
    if not np.allclose(orig0, orig_n, atol=1e-12, rtol=0.0):
        return True
    for ds_name in ('coords', 'triangle nodes', 'bounding box'):
        has0 = ds_name in node0
        has_n = ds_name in node_n
        if has0 != has_n:
            return True
        if has0:
            a0, an = node0[ds_name][()], node_n[ds_name][()]
            if a0.shape != an.shape:
                return True
            if ds_name == 'triangle nodes':
                if not np.array_equal(a0, an):
                    return True
            else:
                if not np.allclose(a0, an, atol=1e-12, rtol=0.0):
                    return True
    return False


def _create_ts0_geometry_node(ts_gg_parent, gk, src_gg_node):
    """Create a TimestepData/0/GeometryGroups/{gk} node matching CreatorData/{gk}."""
    n_tris = int(src_gg_node['triangle nodes'].shape[0]) if 'triangle nodes' in src_gg_node else 0
    com = np.asarray(src_gg_node.attrs.get('centre of mass', np.zeros(3)), dtype=np.float64)
    poa = np.asarray(src_gg_node.attrs.get('point of action', com), dtype=np.float64)
    origin = np.asarray(src_gg_node.attrs.get('origin', np.zeros(3)), dtype=np.float64)
    gt = _origin_transform(origin)

    grp = ts_gg_parent.create_group(gk)
    grp.attrs['centre of mass'] = com
    grp.attrs['point of action'] = poa
    grp.attrs['mask'] = np.uint32(4)
    grp.attrs['reset velocities'] = np.uint8(1)
    grp.attrs['size'] = np.uint32(n_tris)
    grp.attrs['translation'] = np.zeros(3, dtype=np.float64)
    grp.attrs['velocity'] = np.zeros(3, dtype=np.float64)

    grp.create_dataset('force torque', data=np.zeros((n_tris, 7), dtype=np.float64))
    grp.create_dataset('global transform', data=gt)
    grp.create_dataset('simulation transform', data=np.eye(4, dtype=np.float64))
    grp.create_dataset('angvelandposlist', shape=(0,), dtype=np.float64)
    grp.create_group('CustomProperties')
    grp.create_group('Factories')
    kin_grp = grp.create_group('Kinematics')
    if 'Kinematics' in src_gg_node:
        for kk in src_gg_node['Kinematics'].keys():
            src_kn = src_gg_node['Kinematics'][kk]
            dst_kn = kin_grp.create_group(kk)
            dst_kn.create_dataset('global transform', data=gt)
            if 'local transform' in src_kn:
                dst_kn.create_dataset('local transform', data=src_kn['local transform'][()])
            if 'point of action' in src_kn:
                dst_kn.create_dataset('point of action', data=src_kn['point of action'][()])


def promote_creator_frame(deck_path, data_dir, h5_0_path, frame_idx):
    """Promote CreatorData/{frame_idx} GeometryGroups and Domain into 0.h5 and reset to t=0."""
    src_h5 = os.path.join(data_dir, f'{frame_idx}.h5')
    if not os.path.isfile(src_h5):
        mods = detect_modified_creator_frames(data_dir, h5_0_path)
        hint = f" 检测到的变更帧: {[m['frame'] for m in mods]}" if mods else ""
        raise FileNotFoundError(f"找不到帧分片文件: {src_h5}。{hint}")

    with h5py.File(src_h5, 'r') as fn:
        ckey = str(frame_idx)
        if 'CreatorData' not in fn or ckey not in fn['CreatorData']:
            avail = list(fn['CreatorData'].keys()) if 'CreatorData' in fn else []
            mods = detect_modified_creator_frames(data_dir, h5_0_path)
            hint = f" 其他含几何变更的帧: {[m['frame'] for m in mods]}" if mods else ""
            raise ValueError(
                f"{src_h5} 中不包含 'CreatorData/{ckey}'（可用子键: {avail}）。{hint}"
            )
        src_cd = fn[f'CreatorData/{ckey}']
        if 'GeometryGroups' not in src_cd:
            raise ValueError(f"{src_h5} 的 CreatorData/{ckey} 缺少 GeometryGroups。")

        # Read change classification before writing 0.h5
        with h5py.File(h5_0_path, 'a') as f0:
            if 'CreatorData/0' not in f0:
                raise ValueError(f"0.h5 缺少 'CreatorData/0': {h5_0_path}")
            dst_cd = f0['CreatorData/0']
            dst_gg_root = dst_cd.get('GeometryGroups')
            src_gg_root = src_cd['GeometryGroups']

            old_keys = set(dst_gg_root.keys()) if dst_gg_root is not None else set()
            new_keys = set(src_gg_root.keys())
            removed_keys = sorted(old_keys - new_keys)
            added_keys = sorted(new_keys - old_keys)
            changed_keys = []
            unchanged_keys = []
            for gk in sorted(old_keys & new_keys):
                if _geom_changed(dst_gg_root[gk], src_gg_root[gk]):
                    changed_keys.append(gk)
                else:
                    unchanged_keys.append(gk)

            # Replace GeometryGroups in CreatorData/0
            if 'GeometryGroups' in dst_cd:
                del dst_cd['GeometryGroups']
            f0.copy(src_gg_root, dst_cd, name='GeometryGroups')

            # Restore reset velocities = 1 and clear stale force torque on all promoted geometries
            for gk in dst_cd['GeometryGroups'].keys():
                gnode = dst_cd['GeometryGroups'][gk]
                if 'reset velocities' in gnode.attrs:
                    gnode.attrs['reset velocities'] = np.uint8(1)
                if 'force torque' in gnode and 'triangle nodes' in gnode:
                    n_t = int(gnode['triangle nodes'].shape[0])
                    _replace_dataset(gnode, 'force torque', np.zeros((n_t, 7), dtype=np.float64))

            # Sync Domain min/max (preserving periodic boundary flags in 0.h5)
            domain_updated = False
            if 'Domain' in src_cd:
                if 'Domain' not in dst_cd:
                    f0.copy(src_cd['Domain'], dst_cd, name='Domain')
                    domain_updated = True
                else:
                    sdom = src_cd['Domain']
                    ddom = dst_cd['Domain']
                    for attr in ('domain min', 'domain max'):
                        if attr in sdom.attrs:
                            ddom.attrs[attr] = np.asarray(sdom.attrs[attr], dtype=np.float64)
                            domain_updated = True

            # Targeted sync of TimestepData/0/GeometryGroups (never clobber unchanged factories!)
            if 'TimestepData/0/GeometryGroups' in f0:
                ts_gg_root = f0['TimestepData/0/GeometryGroups']
                for gk in removed_keys:
                    if gk in ts_gg_root:
                        del ts_gg_root[gk]
                for gk in changed_keys:
                    gsrc = dst_cd['GeometryGroups'][gk]
                    n_tris = int(gsrc['triangle nodes'].shape[0]) if 'triangle nodes' in gsrc else 0
                    com = np.asarray(gsrc.attrs.get('centre of mass', np.zeros(3)), dtype=np.float64)
                    origin = np.asarray(gsrc.attrs.get('origin', np.zeros(3)), dtype=np.float64)
                    if gk in ts_gg_root:
                        _sync_ts0_geometry_node(ts_gg_root[gk], n_tris, com, origin=origin, src_gg_node=gsrc)
                    else:
                        _create_ts0_geometry_node(ts_gg_root, gk, gsrc)
                for gk in added_keys:
                    if gk in ts_gg_root:
                        del ts_gg_root[gk]
                    _create_ts0_geometry_node(ts_gg_root, gk, dst_cd['GeometryGroups'][gk])

    # Remove all solved shards 1..N.h5 and reset .dem num timesteps = 1
    removed_shards = 0
    for fn_name in os.listdir(data_dir):
        if fn_name.lower().endswith('.h5') and fn_name != '0.h5':
            os.remove(os.path.join(data_dir, fn_name))
            removed_shards += 1
    with h5py.File(deck_path, 'a') as fd:
        old_ts = int(fd.attrs.get('num timesteps', 1))
        fd.attrs['num timesteps'] = np.int32(1)

    return {
        'frame': frame_idx,
        'changed_keys': changed_keys,
        'unchanged_keys': unchanged_keys,
        'added_keys': added_keys,
        'removed_keys': removed_keys,
        'domain_updated': domain_updated,
        'removed_shards': removed_shards,
        'old_num_timesteps': old_ts,
    }
