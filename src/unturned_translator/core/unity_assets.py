"""Read-only UnityFS (.masterbundle / .unity3d) asset locator and 3D/2D extractor for Unturned."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import math
from pathlib import Path
import threading
from typing import Any

from .dat import read_dat

try:
    import UnityPy  # type: ignore
except ImportError:  # pragma: no cover - optional runtime guard
    UnityPy = None  # type: ignore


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

    @property
    def total_triangles(self) -> int:
        return sum(s.triangle_count for s in self.submeshes)


# --- Small thread-safe LRU cache for loaded UnityPy environments ---
_CACHE_LOCK = threading.Lock()
_BUNDLE_CACHE: OrderedDict[Path, tuple[Any, dict[str, Any]]] = OrderedDict()
_MAX_CACHED_BUNDLES = 3


def clear_bundle_cache() -> None:
    with _CACHE_LOCK:
        _BUNDLE_CACHE.clear()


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
    """Walk upward from folder to find MasterBundle.dat -> (bundle_file, mb_dir, asset_prefix)."""
    cur = folder.resolve()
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
                        return bundle_file, cur, prefix
            except (OSError, ValueError):
                pass
        if cur.parent == cur:
            break
        cur = cur.parent
    return None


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
        colors = dict(getattr(props, "m_Colors", []))
    except Exception:  # noqa: BLE001
        colors = {}
    main_col = colors.get("_Color") or colors.get("_BaseColor")
    if main_col is not None:
        try:
            color = (float(main_col.r), float(main_col.g), float(main_col.b), float(getattr(main_col, "a", 1.0)))
        except Exception:  # noqa: BLE001
            pass

    try:
        texs = dict(getattr(props, "m_TexEnvs", []))
    except Exception:  # noqa: BLE001
        texs = {}
    main_tex = texs.get("_MainTex") or texs.get("_BaseMap")
    tex_pptr = getattr(main_tex, "m_Texture", None) if main_tex is not None else None
    if tex_pptr is not None and getattr(tex_pptr, "path_id", 0):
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
        except Exception:  # noqa: BLE001
            pass

    return color, tex_rgba, tex_size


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


def _extract_prefab_submeshes(go_pptr: Any) -> list[SubMeshData]:
    collected: list[SubMeshData] = []
    visited: set[int] = set()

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
        if tr is not None:
            lp = getattr(tr, "m_LocalPosition", None)
            lr = getattr(tr, "m_LocalRotation", None)
            ls = getattr(tr, "m_LocalScale", None)
            pos = (float(lp.x), float(lp.y), float(lp.z)) if lp else (0.0, 0.0, 0.0)
            rot = (float(lr.x), float(lr.y), float(lr.z), float(lr.w)) if lr else (0.0, 0.0, 0.0, 1.0)
            scl = (float(ls.x), float(ls.y), float(ls.z)) if ls else (1.0, 1.0, 1.0)
            local_mat = _mat4_trs(pos, rot, scl)
        world_mat = _mat4_mul(parent_mat, local_mat)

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

    _walk(go_pptr, _mat4_identity(), 0)
    return _normalize_submeshes(collected)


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
) -> AssetPreviewData | None:
    """Locate the best prefab or 2D texture under folder_prefix_lower inside a loaded UnityFS container."""
    prefix = folder_prefix_lower.rstrip("/") + "/" if folder_prefix_lower else ""

    # 1. Try priority prefabs first
    for fname in _PREFAB_PRIORITY:
        key = prefix + fname
        obj = lower_map.get(key)
        if obj is not None and obj.type.name == "GameObject":
            submeshes = _extract_prefab_submeshes(obj)
            if submeshes:
                return AssetPreviewData(
                    kind="mesh",
                    asset_label=fname,
                    bundle_name=bundle_name,
                    submeshes=tuple(submeshes),
                )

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
                submeshes = _extract_prefab_submeshes(obj)
                if submeshes:
                    return AssetPreviewData(
                        kind="mesh",
                        asset_label=leaf,
                        bundle_name=bundle_name,
                        submeshes=tuple(submeshes),
                    )
    return None


def _extract_from_legacy_unity3d(bundle_path: Path) -> AssetPreviewData | None:
    env, lower_map = _load_bundle_indexed(bundle_path)
    # Try container first
    for fname in _PREFAB_PRIORITY:
        for key, obj in lower_map.items():
            if key.endswith("/" + fname) or key == fname:
                if obj.type.name == "GameObject":
                    submeshes = _extract_prefab_submeshes(obj)
                    if submeshes:
                        return AssetPreviewData(
                            kind="mesh",
                            asset_label=fname,
                            bundle_name=bundle_path.name,
                            submeshes=tuple(submeshes),
                        )
    # Fallback: scan root GameObjects in env.objects
    for obj in env.objects:
        if obj.type.name == "GameObject":
            try:
                name = str(getattr(obj.read(), "m_Name", ""))
            except Exception:  # noqa: BLE001
                continue
            if name.lower() in {"item", "vehicle", "object", "hat", "backpack", "mask", "vest", "glasses"}:
                submeshes = _extract_prefab_submeshes(obj)
                if submeshes:
                    return AssetPreviewData(
                        kind="mesh",
                        asset_label=f"{name}.prefab",
                        bundle_name=bundle_path.name,
                        submeshes=tuple(submeshes),
                    )
    return None


def resolve_asset_preview(
    english_dat: Path,
    *,
    game_root: Path | None = None,
) -> AssetPreviewData | None:
    """Resolve and extract 3D mesh or 2D clothing texture for an Unturned English.dat folder."""
    if UnityPy is None:
        return None
    folder = Path(english_dat).parent
    if not folder.is_dir():
        return None

    # 1. Check sibling legacy .unity3d first (takes precedence in Unturned unless Exclude_From_Master_Bundle is false)
    legacy_candidates = sorted(
        (p for p in folder.iterdir() if p.is_file() and p.suffix.lower() == ".unity3d"),
        key=lambda p: p.name.lower(),
    )
    for u3d in legacy_candidates:
        try:
            res = _extract_from_legacy_unity3d(u3d)
            if res is not None:
                return res
        except Exception:  # noqa: BLE001
            continue

    # 2. Check MasterBundle.dat walking upward from folder
    meta = _read_sibling_asset_meta(folder)
    override_mb = meta.get("master_bundle_override", "")

    mb_info = _find_masterbundle_config(folder)
    if mb_info is not None:
        bundle_file, mb_dir, prefix = mb_info
        try:
            rel_dir = folder.resolve().relative_to(mb_dir.resolve()).as_posix()
        except ValueError:
            rel_dir = ""
        full_prefix = f"{prefix}/{rel_dir}".strip("/") if prefix else rel_dir
        try:
            _env, lower_map = _load_bundle_indexed(bundle_file)
            res = _extract_from_container(lower_map, full_prefix.lower(), bundle_file.name)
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
                # Search by folder name suffix
                target_tail = f"/{folder.name.lower()}/"
                for key in lower_map:
                    if target_tail in key:
                        folder_prefix = key[: key.rfind("/")]
                        res = _extract_from_container(lower_map, folder_prefix, core_mb.name)
                        if res is not None:
                            return res
                        break
            except Exception:  # noqa: BLE001
                pass

    return None
