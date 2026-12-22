"""Read-only UnityFS (.masterbundle / .unity3d) asset locator and 3D/2D extractor for Unturned."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import math
import os
from pathlib import Path
import threading
from typing import Any, Callable

from .dat import read_dat

try:
    import UnityPy  # type: ignore
    from UnityPy.helpers.MeshHelper import MeshHandler as _UnityMeshHandler  # type: ignore
except ImportError:  # pragma: no cover - optional runtime guard
    UnityPy = None  # type: ignore
    _UnityMeshHandler = None  # type: ignore


@dataclass(frozen=True, slots=True)
class SubMeshData:
    name: str
    # Flat triangle lists: len(vertices) == triangle_count * 9, len(normals) == triangle_count * 9, len(uvs) == triangle_count * 6
    vertices: tuple[float, ...]
    normals: tuple[float, ...]
    uvs: tuple[float, ...]
    color: tuple[float, float, float, float]  # RGBA 0..1
    texture_rgba: bytes | None = None
    texture_size: tuple[int, int] = (0, 0)

    @property
    def triangle_count(self) -> int:
        return len(self.vertices) // 9


@dataclass(frozen=True, slots=True)
class AssetPreviewData:
    kind: str  # "mesh" | "texture"
    asset_label: str
    bundle_name: str
    submeshes: tuple[SubMeshData, ...] = ()
    image_rgba: bytes | None = None
    image_size: tuple[int, int] = (0, 0)
    # Extra metadata for offline 2D orthographic Icon rendering & attachment info
    raw_submeshes: tuple[SubMeshData, ...] = ()
    icon_camera_mat: tuple[tuple[float, ...], ...] | None = None
    size_x: int = 1
    size_y: int = 1
    size_z: float = 0.0
    assembled_attachments: tuple[str, ...] = ()

    @property
    def total_triangles(self) -> int:
        return sum(s.triangle_count for s in self.submeshes)


# --- Small thread-safe LRU caches for UnityPy environments, textures, MasterBundle configs & attachment indices ---
_CACHE_LOCK = threading.Lock()
_BUNDLE_CACHE: OrderedDict[Path, tuple[Any, dict[str, Any]]] = OrderedDict()
_MAX_CACHED_BUNDLES = 6
_ATTACH_INDEX_CACHE: OrderedDict[Path, tuple[dict[tuple[str, int], Path], dict[int, Path], dict[str, Path]]] = OrderedDict()
_MAX_ATTACH_INDICES = 8
_TEX_CACHE: OrderedDict[tuple[str, str, str, int, int], tuple[bytes, tuple[int, int]]] = OrderedDict()
_MAX_CACHED_TEXTURES = 160
_MB_CONFIG_CACHE: OrderedDict[Path, tuple[Path, Path, str] | None] = OrderedDict()
_MAX_MB_CONFIGS = 1024

_ATTACHMENT_SLOTS = ("sight", "magazine", "barrel", "grip", "tactical")
_SLOT_SUBDIRS: dict[str, tuple[str, ...]] = {
    "sight": ("Sights", "Optics"),
    "magazine": ("Magazines",),
    "barrel": ("Barrels",),
    "grip": ("Grips",),
    "tactical": ("Tacticals",),
}
_TYPE_TO_SLOT: dict[str, str] = {
    "sight": "sight",
    "optic": "sight",
    "magazine": "magazine",
    "barrel": "barrel",
    "grip": "grip",
    "tactical": "tactical",
}


def clear_bundle_cache() -> None:
    with _CACHE_LOCK:
        _BUNDLE_CACHE.clear()
        _ATTACH_INDEX_CACHE.clear()
        _TEX_CACHE.clear()
        _MB_CONFIG_CACHE.clear()


def _load_bundle_indexed(bundle_path: Path) -> tuple[Any, dict[str, Any]]:
    if UnityPy is None:
        raise RuntimeError("未安装 UnityPy，无法解析 3D 资产包。")
    resolved = bundle_path.resolve()
    with _CACHE_LOCK:
        cached = _BUNDLE_CACHE.get(resolved)
        if cached is not None:
            _BUNDLE_CACHE.move_to_end(resolved)
            return cached

    env = UnityPy.load(str(resolved))
    lower_map = {k.lower(): v for k, v in env.container.items()}

    with _CACHE_LOCK:
        _BUNDLE_CACHE[resolved] = (env, lower_map)
        _BUNDLE_CACHE.move_to_end(resolved)
        while len(_BUNDLE_CACHE) > _MAX_CACHED_BUNDLES:
            _BUNDLE_CACHE.popitem(last=False)
    return env, lower_map


# --- 4x4 matrix math (pure Python, zero numpy requirement) ---
Mat4 = list[list[float]]


def _mat4_identity() -> Mat4:
    return [
        [1.0, 0.0, 0.0, 0.0],
        [0.0, 1.0, 0.0, 0.0],
        [0.0, 0.0, 1.0, 0.0],
        [0.0, 0.0, 0.0, 1.0],
    ]


def _mat4_mul(a: Mat4, b: Mat4) -> Mat4:
    out = [[0.0] * 4 for _ in range(4)]
    for i in range(4):
        ai0, ai1, ai2, ai3 = a[i]
        for j in range(4):
            out[i][j] = ai0 * b[0][j] + ai1 * b[1][j] + ai2 * b[2][j] + ai3 * b[3][j]
    return out


def _mat4_trs(
    pos: tuple[float, float, float],
    rot: tuple[float, float, float, float],
    scale: tuple[float, float, float],
) -> Mat4:
    px, py, pz = pos
    qx, qy, qz, qw = rot
    sx, sy, sz = scale

    norm = math.sqrt(qx * qx + qy * qy + qz * qz + qw * qw)
    if norm > 1e-8:
        qx, qy, qz, qw = qx / norm, qy / norm, qz / norm, qw / norm
    else:
        qx, qy, qz, qw = 0.0, 0.0, 0.0, 1.0

    xx, yy, zz = qx * qx, qy * qy, qz * qz
    xy, xz, yz = qx * qy, qx * qz, qy * qz
    wx, wy, wz = qw * qx, qw * qy, qw * qz

    return [
        [(1.0 - 2.0 * (yy + zz)) * sx, (2.0 * (xy - wz)) * sy, (2.0 * (xz + wy)) * sz, px],
        [(2.0 * (xy + wz)) * sx, (1.0 - 2.0 * (xx + zz)) * sy, (2.0 * (yz - wx)) * sz, py],
        [(2.0 * (xz - wy)) * sx, (2.0 * (yz + wx)) * sy, (1.0 - 2.0 * (xx + yy)) * sz, pz],
        [0.0, 0.0, 0.0, 1.0],
    ]


def _transform_point(m: Mat4, x: float, y: float, z: float) -> tuple[float, float, float]:
    return (
        m[0][0] * x + m[0][1] * y + m[0][2] * z + m[0][3],
        m[1][0] * x + m[1][1] * y + m[1][2] * z + m[1][3],
        m[2][0] * x + m[2][1] * y + m[2][2] * z + m[2][3],
    )


def _transform_dir(m: Mat4, x: float, y: float, z: float) -> tuple[float, float, float]:
    nx = m[0][0] * x + m[0][1] * y + m[0][2] * z
    ny = m[1][0] * x + m[1][1] * y + m[1][2] * z
    nz = m[2][0] * x + m[2][1] * y + m[2][2] * z
    length = math.sqrt(nx * nx + ny * ny + nz * nz)
    if length > 1e-8:
        return (nx / length, ny / length, nz / length)
    return (0.0, 1.0, 0.0)


# --- Unturned MasterBundle / legacy .unity3d discovery ---
def _read_sibling_asset_meta(folder: Path) -> dict[str, str]:
    candidates = [folder / f"{folder.name}.dat", folder / "Asset.dat"]
    for p in folder.iterdir():
        if p.is_file() and p.suffix.lower() == ".dat" and p.name.lower() not in {"english.dat", "schinese.dat"}:
            if p not in candidates:
                candidates.append(p)
    for dat_path in candidates:
        if dat_path.is_file():
            try:
                doc = read_dat(dat_path)
                return {e.key.casefold(): e.value.strip() for e in doc.entries}
            except (OSError, ValueError):
                continue
    return {}


def _find_masterbundle_config(folder: Path) -> tuple[Path, Path, str] | None:
    """Walk upward from folder to find MasterBundle.dat -> (bundle_file, mb_dir, asset_prefix) (cached)."""
    resolved = folder.resolve()
    with _CACHE_LOCK:
        if resolved in _MB_CONFIG_CACHE:
            _MB_CONFIG_CACHE.move_to_end(resolved)
            return _MB_CONFIG_CACHE[resolved]

    result: tuple[Path, Path, str] | None = None
    cur = resolved
    for _ in range(10):
        mb_dat = cur / "MasterBundle.dat"
        if mb_dat.is_file():
            try:
                doc = read_dat(mb_dat)
                kv = {e.key.casefold(): e.value.strip() for e in doc.entries}
                bundle_name = kv.get("asset_bundle_name", "")
                prefix = kv.get("asset_prefix", "").strip("/\\")
                if bundle_name:
                    bundle_file = cur / bundle_name
                    if bundle_file.is_file():
                        result = (bundle_file, cur, prefix)
                        break
            except (OSError, ValueError):
                pass
        if cur.parent == cur:
            break
        cur = cur.parent

    with _CACHE_LOCK:
        _MB_CONFIG_CACHE[resolved] = result
        _MB_CONFIG_CACHE.move_to_end(resolved)
        while len(_MB_CONFIG_CACHE) > _MAX_MB_CONFIGS:
            _MB_CONFIG_CACHE.popitem(last=False)
    return result


_SKIP_GO_NAMES = {
    "model_1",
    "model_2",
    "model_3",
    "clip",
    "nav",
    "skybox",
    "slots",
    "occlusion",
    "trigger",
    "area",
    "collider",
    "colliders",
    "bounds",
    "block",
}

_PREFAB_PRIORITY = (
    "item.prefab",
    "vehicle.prefab",
    "object.prefab",
    "hat.prefab",
    "backpack.prefab",
    "vest.prefab",
    "mask.prefab",
    "glasses.prefab",
    "barricade.prefab",
    "structure.prefab",
    "sight.prefab",
    "barrel.prefab",
    "grip.prefab",
    "tactical.prefab",
    "magazine.prefab",
    "resource.prefab",
)

_TEXTURE_PRIORITY = (
    "shirt.png",
    "pants.png",
    "texture.png",
    "item.png",
    "icon.png",
)


def _extract_material(mr_obj: Any, submesh_idx: int) -> tuple[tuple[float, float, float, float], bytes | None, tuple[int, int]]:
    color = (0.78, 0.80, 0.84, 1.0)
    tex_rgba: bytes | None = None
    tex_size = (0, 0)
    if mr_obj is None:
        return color, tex_rgba, tex_size

    mats = getattr(mr_obj, "m_Materials", None) or []
    if not mats:
        return color, tex_rgba, tex_size
    mp = mats[min(submesh_idx, len(mats) - 1)]
    if not mp or not getattr(mp, "path_id", 0):
        return color, tex_rgba, tex_size
    try:
        mat = mp.read()
    except Exception:  # noqa: BLE001
        return color, tex_rgba, tex_size

    props = getattr(mat, "m_SavedProperties", None)
    if props is None:
        return color, tex_rgba, tex_size

    try:
        colors = {getattr(k, "name", k): v for k, v in getattr(props, "m_Colors", [])}
    except Exception:  # noqa: BLE001
        colors = {}
    main_col = colors.get("_Color") or colors.get("_BaseColor") or colors.get("_TintColor")
    if main_col is not None:
        try:
            color = (float(main_col.r), float(main_col.g), float(main_col.b), float(getattr(main_col, "a", 1.0)))
        except Exception:  # noqa: BLE001
            pass

    try:
        texs = {getattr(k, "name", k): v for k, v in getattr(props, "m_TexEnvs", [])}
    except Exception:  # noqa: BLE001
        texs = {}
    main_tex = texs.get("_MainTex") or texs.get("_BaseMap")
    tex_pptr = getattr(main_tex, "m_Texture", None) if main_tex is not None else None
    tex_pid = getattr(tex_pptr, "path_id", 0) if tex_pptr is not None else 0
    if tex_pptr is not None and tex_pid:
        af = getattr(tex_pptr, "assetsfile", None) or getattr(tex_pptr, "assets_file", None)
        par = getattr(af, "parent", None)
        gpar = getattr(par, "parent", None)
        tex_key = (
            str(getattr(gpar, "path", "") or ""),
            str(getattr(par, "name", "") or ""),
            str(getattr(af, "name", "") or ""),
            int(getattr(tex_pptr, "file_id", 0)),
            int(tex_pid),
        )
        cached_tex = None
        with _CACHE_LOCK:
            cached_tex = _TEX_CACHE.get(tex_key)
            if cached_tex is not None:
                _TEX_CACHE.move_to_end(tex_key)
        if cached_tex is not None:
            tex_rgba, tex_size = cached_tex
        else:
            try:
                tex_obj = tex_pptr.read()
                pil_img = tex_obj.image
                if pil_img is not None:
                    rgba = pil_img.convert("RGBA")
                    # Cap texture size to 512x512 for snappy OpenGL upload & low VRAM
                    if max(rgba.size) > 512:
                        rgba.thumbnail((512, 512))
                    # Flip vertically so OpenGL bottom-left UV matches Unity/OBJ V coordinate
                    rgba = rgba.transpose(1)  # Image.FLIP_TOP_BOTTOM == 1
                    tex_rgba = rgba.tobytes()
                    tex_size = rgba.size
                    with _CACHE_LOCK:
                        _TEX_CACHE[tex_key] = (tex_rgba, tex_size)
                        _TEX_CACHE.move_to_end(tex_key)
                        while len(_TEX_CACHE) > _MAX_CACHED_TEXTURES:
                            _TEX_CACHE.popitem(last=False)
            except Exception:  # noqa: BLE001
                pass

    return color, tex_rgba, tex_size


def _extract_mesh_groups_binary(
    mesh_obj: Any,
    world_mat: Mat4,
    go_name: str,
    mr_obj: Any,
) -> list[SubMeshData] | None:
    """Fast binary MeshHandler extraction skipping UnityPy's slow ASCII .obj export/parse round-trip."""
    if _UnityMeshHandler is None:
        return None
    try:
        handler = _UnityMeshHandler(mesh_obj)
        handler.process()
        if handler.m_VertexCount <= 0 or not handler.m_Vertices:
            return []
        sub_tris = handler.get_triangles()
        if not sub_tris:
            return []
    except Exception:  # noqa: BLE001
        return None

    m00, m01, m02, m03 = world_mat[0]
    m10, m11, m12, m13 = world_mat[1]
    m20, m21, m22, m23 = world_mat[2]
    sqrt = math.sqrt

    positions: list[tuple[float, float, float]] = []
    for pos in handler.m_Vertices:
        vx = pos[0] if pos[0] == pos[0] else 0.0
        vy = pos[1] if pos[1] == pos[1] else 0.0
        vz = pos[2] if pos[2] == pos[2] else 0.0
        positions.append((
            m00 * vx + m01 * vy + m02 * vz + m03,
            m10 * vx + m11 * vy + m12 * vz + m13,
            m20 * vx + m21 * vy + m22 * vz + m23,
        ))

    normals: list[tuple[float, float, float]] = []
    if handler.m_Normals:
        for nrm in handler.m_Normals:
            nx0 = nrm[0] if nrm[0] == nrm[0] else 0.0
            ny0 = nrm[1] if nrm[1] == nrm[1] else 0.0
            nz0 = nrm[2] if nrm[2] == nrm[2] else 0.0
            nx = m00 * nx0 + m01 * ny0 + m02 * nz0
            ny = m10 * nx0 + m11 * ny0 + m12 * nz0
            nz = m20 * nx0 + m21 * ny0 + m22 * nz0
            nlen = sqrt(nx * nx + ny * ny + nz * nz)
            if nlen > 1e-8:
                inv = 1.0 / nlen
                normals.append((nx * inv, ny * inv, nz * inv))
            else:
                normals.append((0.0, 1.0, 0.0))

    raw_uv0 = handler.m_UV0
    uvs: list[tuple[float, float]] = (
        [(u[0] if u[0] == u[0] else 0.0, u[1] if u[1] == u[1] else 0.0) for u in raw_uv0]
        if raw_uv0
        else []
    )
    n_pos = len(positions)
    n_nrm = len(normals)
    n_uv = len(uvs)

    submeshes: list[SubMeshData] = []
    for idx, triangles in enumerate(sub_tris):
        if not triangles:
            continue
        flat_v: list[float] = []
        flat_n: list[float] = []
        flat_uv: list[float] = []
        ext_v = flat_v.extend
        ext_n = flat_n.extend
        ext_uv = flat_uv.extend

        for a, b, c in triangles:
            # Match UnityPy's OBJ winding order (c, b, a)
            if not (0 <= c < n_pos and 0 <= b < n_pos and 0 <= a < n_pos):
                continue
            p0, p1, p2 = positions[c], positions[b], positions[a]
            ext_v(p0)
            ext_v(p1)
            ext_v(p2)
            if c < n_nrm and b < n_nrm and a < n_nrm:
                ext_n(normals[c])
                ext_n(normals[b])
                ext_n(normals[a])
            else:
                ax, ay, az = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
                bx, by, bz = p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]
                cx, cy, cz = ay * bz - az * by, az * bx - ax * bz, ax * by - ay * bx
                clen = sqrt(cx * cx + cy * cy + cz * cz)
                fn = (cx / clen, cy / clen, cz / clen) if clen > 1e-8 else (0.0, 1.0, 0.0)
                ext_n(fn)
                ext_n(fn)
                ext_n(fn)
            if c < n_uv and b < n_uv and a < n_uv:
                ext_uv(uvs[c])
                ext_uv(uvs[b])
                ext_uv(uvs[a])
            else:
                ext_uv((0.0, 0.0, 0.0, 0.0, 0.0, 0.0))

        if flat_v:
            col, tex_rgba, tex_size = _extract_material(mr_obj, idx)
            submeshes.append(
                SubMeshData(
                    name=go_name,
                    vertices=tuple(flat_v),
                    normals=tuple(flat_n),
                    uvs=tuple(flat_uv),
                    color=col,
                    texture_rgba=tex_rgba,
                    texture_size=tex_size,
                )
            )
    return submeshes


def _parse_obj_mesh_groups(
    obj_text: str,
    world_mat: Mat4,
    go_name: str,
    mr_obj: Any,
) -> list[SubMeshData]:
    positions: list[tuple[float, float, float]] = []
    texcoords: list[tuple[float, float]] = []
    normals: list[tuple[float, float, float]] = []

    groups: list[tuple[int, list[tuple[int, int, int]]]] = []
    current_tris: list[tuple[int, int, int]] = []
    submesh_idx = 0

    for line in obj_text.splitlines():
        if not line:
            continue
        if line.startswith("v "):
            parts = line.split()
            if len(parts) >= 4:
                # UnityPy's OBJ export negates X to convert Unity LH -> RH; flip back consistently before applying Unity TRS,
                # then negate final X at render normalization so handedness stays faithful!
                vx, vy, vz = -float(parts[1]), float(parts[2]), float(parts[3])
                positions.append(_transform_point(world_mat, vx, vy, vz))
        elif line.startswith("vt "):
            parts = line.split()
            if len(parts) >= 3:
                texcoords.append((float(parts[1]), float(parts[2])))
        elif line.startswith("vn "):
            parts = line.split()
            if len(parts) >= 4:
                nx, ny, nz = -float(parts[1]), float(parts[2]), float(parts[3])
                normals.append(_transform_dir(world_mat, nx, ny, nz))
        elif line.startswith("g ") and current_tris:
            groups.append((submesh_idx, current_tris))
            submesh_idx += 1
            current_tris = []
        elif line.startswith("f "):
            face_verts: list[tuple[int, int, int]] = []
            for tok in line.split()[1:]:
                segs = tok.split("/")
                vi = int(segs[0]) - 1 if segs[0] else -1
                ti = int(segs[1]) - 1 if len(segs) > 1 and segs[1] else -1
                ni = int(segs[2]) - 1 if len(segs) > 2 and segs[2] else -1
                face_verts.append((vi, ti, ni))
            # Fan-triangulate polygons
            for k in range(1, len(face_verts) - 1):
                current_tris.append((face_verts[0], face_verts[k], face_verts[k + 1]))

    if current_tris:
        groups.append((submesh_idx, current_tris))

    if not groups or not positions:
        return []

    submeshes: list[SubMeshData] = []
    for idx, tris in groups:
        flat_v: list[float] = []
        flat_n: list[float] = []
        flat_uv: list[float] = []

        for v0, v1, v2 in tris:
            i0, i1, i2 = v0[0], v1[0], v2[0]
            if not (0 <= i0 < len(positions) and 0 <= i1 < len(positions) and 0 <= i2 < len(positions)):
                continue
            p0, p1, p2 = positions[i0], positions[i1], positions[i2]

            # Compute fallback face normal if mesh lacks normals
            fn: tuple[float, float, float] | None = None
            if not (0 <= v0[2] < len(normals) and 0 <= v1[2] < len(normals) and 0 <= v2[2] < len(normals)):
                ax, ay, az = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
                bx, by, bz = p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]
                cx, cy, cz = ay * bz - az * by, az * bx - ax * bz, ax * by - ay * bx
                clen = math.sqrt(cx * cx + cy * cy + cz * cz)
                fn = (cx / clen, cy / clen, cz / clen) if clen > 1e-8 else (0.0, 1.0, 0.0)

            for p, vspec in ((p0, v0), (p1, v1), (p2, v2)):
                flat_v.extend(p)
                if fn is not None:
                    flat_n.extend(fn)
                else:
                    flat_n.extend(normals[vspec[2]])
                if 0 <= vspec[1] < len(texcoords):
                    flat_uv.extend(texcoords[vspec[1]])
                else:
                    flat_uv.extend((0.0, 0.0))

        if flat_v:
            col, tex_rgba, tex_size = _extract_material(mr_obj, idx)
            submeshes.append(
                SubMeshData(
                    name=go_name,
                    vertices=tuple(flat_v),
                    normals=tuple(flat_n),
                    uvs=tuple(flat_uv),
                    color=col,
                    texture_rgba=tex_rgba,
                    texture_size=tex_size,
                )
            )
    return submeshes


def _extract_prefab_raw_and_hooks(
    go_pptr: Any,
    root_mat: Mat4 | None = None,
    *,
    ignore_root_transform: bool = False,
) -> tuple[list[SubMeshData], dict[str, Mat4]]:
    """Extract un-normalized Unity-space submeshes and named child hook transforms (Icon, Sight, Magazine, etc.)."""
    collected: list[SubMeshData] = []
    hooks: dict[str, Mat4] = {}
    visited: set[int] = set()
    hook_names = {"icon", "sight", "magazine", "barrel", "grip", "tactical"}

    def _walk(obj_ref: Any, parent_mat: Mat4, depth: int) -> None:
        if depth > 12:
            return
        pid = getattr(obj_ref, "path_id", None)
        if pid in visited:
            return
        if pid is not None:
            visited.add(pid)
        try:
            go = obj_ref.read()
        except Exception:  # noqa: BLE001
            return

        if getattr(go, "m_IsActive", 1) == 0:
            return
        go_name = str(getattr(go, "m_Name", ""))
        if depth > 0 and go_name.lower() in _SKIP_GO_NAMES:
            return

        resolved_comps = []
        for c in getattr(go, "m_Component", []):
            pptr = getattr(c, "component", c)
            try:
                resolved_comps.append(pptr.read())
            except Exception:  # noqa: BLE001
                continue

        tr = next((x for x in resolved_comps if type(x).__name__ == "Transform"), None)
        mf = next((x for x in resolved_comps if type(x).__name__ == "MeshFilter"), None)
        mr = next((x for x in resolved_comps if type(x).__name__ == "MeshRenderer"), None)
        smr = next((x for x in resolved_comps if type(x).__name__ == "SkinnedMeshRenderer"), None)

        local_mat = _mat4_identity()
        if tr is not None and not (depth == 0 and ignore_root_transform):
            lp = getattr(tr, "m_LocalPosition", None)
            lr = getattr(tr, "m_LocalRotation", None)
            ls = getattr(tr, "m_LocalScale", None)
            pos = (float(lp.x), float(lp.y), float(lp.z)) if lp else (0.0, 0.0, 0.0)
            rot = (float(lr.x), float(lr.y), float(lr.z), float(lr.w)) if lr else (0.0, 0.0, 0.0, 1.0)
            scl = (float(ls.x), float(ls.y), float(ls.z)) if ls else (1.0, 1.0, 1.0)
            local_mat = _mat4_trs(pos, rot, scl)
        world_mat = _mat4_mul(parent_mat, local_mat)

        if depth > 0 and go_name.lower() in hook_names:
            hooks.setdefault(go_name.lower(), world_mat)

        mesh_pptr = None
        renderer = None
        if mf is not None:
            mesh_pptr = getattr(mf, "m_Mesh", None)
            renderer = mr
        elif smr is not None:
            mesh_pptr = getattr(smr, "m_Mesh", None)
            renderer = smr

        if mesh_pptr is not None and getattr(mesh_pptr, "path_id", 0):
            try:
                mesh = mesh_pptr.read()
                fast_groups = _extract_mesh_groups_binary(mesh, world_mat, go_name, renderer)
                if fast_groups is not None:
                    collected.extend(fast_groups)
                else:
                    obj_text = mesh.export()
                    if isinstance(obj_text, str) and obj_text:
                        collected.extend(_parse_obj_mesh_groups(obj_text, world_mat, go_name, renderer))
            except Exception:  # noqa: BLE001
                pass

        if tr is not None:
            # Prefer LOD0 (Model_0) when both Model_0 and Model_1 exist among siblings
            child_gos: list[tuple[str, Any]] = []
            for ch in getattr(tr, "m_Children", []):
                if not ch or not getattr(ch, "path_id", 0):
                    continue
                try:
                    ch_tr = ch.read()
                    ch_go = getattr(ch_tr, "m_GameObject", None)
                    if ch_go and getattr(ch_go, "path_id", 0):
                        child_gos.append((str(getattr(ch_go.read(), "m_Name", "")), ch_go))
                except Exception:  # noqa: BLE001
                    continue

            has_model_0 = any(name.lower() == "model_0" for name, _ in child_gos)
            for name, ch_go in child_gos:
                if has_model_0 and name.lower().startswith("model_") and name.lower() != "model_0":
                    continue
                _walk(ch_go, world_mat, depth + 1)

    _walk(go_pptr, root_mat or _mat4_identity(), 0)
    return collected, hooks


def _extract_prefab_submeshes(go_pptr: Any) -> list[SubMeshData]:
    raw, _hooks = _extract_prefab_raw_and_hooks(go_pptr)
    return _normalize_submeshes(raw)


def _index_attachments_under_bundles(bundles_dir: Path) -> tuple[dict[tuple[str, int], Path], dict[int, Path], dict[str, Path]]:
    """Lazily build and cache an attachment folder index (Sight/Magazine/Barrel/Grip/Tactical) under a Bundles dir."""
    resolved = bundles_dir.resolve()
    with _CACHE_LOCK:
        cached = _ATTACH_INDEX_CACHE.get(resolved)
        if cached is not None:
            _ATTACH_INDEX_CACHE.move_to_end(resolved)
            return cached

    by_slot_id: dict[tuple[str, int], Path] = {}
    by_id: dict[int, Path] = {}
    by_guid: dict[str, Path] = {}

    items_dir = resolved / "Items"
    scan_roots: list[Path] = []
    if items_dir.is_dir():
        for subnames in _SLOT_SUBDIRS.values():
            for sub in subnames:
                cand = items_dir / sub
                if cand.is_dir():
                    scan_roots.append(cand)
        if not scan_roots:
            scan_roots.append(items_dir)
    elif resolved.is_dir():
        scan_roots.append(resolved)

    stack = list(scan_roots)
    visited_dirs: set[Path] = set()
    while stack:
        cur = stack.pop()
        if cur in visited_dirs:
            continue
        visited_dirs.add(cur)
        try:
            entries = list(os.scandir(cur))
        except OSError:
            continue
        dat_files: list[Path] = []
        for entry in entries:
            if entry.is_dir():
                if entry.name.lower() not in {".git", "__pycache__"}:
                    stack.append(Path(entry.path))
            elif entry.is_file() and entry.name.lower().endswith(".dat"):
                lname = entry.name.lower()
                if lname not in {"english.dat", "schinese.dat", "masterbundle.dat"}:
                    dat_files.append(Path(entry.path))
        if not dat_files:
            continue
        # Prefer folder-named .dat or Asset.dat
        dat_files.sort(key=lambda p: (0 if p.stem.lower() == cur.name.lower() else (1 if p.name.lower() == "asset.dat" else 2)))
        try:
            doc = read_dat(dat_files[0])
            kv = {e.key.casefold(): e.value.strip() for e in doc.entries}
        except (OSError, ValueError):
            continue
        slot = _TYPE_TO_SLOT.get(kv.get("type", "").lower())
        if not slot:
            continue
        guid = kv.get("guid", "").strip().lower()
        if guid:
            by_guid.setdefault(guid, cur)
        raw_id = kv.get("id", "").strip()
        if raw_id.isdigit():
            iid = int(raw_id)
            if iid > 0:
                by_slot_id.setdefault((slot, iid), cur)
                by_id.setdefault(iid, cur)

    result = (by_slot_id, by_id, by_guid)
    with _CACHE_LOCK:
        _ATTACH_INDEX_CACHE[resolved] = result
        _ATTACH_INDEX_CACHE.move_to_end(resolved)
        while len(_ATTACH_INDEX_CACHE) > _MAX_ATTACH_INDICES:
            _ATTACH_INDEX_CACHE.popitem(last=False)
    return result


def _find_attachment_folder(
    slot: str,
    ref_value: str,
    *,
    search_bundles_dirs: list[Path],
    attachment_resolver: Callable[[str, str], Path | None] | None = None,
) -> Path | None:
    ref = ref_value.strip()
    if not ref or ref == "0":
        return None
    if attachment_resolver is not None:
        try:
            found = attachment_resolver(slot, ref)
            if found is not None and found.is_dir():
                return found
        except Exception:  # noqa: BLE001
            pass

    is_num = ref.isdigit()
    iid = int(ref) if is_num else None
    ref_low = ref.lower()
    for bdir in search_bundles_dirs:
        if not bdir.is_dir():
            continue
        by_slot_id, by_id, by_guid = _index_attachments_under_bundles(bdir)
        if iid is not None:
            hit = by_slot_id.get((slot, iid)) or by_id.get(iid)
            if hit is not None:
                return hit
        else:
            hit = by_guid.get(ref_low)
            if hit is not None:
                return hit
    return None


def _extract_attachment_meshes(
    att_folder: Path,
    slot: str,
    hook_mat: Mat4,
    *,
    game_root: Path | None = None,
) -> list[SubMeshData]:
    """Load an attachment's mount prefab (<slot>.prefab -> item.prefab) transformed by hook_mat."""
    prefab_names = (f"{slot}.prefab", "item.prefab")
    # 1. Legacy .unity3d in attachment folder
    for u3d in sorted(
        (p for p in att_folder.iterdir() if p.is_file() and p.suffix.lower() == ".unity3d"),
        key=lambda p: p.name.lower(),
    ):
        try:
            _env, lower_map = _load_bundle_indexed(u3d)
            for fname in prefab_names:
                for key, obj in lower_map.items():
                    if (key.endswith("/" + fname) or key == fname) and obj.type.name == "GameObject":
                        meshes, _ = _extract_prefab_raw_and_hooks(obj, hook_mat, ignore_root_transform=True)
                        if meshes:
                            return meshes
        except Exception:  # noqa: BLE001
            continue

    # 2. MasterBundle walking upward from attachment folder
    mb_info = _find_masterbundle_config(att_folder)
    if mb_info is not None:
        bundle_file, mb_dir, prefix = mb_info
        try:
            rel_dir = att_folder.resolve().relative_to(mb_dir.resolve()).as_posix()
            full_prefix = f"{prefix}/{rel_dir}".strip("/").lower() if prefix else rel_dir.lower()
            _env, lower_map = _load_bundle_indexed(bundle_file)
            for fname in prefab_names:
                obj = lower_map.get(f"{full_prefix}/{fname}")
                if obj is not None and obj.type.name == "GameObject":
                    meshes, _ = _extract_prefab_raw_and_hooks(obj, hook_mat, ignore_root_transform=True)
                    if meshes:
                        return meshes
        except Exception:  # noqa: BLE001
            pass

    # 3. Fallback to game core.masterbundle if Master_Bundle_Override set
    if game_root is not None:
        meta = _read_sibling_asset_meta(att_folder)
        override_mb = meta.get("master_bundle_override", "")
        if override_mb:
            core_mb = Path(game_root) / "Bundles" / override_mb
            if core_mb.is_file():
                try:
                    _env, lower_map = _load_bundle_indexed(core_mb)
                    target_tail = f"/{att_folder.name.lower()}/"
                    for fname in prefab_names:
                        suffix = target_tail + fname
                        for key, obj in lower_map.items():
                            if key.endswith(suffix) and obj.type.name == "GameObject":
                                meshes, _ = _extract_prefab_raw_and_hooks(obj, hook_mat, ignore_root_transform=True)
                                if meshes:
                                    return meshes
                except Exception:  # noqa: BLE001
                    pass
    return []


def _parse_int_meta(meta: dict[str, str], key: str, default: int = 1) -> int:
    raw = meta.get(key, "").strip()
    try:
        v = int(float(raw))
        return v if v > 0 else default
    except (TypeError, ValueError):
        return default


def _parse_float_meta(meta: dict[str, str], key: str, default: float = 0.0) -> float:
    raw = meta.get(key, "").strip()
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


def _build_mesh_preview(
    raw_submeshes: list[SubMeshData],
    hooks: dict[str, Mat4],
    *,
    asset_label: str,
    bundle_name: str,
    meta: dict[str, str],
    search_bundles_dirs: list[Path],
    game_root: Path | None = None,
    attachment_resolver: Callable[[str, str], Path | None] | None = None,
    for_icon_only: bool = False,
) -> AssetPreviewData | None:
    if not raw_submeshes:
        return None
    assembled = list(raw_submeshes)
    mounted_labels: list[str] = []

    # Auto-mount default Gun attachments (Sight, Magazine, Barrel, Grip, Tactical) onto their hooks!
    if meta.get("type", "").lower() == "gun":
        for slot in _ATTACHMENT_SLOTS:
            hook_mat = hooks.get(slot)
            ref_val = meta.get(slot, "").strip()
            if hook_mat is None or not ref_val or ref_val == "0":
                continue
            att_folder = _find_attachment_folder(
                slot,
                ref_val,
                search_bundles_dirs=search_bundles_dirs,
                attachment_resolver=attachment_resolver,
            )
            if att_folder is None:
                continue
            att_meshes = _extract_attachment_meshes(att_folder, slot, hook_mat, game_root=game_root)
            if att_meshes:
                assembled.extend(att_meshes)
                mounted_labels.append(f"{slot.capitalize()} #{ref_val}" if ref_val.isdigit() else slot.capitalize())

    icon_mat = hooks.get("icon")
    icon_mat_tuple = tuple(tuple(row) for row in icon_mat) if icon_mat is not None else None
    # When streaming 2D icons with an Icon hook camera, skip the extra _normalize_submeshes pass!
    normalized = () if (for_icon_only and icon_mat_tuple is not None) else tuple(_normalize_submeshes(assembled))
    return AssetPreviewData(
        kind="mesh",
        asset_label=asset_label,
        bundle_name=bundle_name,
        submeshes=normalized,
        raw_submeshes=tuple(assembled),
        icon_camera_mat=icon_mat_tuple,
        size_x=_parse_int_meta(meta, "size_x", 1),
        size_y=_parse_int_meta(meta, "size_y", 1),
        size_z=_parse_float_meta(meta, "size_z", 0.0),
        assembled_attachments=tuple(mounted_labels),
    )


def _normalize_submeshes(submeshes: list[SubMeshData]) -> list[SubMeshData]:
    """Center all vertices around origin and scale to fit inside a unit radius sphere (flipping X for RH OpenGL)."""
    if not submeshes:
        return []
    min_x = min_y = min_z = float("inf")
    max_x = max_y = max_z = float("-inf")
    for sm in submeshes:
        v = sm.vertices
        for i in range(0, len(v), 3):
            x, y, z = -v[i], v[i + 1], v[i + 2]
            if x < min_x:
                min_x = x
            if x > max_x:
                max_x = x
            if y < min_y:
                min_y = y
            if y > max_y:
                max_y = y
            if z < min_z:
                min_z = z
            if z > max_z:
                max_z = z

    cx = (min_x + max_x) * 0.5
    cy = (min_y + max_y) * 0.5
    cz = (min_z + max_z) * 0.5
    extent = max(max_x - min_x, max_y - min_y, max_z - min_z, 1e-5)
    scale = 1.65 / extent

    normalized: list[SubMeshData] = []
    for sm in submeshes:
        v = sm.vertices
        n = sm.normals
        new_v = [0.0] * len(v)
        new_n = [0.0] * len(n)
        for i in range(0, len(v), 3):
            new_v[i] = (-v[i] - cx) * scale
            new_v[i + 1] = (v[i + 1] - cy) * scale
            new_v[i + 2] = (v[i + 2] - cz) * scale
            new_n[i] = -n[i]
            new_n[i + 1] = n[i + 1]
            new_n[i + 2] = n[i + 2]
        normalized.append(
            SubMeshData(
                name=sm.name,
                vertices=tuple(new_v),
                normals=tuple(new_n),
                uvs=sm.uvs,
                color=sm.color,
                texture_rgba=sm.texture_rgba,
                texture_size=sm.texture_size,
            )
        )
    return normalized


def _extract_from_container(
    lower_map: dict[str, Any],
    folder_prefix_lower: str,
    bundle_name: str,
    *,
    meta: dict[str, str],
    search_bundles_dirs: list[Path],
    game_root: Path | None = None,
    attachment_resolver: Callable[[str, str], Path | None] | None = None,
    for_icon_only: bool = False,
) -> AssetPreviewData | None:
    """Locate the best prefab or 2D texture under folder_prefix_lower inside a loaded UnityFS container."""
    prefix = folder_prefix_lower.rstrip("/") + "/" if folder_prefix_lower else ""

    # 1. Try priority prefabs first
    for fname in _PREFAB_PRIORITY:
        key = prefix + fname
        obj = lower_map.get(key)
        if obj is not None and obj.type.name == "GameObject":
            raw, hooks = _extract_prefab_raw_and_hooks(obj)
            built = _build_mesh_preview(
                raw,
                hooks,
                asset_label=fname,
                bundle_name=bundle_name,
                meta=meta,
                search_bundles_dirs=search_bundles_dirs,
                game_root=game_root,
                attachment_resolver=attachment_resolver,
                for_icon_only=for_icon_only,
            )
            if built is not None:
                return built

    # 2. Try priority textures (Shirts, Pants, etc.)
    for fname in _TEXTURE_PRIORITY:
        key = prefix + fname
        obj = lower_map.get(key)
        if obj is not None and obj.type.name == "Texture2D":
            try:
                pil_img = obj.read().image
                if pil_img is not None:
                    rgba = pil_img.convert("RGBA")
                    return AssetPreviewData(
                        kind="texture",
                        asset_label=fname,
                        bundle_name=bundle_name,
                        image_rgba=rgba.tobytes(),
                        image_size=rgba.size,
                    )
            except Exception:  # noqa: BLE001
                continue

    # 3. Fallback: any GameObject prefab or Texture2D under prefix (excluding Animations/Nav/Skybox/Effect)
    if prefix:
        for key, obj in lower_map.items():
            if not key.startswith(prefix):
                continue
            leaf = key[len(prefix) :]
            if "/" in leaf:
                continue
            if obj.type.name == "GameObject" and leaf.endswith(".prefab") and leaf not in {
                "animations.prefab",
                "nav.prefab",
                "skybox.prefab",
                "slots.prefab",
                "clip.prefab",
            }:
                raw, hooks = _extract_prefab_raw_and_hooks(obj)
                built = _build_mesh_preview(
                    raw,
                    hooks,
                    asset_label=leaf,
                    bundle_name=bundle_name,
                    meta=meta,
                    search_bundles_dirs=search_bundles_dirs,
                    game_root=game_root,
                    attachment_resolver=attachment_resolver,
                    for_icon_only=for_icon_only,
                )
                if built is not None:
                    return built
    return None


def _extract_from_legacy_unity3d(
    bundle_path: Path,
    *,
    meta: dict[str, str],
    search_bundles_dirs: list[Path],
    game_root: Path | None = None,
    attachment_resolver: Callable[[str, str], Path | None] | None = None,
    for_icon_only: bool = False,
) -> AssetPreviewData | None:
    env, lower_map = _load_bundle_indexed(bundle_path)
    # Try container first
    for fname in _PREFAB_PRIORITY:
        for key, obj in lower_map.items():
            if key.endswith("/" + fname) or key == fname:
                if obj.type.name == "GameObject":
                    raw, hooks = _extract_prefab_raw_and_hooks(obj)
                    built = _build_mesh_preview(
                        raw,
                        hooks,
                        asset_label=fname,
                        bundle_name=bundle_path.name,
                        meta=meta,
                        search_bundles_dirs=search_bundles_dirs,
                        game_root=game_root,
                        attachment_resolver=attachment_resolver,
                        for_icon_only=for_icon_only,
                    )
                    if built is not None:
                        return built
    # Fallback: scan root GameObjects in env.objects
    for obj in env.objects:
        if obj.type.name == "GameObject":
            try:
                name = str(getattr(obj.read(), "m_Name", ""))
            except Exception:  # noqa: BLE001
                continue
            if name.lower() in {"item", "vehicle", "object", "hat", "backpack", "mask", "vest", "glasses"}:
                raw, hooks = _extract_prefab_raw_and_hooks(obj)
                built = _build_mesh_preview(
                    raw,
                    hooks,
                    asset_label=f"{name}.prefab",
                    bundle_name=bundle_path.name,
                    meta=meta,
                    search_bundles_dirs=search_bundles_dirs,
                    game_root=game_root,
                    attachment_resolver=attachment_resolver,
                    for_icon_only=for_icon_only,
                )
                if built is not None:
                    return built
    return None


def resolve_asset_preview(
    english_dat: Path,
    *,
    game_root: Path | None = None,
    attachment_resolver: Callable[[str, str], Path | None] | None = None,
    meta: dict[str, str] | None = None,
    for_icon_only: bool = False,
) -> AssetPreviewData | None:
    """Resolve and extract 3D mesh (with auto-mounted Gun attachments) or 2D clothing texture."""
    if UnityPy is None:
        return None
    folder = Path(english_dat).parent
    if not folder.is_dir():
        return None

    asset_meta = meta if meta is not None else _read_sibling_asset_meta(folder)
    override_mb = asset_meta.get("master_bundle_override", "")
    mb_info = _find_masterbundle_config(folder)

    search_bundles_dirs: list[Path] = []
    if mb_info is not None:
        search_bundles_dirs.append(mb_info[1])
    else:
        cur = folder.resolve()
        for _ in range(8):
            if cur.name.lower() == "bundles":
                search_bundles_dirs.append(cur)
                break
            if cur.parent == cur:
                break
            cur = cur.parent
    if game_root is not None:
        gb = Path(game_root) / "Bundles"
        if gb.is_dir() and gb not in search_bundles_dirs:
            search_bundles_dirs.append(gb)

    # 1. Check sibling legacy .unity3d first (fast os.scandir without stat overhead)
    legacy_candidates: list[Path] = []
    try:
        with os.scandir(folder) as it:
            for entry in it:
                if entry.name.lower().endswith(".unity3d") and entry.is_file(follow_symlinks=False):
                    legacy_candidates.append(Path(entry.path))
    except OSError:
        pass
    legacy_candidates.sort(key=lambda p: p.name.lower())
    for u3d in legacy_candidates:
        try:
            res = _extract_from_legacy_unity3d(
                u3d,
                meta=asset_meta,
                search_bundles_dirs=search_bundles_dirs,
                game_root=game_root,
                attachment_resolver=attachment_resolver,
                for_icon_only=for_icon_only,
            )
            if res is not None:
                return res
        except Exception:  # noqa: BLE001
            continue

    # 2. Check MasterBundle.dat walking upward from folder
    if mb_info is not None:
        bundle_file, mb_dir, prefix = mb_info
        try:
            rel_dir = os.path.relpath(str(folder), str(mb_dir)).replace("\\", "/")
            if rel_dir == ".":
                rel_dir = ""
        except ValueError:
            rel_dir = ""
        full_prefix = f"{prefix}/{rel_dir}".strip("/") if prefix else rel_dir
        try:
            _env, lower_map = _load_bundle_indexed(bundle_file)
            res = _extract_from_container(
                lower_map,
                full_prefix.lower(),
                bundle_file.name,
                meta=asset_meta,
                search_bundles_dirs=search_bundles_dirs,
                game_root=game_root,
                attachment_resolver=attachment_resolver,
                for_icon_only=for_icon_only,
            )
            if res is not None:
                return res
        except Exception:  # noqa: BLE001
            pass

    # 3. Optional fallback to game core.masterbundle if Master_Bundle_Override specifies it
    if override_mb and game_root is not None:
        core_mb = Path(game_root) / "Bundles" / override_mb
        if core_mb.is_file():
            try:
                _env, lower_map = _load_bundle_indexed(core_mb)
                target_tail = f"/{folder.name.lower()}/"
                for key in lower_map:
                    if target_tail in key:
                        folder_prefix = key[: key.rfind("/")]
                        res = _extract_from_container(
                            lower_map,
                            folder_prefix,
                            core_mb.name,
                            meta=asset_meta,
                            search_bundles_dirs=search_bundles_dirs,
                            game_root=game_root,
                            attachment_resolver=attachment_resolver,
                            for_icon_only=for_icon_only,
                        )
                        if res is not None:
                            return res
                        break
            except Exception:  # noqa: BLE001
                pass

    return None
