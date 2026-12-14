"""표면 중점: 뷰포트에서 클릭한 자리가 속한 면 (사람 눈에 하나로 보이는 평면 영역) 의 중심을 찾는다.

켜 두면 (on) 그 뷰포트에서 왼쪽 클릭 (움직이지 않고 뗌) 마다 맞힌 점의 면을 계산해 화면에 표시한다.
- 뷰포트 층: 호스트가 주는 vph 의 ui_zstack 위에 잘라내기 Frame + SceneView, viewport_api.add_scene_view.
  vph 가 없으면 Kit 활성 뷰포트 창의 frame 을 쓴다 (시험용)
- 클릭 제어: 켜 둔 동안 orbit 의 클릭만 막고 (메시지 버스 click_enable False, 드래그는 그대로)
  Kit 클릭 선택도 잠근다 (disable_selection). 누른 자리에서 움직였다 떼면 클릭이 아니다 (카메라 드래그)
- 면 계산 (UsdGeom.Mesh): 맞힌 점에서 가장 가까운 다각형 (seed) 의 평면을 기준으로, 법선 차이 ANGLE_DEG 안이고
  그 평면 위 (거리 <= bbox 대각선 x PLANE_TOL_RATIO) 인 다각형 중 seed 에서 변으로 이어진 것만 모은다.
  같은 위치 정점은 하나로 본다 (분리 정점 메시). 중심 = 면적 가중 무게중심. 하나뿐이면 polygon.
  Mesh 가 아니면 point (맞힌 점)
- 결과에 다시 찾는 데 필요한 정보를 넣는다: prim 경로, face_key (면 안 가장 작은 다각형 번호, 같은 면이면 늘 같다),
  seed, 지역 좌표의 맞힌 점 / 중심 / 법선, 메시 서명 (면 수, 점 수, 해시), 알고리즘 판과 허용값
"""

import asyncio
import hashlib
import math

from .surface_constant import *  # noqa: F401,F403  (색, 글자 크기, 허용값 등은 surface_constant.py 에서)


# -- 작은 계산 ---------------------------------------------------------------------------------


def _np():
    import numpy
    return numpy


def matrix_np(gf_matrix):
    """Gf.Matrix4d -> numpy (4, 4). 행 벡터 관례 (p_world = [p, 1] @ M)"""
    np = _np()
    return np.array([[float(gf_matrix[i][j]) for j in range(4)] for i in range(4)], dtype=np.float64)


def _xf(M, P):
    return P @ M[:3, :3] + M[3, :3]


def _unit(v):
    np = _np()
    n = float(np.linalg.norm(v))
    return v / n if n > 1e-300 else None


def _ranges(starts, lengths):
    """[s, s + n) 구간들을 이어 붙인 인덱스"""
    np = _np()
    lengths = np.asarray(lengths, dtype=np.int64)
    total = int(lengths.sum())
    if total == 0:
        return np.zeros(0, dtype=np.int64)
    offs = np.repeat(np.cumsum(lengths) - lengths, lengths)
    return np.repeat(np.asarray(starts, dtype=np.int64), lengths) + (np.arange(total) - offs)


def _seg_dist(p, a, b):
    np = _np()
    ab = b - a
    t = np.clip(((p - a) * ab).sum(1) / np.maximum((ab * ab).sum(1), 1e-300), 0.0, 1.0)
    return np.linalg.norm(p - (a + ab * t[:, None]), axis=1)


def _point_tri_dist(p, a, b, c):
    """점 p 에서 삼각형들 (a, b, c 각 (n, 3)) 까지 거리"""
    np = _np()
    n = np.cross(b - a, c - a)
    nn = (n * n).sum(1)
    good = nn > 1e-300
    out = np.minimum(np.minimum(_seg_dist(p, a, b), _seg_dist(p, b, c)), _seg_dist(p, c, a))
    if good.any():
        ag, bg, cg, ng, nng = a[good], b[good], c[good], n[good], nn[good]
        d = ((p - ag) * ng).sum(1) / nng
        q = p - ng * d[:, None]  # 평면에 내린 점
        inside = ((np.cross(bg - ag, q - ag) * ng).sum(1) >= 0) & \
                 ((np.cross(cg - bg, q - bg) * ng).sum(1) >= 0) & \
                 ((np.cross(ag - cg, q - cg) * ng).sum(1) >= 0)
        plane = np.abs(d) * np.sqrt(nng)
        gi = np.flatnonzero(good)
        out[gi[inside]] = plane[inside]
    return out


def plane_basis(normal, up):
    """(법선, 가로, 세로) 단위 벡터. up 이 법선과 나란하면 다른 축"""
    np = _np()
    n = _unit(np.asarray(normal, dtype=np.float64))
    u = np.asarray(up, dtype=np.float64)
    if abs(float(u @ n)) > 0.999:
        u = np.zeros(3)
        u[int(np.argmin(np.abs(n)))] = 1.0
    ver = _unit(u - n * float(u @ n))
    hor = _unit(np.cross(ver, n))
    return n, hor, ver


def _decimate(P, limit=MAX_OUTLINE):
    np = _np()
    if len(P) <= limit:
        return P
    return P[np.linspace(0, len(P), limit, endpoint=False).astype(np.int64)]


def _simplify_ring(P):
    """닫힌 고리에서 겹친 점, 한 직선 위 중간 점을 뺀다"""
    np = _np()
    if len(P) < 3:
        return P
    nxt = np.roll(P, -1, axis=0)
    P = P[np.linalg.norm(nxt - P, axis=1) > 1e-12 * (1.0 + float(np.abs(P).max()))]
    if len(P) < 3:
        return P
    prev, nxt = np.roll(P, 1, axis=0), np.roll(P, -1, axis=0)
    e1, e2 = P - prev, nxt - P
    corner = np.linalg.norm(np.cross(e1, e2), axis=1) > 1e-6 * np.maximum(
        np.linalg.norm(e1, axis=1) * np.linalg.norm(e2, axis=1), 1e-300)
    return P[corner] if corner.sum() >= 3 else P


# -- 메시 데이터 (한 번 만들어 캐시) ---------------------------------------------------------------


class MeshData:
    """메시 하나의 월드 기하, 다각형 법선 / 면적 / 무게중심, 인접 (같은 위치 정점은 하나로)"""

    @classmethod
    def build(cls, points, counts, indices, M):
        np = _np()
        pts = np.asarray(points, dtype=np.float64).reshape(-1, 3)
        counts = np.asarray(counts, dtype=np.int64).reshape(-1)
        fvi = np.asarray(indices, dtype=np.int64).reshape(-1)
        if len(pts) == 0 or len(counts) == 0 or int(counts.sum()) != len(fvi) or \
                (len(fvi) and (int(fvi.min()) < 0 or int(fvi.max()) >= len(pts))):
            return None
        d = cls()
        d.sig = {"faces": int(len(counts)), "points": int(len(pts)),
                 "hash": hashlib.sha1(counts.astype(np.int64).tobytes() + fvi.astype(np.int64).tobytes()
                                      + pts.astype(np.float32).tobytes()).hexdigest()[:16]}
        world = _xf(M, pts)
        vgood = np.isfinite(world).all(axis=1)
        if not vgood.any():
            return None
        lo, hi = world[vgood].min(axis=0), world[vgood].max(axis=0)
        world[~vgood] = lo
        F, L = len(counts), len(fvi)
        base = np.cumsum(counts) - counts
        face_of_pos = np.repeat(np.arange(F), counts)
        ok = counts >= 3
        if not vgood.all():
            ok &= np.bincount(face_of_pos[~vgood[fvi]], minlength=F) == 0
        diag = float(np.linalg.norm(hi - lo))
        d.tol = PLANE_TOL_RATIO * max(diag, 1e-300)
        d.world, d.counts, d.fvi, d.base, d.F, d.ok = world, counts, fvi, base, F, ok

        # 부채꼴 삼각형
        c3 = np.where(ok, counts - 2, 0)
        tf = np.repeat(np.arange(F), c3)
        k = np.arange(len(tf)) - np.repeat(np.cumsum(c3) - c3, c3)
        d.tri = np.stack([fvi[base[tf]], fvi[base[tf] + k + 1], fvi[base[tf] + k + 2]], axis=1)
        d.tri_face = tf
        A, B, C = world[d.tri[:, 0]], world[d.tri[:, 1]], world[d.tri[:, 2]]
        cr = np.cross(B - A, C - A)
        vec = np.stack([np.bincount(tf, weights=cr[:, i], minlength=F) for i in range(3)], axis=1)
        length = np.linalg.norm(vec, axis=1)
        d.area = length / 2.0
        d.fn = vec / np.maximum(length, 1e-300)[:, None]
        w = (cr * d.fn[tf]).sum(1)
        tc = (A + B + C) / 3.0
        sw = np.bincount(tf, weights=w, minlength=F)
        cen = np.stack([np.bincount(tf, weights=w * tc[:, i], minlength=F) for i in range(3)], axis=1)
        good = np.abs(sw) > 1e-300
        cen[good] /= sw[good][:, None]
        bad = np.flatnonzero(~good)
        if bad.size:  # 면적 0: 정점 평균
            pos = _ranges(base[bad], counts[bad])
            own = np.repeat(np.arange(len(bad)), counts[bad])
            cen[bad] = np.stack([np.bincount(own, weights=world[fvi[pos], i], minlength=len(bad))
                                 for i in range(3)], axis=1) / np.maximum(counts[bad], 1)[:, None]
        d.cen = cen

        # 다음 정점 (각 다각형을 닫는다), 가장 긴 변 -> 퇴화 면 (두께 <= 거리 허용: 법선을 못 믿음)
        nxt = np.arange(1, L + 1)
        has = counts > 0
        nxt[(base + counts - 1)[has]] = base[has]
        seg = np.linalg.norm(world[fvi[nxt]] - world[fvi], axis=1)
        emax = np.zeros(F)
        np.maximum.at(emax, face_of_pos, seg)
        d.deg = ok & (2.0 * d.area <= d.tol * np.maximum(emax, 1e-300))

        # 같은 위치 정점은 하나로 (분리 정점 메시도 이어지게)
        step = max(diag * WELD_RATIO, 1e-300)
        q = np.rint((world - lo) / step).astype(np.int64)
        _u, first, wid = np.unique(q, axis=0, return_index=True, return_inverse=True)
        wid = wid.reshape(-1)
        if not vgood.all():
            wid = np.where(vgood, wid, -1 - np.arange(len(wid)))
        d.wpos = world[first]
        ea, eb = wid[fvi], wid[fvi[nxt]]
        valid = (ea != eb) & ok[face_of_pos] & (ea >= 0) & (eb >= 0)
        d.ea, d.eb, d.valid, d.face_of_pos = ea, eb, valid, face_of_pos

        # 변을 함께 쓰는 다각형 (twin), 인접 목록 (CSR)
        vp = np.flatnonzero(valid)
        nw = int(len(first)) + 1
        key = np.minimum(ea[vp], eb[vp]) * nw + np.maximum(ea[vp], eb[vp])
        o = np.argsort(key, kind="stable")
        sp, sk = vp[o], key[o]
        same = sk[1:] == sk[:-1]
        p1, p2 = sp[:-1][same], sp[1:][same]
        f1, f2 = face_of_pos[p1], face_of_pos[p2]
        keep = f1 != f2
        p1, p2, f1, f2 = p1[keep], p2[keep], f1[keep], f2[keep]
        d.twin = np.full(L, -1, dtype=np.int64)
        d.twin[p1], d.twin[p2] = f2, f1
        src, dst = np.concatenate([f1, f2]), np.concatenate([f2, f1])
        o = np.argsort(src, kind="stable")
        d.adj = dst[o]
        d.indptr = np.concatenate([[0], np.cumsum(np.bincount(src, minlength=F))])
        return d

    def nearest_face(self, p, toward=None):
        """맞힌 점에서 가장 가까운 쓸 수 있는 다각형. 거의 같은 거리면 카메라를 보는 것, 퇴화 아닌 것"""
        np = _np()
        best_f, best_d = None, math.inf
        for s in range(0, len(self.tri), TRI_CHUNK):
            t = self.tri[s:s + TRI_CHUNK]
            a, b, c = self.world[t[:, 0]], self.world[t[:, 1]], self.world[t[:, 2]]
            dist = _point_tri_dist(p, a, b, c)
            dmin = float(dist.min()) if len(dist) else math.inf
            if dmin > best_d + self.tol:
                continue
            near = np.flatnonzero(dist <= min(dmin, best_d) + self.tol)
            faces = self.tri_face[s + near]
            score = dist[near] + np.where(self.deg[faces], self.tol, 0.0)
            if toward is not None:
                facing = np.cross(b[near] - a[near], c[near] - a[near]) @ toward > 0
                score = score + np.where(facing, 0.0, self.tol)
            i = int(np.argmin(score))
            if float(dist[near][i]) <= best_d + self.tol:
                best_f, best_d = int(faces[i]), min(best_d, float(dist[near][i]))
        return best_f

    def _plane_dist(self, faces, c, n):
        np = _np()
        pos = _ranges(self.base[faces], self.counts[faces])
        own = np.repeat(np.arange(len(faces)), self.counts[faces])
        dist = np.abs((self.world[self.fvi[pos]] - c) @ n)
        out = np.zeros(len(faces))
        np.maximum.at(out, own, dist)
        return out

    def region(self, seed):
        """seed 의 평면 영역 (다각형 번호 배열)"""
        np = _np()
        n0, c0 = self.fn[seed], self.cen[seed]
        cos = math.cos(math.radians(ANGLE_DEG))
        cand = self.ok & ~self.deg & (np.abs(self.fn @ n0) >= cos) & (np.abs((self.cen - c0) @ n0) <= self.tol)
        di = np.flatnonzero(self.ok & self.deg)
        if di.size:
            cand[di] = self._plane_dist(di, c0, n0) <= self.tol
        cand[seed] = True
        seen = np.zeros(self.F, dtype=bool)
        seen[seed] = True
        frontier = np.array([seed])
        while frontier.size:
            nb = self.adj[_ranges(self.indptr[frontier], self.indptr[frontier + 1] - self.indptr[frontier])]
            nb = np.unique(nb[cand[nb] & ~seen[nb]])
            seen[nb] = True
            frontier = nb
        return np.flatnonzero(seen)

    def face_vertices(self, faces):
        """다각형들의 정점 (월드, 중복 포함)"""
        return self.world[self.fvi[_ranges(self.base[faces], self.counts[faces])]]

    def neighbours(self, seed, rings: int):
        """seed 에서 변으로 rings 겹까지 이웃 (seed 포함)"""
        np = _np()
        seen = np.zeros(self.F, dtype=bool)
        seen[seed] = True
        frontier = np.array([seed])
        for _ in range(rings):
            nb = self.adj[_ranges(self.indptr[frontier], self.indptr[frontier + 1] - self.indptr[frontier])]
            nb = np.unique(nb[self.ok[nb] & ~seen[nb]])
            if nb.size == 0:
                break
            seen[nb] = True
            frontier = nb
        return np.flatnonzero(seen)

    def outline(self, faces, sign):
        """영역의 가장 긴 경계 고리 (월드 점들). 없으면 빈 배열"""
        np = _np()
        inreg = np.zeros(self.F, dtype=bool)
        inreg[faces] = True
        pos = _ranges(self.base[faces], self.counts[faces])
        fs = np.repeat(sign, self.counts[faces])
        tw = self.twin[pos]
        bnd = self.valid[pos] & ((tw < 0) | ~inreg[np.maximum(tw, 0)])
        pos, fs = pos[bnd], fs[bnd]
        if pos.size == 0:
            return np.zeros((0, 3))
        a, b = self.ea[pos], self.eb[pos]
        a, b = np.where(fs < 0, b, a), np.where(fs < 0, a, b)
        nxt = {}
        for x, y in zip(a.tolist(), b.tolist()):
            nxt.setdefault(x, y)
        best, best_len, used = None, -1.0, set()
        for start in nxt:
            if start in used:
                continue
            loop, v = [], start
            while v in nxt and v not in used:
                used.add(v)
                loop.append(v)
                v = nxt[v]
            if len(loop) >= 3 and v == start:
                P = self.wpos[loop]
                per = float(np.linalg.norm(P - np.roll(P, -1, axis=0), axis=1).sum())
                if per > best_len:
                    best, best_len = P, per
        return best if best is not None else np.zeros((0, 3))


def _fit_cylinder(data, faces):
    """다각형들에 원통을 맞춘다: (축 위 한 점, 축 단위 방향, 반지름) 또는 None.
    축 = 법선들이 가장 덜 퍼진 방향 (원통 옆면 법선은 모두 축에 수직), 단면 원 = 정점을 축에 수직인 평면에 투영해 맞춤"""
    np = _np()
    n = data.fn[faces] * np.sqrt(np.maximum(data.area[faces], 0.0))[:, None]
    w, v = np.linalg.eigh(n.T @ n)
    if w[2] <= 0 or w[1] < w[2] * 1e-3:  # 법선이 한 방향뿐 (평면) -> 원통 아님
        return None
    axis = v[:, 0]
    _n, e1, e2 = plane_basis(axis, [0.0, 0.0, 1.0])
    P = data.face_vertices(faces)
    x, y = P @ e1, P @ e2
    A = np.stack([x, y, np.ones_like(x)], axis=1)
    sol, *_ = np.linalg.lstsq(A, -(x * x + y * y), rcond=None)
    cx, cy = -sol[0] / 2.0, -sol[1] / 2.0
    r2 = cx * cx + cy * cy - sol[2]
    if not r2 > 0:
        return None
    point = e1 * cx + e2 * cy  # 축 위 한 점 (축 방향 성분 0)
    return point, axis, float(math.sqrt(r2))


def _axis_dist(P, point, axis):
    np = _np()
    d = P - point
    return np.linalg.norm(d - np.outer(d @ axis, axis), axis=1)


def cylinder_region(data, seed):
    """seed 가 원통 옆면이면 그 옆면 전체 (다각형 번호들), 축 위 한 점, 축 방향, 반지름. 아니면 None.
    이웃 몇 겹으로 원통을 맞추고, 법선이 축에 수직이고 모든 정점이 반지름 위인 다각형만 변으로 이어 넓힌다.
    넓힌 뒤 다시 맞춰 한 번 더 넓힌다"""
    np = _np()
    near = data.neighbours(seed, CYL_SEED_RINGS)
    near = near[~data.deg[near]]
    # 처음 맞출 때는 시작 다각형과 완만하게 이어지는 이웃만 (꺾인 뚜껑, 옆 평면은 빼야 축이 바로 선다)
    near = near[np.abs(data.fn[near] @ data.fn[seed]) >= math.cos(math.radians(CYL_SEED_MAX_DEG))]
    if len(near) < CYL_MIN_FACES:
        return None
    fit = _fit_cylinder(data, near)
    if fit is None:
        return None
    sin_tol = math.sin(math.radians(CYL_AXIS_DEG))
    faces = None
    for _round in range(2):
        point, axis, r = fit
        tol = max(data.tol * 10.0, r * CYL_TOL_RATIO)
        radial = data.cen[seed] - point
        radial -= axis * float(radial @ axis)
        side = 1.0 if float(data.fn[seed] @ radial) >= 0 else -1.0  # 바깥 (기둥) / 안쪽 (구멍)

        def fits(cand):
            ok = data.ok[cand] & ~data.deg[cand] & (np.abs(data.fn[cand] @ axis) <= sin_tol)
            idx = np.flatnonzero(ok)
            if idx.size:
                c = cand[idx]
                rad = data.cen[c] - point
                rad -= np.outer(rad @ axis, axis)
                ok[idx] &= ((data.fn[c] * rad).sum(1) * side) > 0
                idx = np.flatnonzero(ok)
            if idx.size:  # 모든 정점이 반지름 위
                c = cand[idx]
                pos = _ranges(data.base[c], data.counts[c])
                own = np.repeat(np.arange(len(c)), data.counts[c])
                err = np.abs(_axis_dist(data.world[data.fvi[pos]], point, axis) - r)
                worst = np.zeros(len(c))
                np.maximum.at(worst, own, err)
                ok[idx] &= worst <= tol
            return ok

        if not fits(np.array([seed]))[0]:
            return None
        seen = np.zeros(data.F, dtype=bool)
        seen[seed] = True
        frontier = np.array([seed])
        while frontier.size:
            nb = data.adj[_ranges(data.indptr[frontier], data.indptr[frontier + 1] - data.indptr[frontier])]
            nb = np.unique(nb[~seen[nb]])
            nb = nb[fits(nb)] if nb.size else nb
            seen[nb] = True
            frontier = nb
        faces = np.flatnonzero(seen)
        if len(faces) < CYL_MIN_FACES:
            return None
        refit = _fit_cylinder(data, faces)
        if refit is None:
            break
        fit = refit
    point, axis, r = fit
    return faces, point, axis, r


def _cylinder_face(data, seed, faces, point, axis, r, hit, tw) -> dict:
    """원통 옆면 결과. 중점 = 축 위, 옆면 높이의 가운데 (원통 안쪽)"""
    np = _np()
    P = data.face_vertices(faces)
    t = (P - point) @ axis
    t0, t1 = float(t.min()), float(t.max())
    a0, a1 = point + axis * t0, point + axis * t1
    center = (a0 + a1) / 2.0
    radial = hit - point
    radial -= axis * float(radial @ axis)
    n = _unit(radial)  # 맞힌 쪽 바깥 방향
    if n is None:
        n = data.fn[seed]
    if tw is not None and float(n @ tw) < 0:
        n = -n
    # 감싸는 각: 정점 각도의 가장 큰 빈틈을 뺀 나머지
    _n, e1, e2 = plane_basis(axis, [0.0, 0.0, 1.0])
    ang = np.sort(np.degrees(np.arctan2((P - point) @ e2, (P - point) @ e1)) % 360.0)
    ang = np.unique(np.round(ang, 6))
    gaps = np.diff(np.concatenate([ang, [ang[0] + 360.0]])) if len(ang) else np.zeros(1)
    # 가장 큰 빈틈이 보통 간격 정도면 한 바퀴 (조각 사이 간격일 뿐)
    full = len(gaps) > 2 and gaps.max() <= 2.5 * float(np.median(gaps))
    arc = 360.0 if full else float(360.0 - gaps.max())
    sign = np.ones(len(faces))
    ring = _decimate(_simplify_ring(data.outline(faces, sign)))
    return {"kind": "cylinder", "face_key": int(faces.min()), "seed": int(seed), "count": int(len(faces)),
            "center": center, "normal": n, "area": float(data.area[faces].sum()),
            "size": [2.0 * r, t1 - t0], "outline": ring, "axis": axis, "radius": r,
            "length": t1 - t0, "arc_deg": arc, "axis_start": a0, "axis_end": a1}


def compute_face(data, M, hit, toward=None, up=(0.0, 1.0, 0.0), seed=None):
    """맞힌 점의 면. data 가 None 이면 point. seed 를 주면 가장 가까운 다각형을 찾지 않고 그 다각형에서 묶는다
    (다시 찾기). 반환 dict 는 아래 '결과' 형식 (prim / mesh_sig 는 호출 쪽이 채운다)"""
    np = _np()
    p = np.asarray(hit, dtype=np.float64)
    tw = _unit(np.asarray(toward, dtype=np.float64)) if toward is not None else None
    out = {"kind": "point", "face_key": None, "seed": None, "count": 0, "center": p, "normal": tw,
           "area": 0.0, "size": [0.0, 0.0], "outline": np.zeros((0, 3))}
    if data is not None:
        if seed is None or not (0 <= int(seed) < data.F) or not data.ok[int(seed)]:
            seed = data.nearest_face(p, tw)
        if seed is not None:
            seed = int(seed)
            faces = data.region(seed) if not data.deg[seed] else np.array([seed])
            cyl = cylinder_region(data, seed) if len(faces) == 1 and CYLINDER else None
            if cyl is not None:
                out.update(_cylinder_face(data, seed, *cyl, p, tw))
                faces = None
        if seed is not None and faces is not None:
            n0 = data.fn[seed]
            sign = np.where(data.fn[faces] @ n0 >= 0.0, 1.0, -1.0)
            area = data.area[faces]
            total = float(area.sum())
            center = (data.cen[faces] * area[:, None]).sum(0) / total if total > 0 else data.cen[seed]
            n = _unit((data.fn[faces] * (area * sign)[:, None]).sum(0))
            if n is None:
                n = n0
            if tw is not None and float(n @ tw) < 0:
                n, sign = -n, -sign
            ring = data.outline(faces, sign)
            ring = _decimate(_simplify_ring(ring))
            _n, hor, ver = plane_basis(n, up)
            if len(ring):
                rel = ring - center
                size = [float(np.ptp(rel @ hor)), float(np.ptp(rel @ ver))]
            else:
                size = [0.0, 0.0]
            out.update(kind="planar" if len(faces) > 1 else "polygon", face_key=int(faces.min()),
                       seed=int(seed), count=int(len(faces)), center=center, normal=n, area=total,
                       size=size, outline=ring)
    out.setdefault("axis_start", None)
    out.setdefault("axis_end", None)
    if out["normal"] is None:
        out["normal"] = np.array([0.0, 0.0, 1.0])
    # 지역 좌표 (물체를 옮겨도 다시 찾을 수 있게)
    Minv = np.linalg.inv(M)
    out["local_hit"] = _xf(Minv, p[None])[0]
    out["local"] = {"center": _xf(Minv, np.asarray(out["center"])[None])[0],
                    "normal": _unit(np.asarray(out["normal"]) @ M[:3, :3].T)}
    return out


def to_json(face) -> dict:
    """numpy 를 목록으로 (JSON 으로 보낼 수 있게)"""
    def lst(v):
        return [float(c) for c in v] if v is not None else None

    out = dict(face)
    for k in ("center", "normal", "local_hit", "axis", "axis_start", "axis_end"):
        if k in out:
            out[k] = lst(out.get(k))
    for k in ("radius", "length", "arc_deg"):
        if k in out:
            out[k] = float(out[k])
    out["outline"] = [lst(p) for p in out.get("outline", [])]
    out["local"] = {k: lst(v) for k, v in out.get("local", {}).items()}
    return out


# -- Kit: 뷰포트 층 -----------------------------------------------------------------------------


def _xyz(c) -> str:
    d = COORD_DECIMALS
    return f"({c[0]:.{d}f}, {c[1]:.{d}f}, {c[2]:.{d}f})"


def _later(fn) -> None:
    def run():
        try:
            fn()
        except Exception as e:
            print(f"{TAG} deferred call failed: {type(e).__name__}: {e}")

    asyncio.get_event_loop().call_soon(run)


def _clip_frame(ui):
    """뷰포트 밖으로 나간 부분을 잘라내는 Frame"""
    try:
        return ui.Frame(horizontal_clipping=True, vertical_clipping=True)
    except TypeError:
        frame = ui.Frame()
        frame.horizontal_clipping = True
        frame.vertical_clipping = True
        return frame


def _gestures():
    from omni.ui import scene as sc

    def payload_mouse(g):
        try:
            return tuple(float(c) for c in g.sender.gesture_payload.mouse[:2])
        except Exception:
            return None

    class Press(sc.DragGesture):
        """누른 자리 (누르는 순간 시작하면 그때, 아니면 움직이기 시작한 때)"""

        def __init__(self, fn):
            super().__init__()
            self._fn = fn
            try:
                self.check_mouse_moved = False
            except Exception:
                pass

        def on_began(self, *_a):
            self._fn(payload_mouse(self))

        @property
        def name(self):
            return f"{NAME}.press"

        @property
        def priority(self):
            return CLICK_PRIORITY

    class Click(sc.ClickGesture):
        def __init__(self, fn):
            super().__init__()
            self._fn = fn

        def on_ended(self, *_a):
            if self.state != sc.GestureState.CANCELED:
                self._fn(payload_mouse(self))

        @property
        def name(self):
            return f"{NAME}.click"

        @property
        def priority(self):
            return CLICK_PRIORITY

    return Press, Click


class _View:
    """뷰포트 하나의 층: 클릭 받는 화면 + 결과 표시"""

    def __init__(self, owner, api, frame):
        import omni.ui as ui
        from omni.ui import scene as sc
        self.owner, self.api, self.frame, self.ui, self.sc = owner, api, frame, ui, sc
        self.id = str(getattr(api, "id", "") or id(api))
        with frame:
            self._clip = _clip_frame(ui)
            with self._clip:
                self._scene_view = sc.SceneView()
        with self._scene_view.scene:
            self.mark_root = sc.Transform()
            self.pick_root = sc.Transform()
        try:
            api.add_scene_view(self._scene_view)
        except Exception as e:
            print(f"{TAG} add_scene_view failed: {type(e).__name__}: {e}")
        self._press = None
        self._screen = None
        self._token = None

    def arm(self, on: bool) -> None:
        """클릭 받기 켜기 / 끄기. 켜 둔 동안 Kit 클릭 선택을 잠근다"""
        if on and self._screen is None:
            Press, Click = _gestures()
            with self.pick_root:
                self._screen = self.sc.Screen(gesture=[Press(self._pressed), Click(self._clicked)])
            try:
                from omni.kit.viewport.utility import disable_selection
                self._token = disable_selection(self.api)
            except Exception as e:
                print(f"{TAG} Kit selection not locked: {type(e).__name__}: {e}")
        elif not on and self._screen is not None:
            self._screen = None
            self.pick_root.clear()
            self._token = None

    def _pressed(self, ndc) -> None:
        self._press = ndc

    def _clicked(self, ndc) -> None:
        pressed, self._press = self._press, None
        if ndc is None:
            return
        if pressed is not None and max(abs(ndc[0] - pressed[0]), abs(ndc[1] - pressed[1])) > CLICK_SLOP_NDC:
            return  # 끌었다 뗌 (카메라 드래그)
        _later(lambda: self.owner._pick(self, ndc))

    def show(self, face) -> None:
        """결과 표시: 외곽선, 중심 점, 글자 (이름 + 중점). 색, 크기는 surface_constant"""
        sc, ui = self.sc, self.ui
        self.mark_root.clear()
        if face is None:
            return
        with self.mark_root:
            ring = face["outline"]
            line_color = ui.color(*OUTLINE_COLOR)
            for i in range(len(ring)):
                sc.Line([float(c) for c in ring[i]], [float(c) for c in ring[(i + 1) % len(ring)]],
                        color=line_color, thickness=OUTLINE_PX)
            if face.get("axis_start") is not None and face.get("axis_end") is not None:  # 원통: 축 선분
                sc.Line([float(v) for v in face["axis_start"]], [float(v) for v in face["axis_end"]],
                        color=ui.color(*AXIS_COLOR), thickness=AXIS_PX)
            c = [float(v) for v in face["center"]]
            sc.Points([c], colors=[list(CENTER_COLOR)], sizes=[CENTER_PX])
            text = Surface._text(face) if "rel_center" in face else _xyz(c)
            with sc.Transform(transform=sc.Matrix44.get_translation_matrix(*c)):
                with sc.Transform(scale_to=sc.Space.SCREEN):
                    with sc.Transform(look_at=sc.Transform.LookAt.CAMERA):
                        with sc.Transform(transform=sc.Matrix44.get_translation_matrix(*LABEL_OFFSET, 0)):
                            if LABEL_BG_COLOR[3] > 0:
                                w = len(text) * LABEL_PX * LABEL_CHAR_EM + 2 * LABEL_PAD_PX
                                h = LABEL_PX * 1.5 + 2 * LABEL_PAD_PX
                                with sc.Transform(transform=sc.Matrix44.get_translation_matrix(
                                        w / 2 - LABEL_PAD_PX, -h / 2 + LABEL_PAD_PX, -1)):
                                    sc.Rectangle(w, h, color=ui.color(*LABEL_BG_COLOR))
                            sc.Label(text, color=ui.color(*LABEL_COLOR), size=LABEL_PX,
                                     alignment=ui.Alignment.LEFT_TOP)

    def destroy(self) -> None:
        self.arm(False)
        self.mark_root.clear()
        try:
            self.api.remove_scene_view(self._scene_view)
        except Exception:
            pass
        for item in (self._scene_view, self._clip):
            try:
                item.destroy()
            except Exception:
                pass
        self.api = self.frame = None


# -- Kit: 기능 -----------------------------------------------------------------------------------


class Surface:
    """표면 중점 찍기. on(vph) 로 켜고 off() 로 끈다"""

    def __init__(self):
        self._views = {}
        self._on = False
        self._cache = {}        # (prim 경로, 시간) -> MeshData (넣은 순서 = 오래된 순)
        self._notice = None
        self._notice_stage = None
        self._bus_type = None
        self._vph = None        # bind 로 받은 뷰포트 (on() 을 인자 없이 부르면 이것)
        self.last = None        # 마지막 결과 (JSON 형식)
        self._saved = []        # 선택했던 면 [{"id", 결과...}] (오래된 순)
        self._next = 1          # 다음 id 번호
        self._selected = None   # 지금 표시 중인 저장 id
        self._listeners = []

    # 켜기 / 끄기 ----------------------------------------------------------------------------

    def bind(self, vph) -> bool:
        """쓸 뷰포트 (호스트의 vph: viewport_api, ui_zstack) 를 기억한다. 켜지는 않는다"""
        try:
            api, frame = vph.viewport_api, vph.ui_zstack
        except Exception as e:
            print(f"{TAG} bind: vph has no viewport_api / ui_zstack: {type(e).__name__}: {e}")
            return False
        if api is None or frame is None:
            print(f"{TAG} bind: viewport_api or ui_zstack is None")
            return False
        self._vph = vph
        print(f"{TAG} bound viewport {getattr(api, 'id', '?')}")
        return True

    def on(self, vph=None) -> bool:
        """그 뷰포트에서 클릭으로 면 중점 찍기를 켠다. vph 가 없으면 bind 로 받은 것,
        그것도 없으면 Kit 활성 뷰포트 창 (hytwin 뷰포트가 아닐 수 있다)"""
        if vph is None:
            vph = self._vph
            if vph is None:
                print(f"{TAG} on: no bound viewport (SurfaceService.bind(vph)), trying the Kit active viewport")
        try:
            api, frame = self._target(vph)
        except Exception as e:
            print(f"{TAG} on: no viewport: {type(e).__name__}: {e}")
            return False
        vid = str(getattr(api, "id", "") or id(api))
        view = self._views.get(vid)
        if view is not None and (view.api is not api or view.frame is not frame):
            view.destroy()
            view = None
        if view is None:
            view = self._views[vid] = _View(self, api, frame)
        view.arm(True)
        if not self._on:
            self._on = True
            self._orbit_click(False)
        print(f"{TAG} on (viewport {vid})")
        return True

    def off(self) -> bool:
        """끈다. 표시를 지우고 orbit 클릭, Kit 선택을 돌려준다"""
        for view in list(self._views.values()):
            view.destroy()
        self._views = {}
        if self._on:
            self._on = False
            self._orbit_click(True)
        self._revoke()
        self._cache = {}
        if self._selected is not None:  # 표시는 지웠다. 저장 목록은 그대로
            self._selected = None
            self._notify("select", None)
        print(f"{TAG} off")
        return True

    def is_on(self) -> bool:
        return self._on

    @staticmethod
    def _target(vph):
        if vph is not None:
            return vph.viewport_api, vph.ui_zstack
        from omni.kit.viewport.utility import get_active_viewport_window
        win = get_active_viewport_window()
        return win.viewport_api, win.get_frame(f"{NAME}.layer")

    def _orbit_click(self, enable: bool) -> None:
        """orbit 클릭만 끄기 / 돌려주기 (드래그는 그대로)"""
        try:
            import carb.events
            import omni.kit.app
            if self._bus_type is None:
                self._bus_type = carb.events.type_from_string(ORBIT_CLICK_EVENT)
            omni.kit.app.get_app().get_message_bus_event_stream().push(
                self._bus_type, payload={"click_enable": bool(enable), "feature": ORBIT_FEATURE})
        except Exception as e:
            print(f"{TAG} could not tell the orbit (click_enable={enable}): {type(e).__name__}: {e}")

    # 클릭 -> 쿼리 -> 면 -------------------------------------------------------------------------

    def _pick(self, view, ndc) -> None:
        api = view.api
        if api is None or not self._on:
            return
        try:
            pixel, inside = api.map_ndc_to_texture_pixel((float(ndc[0]), float(ndc[1])))
        except Exception as e:
            print(f"{TAG} cannot map the click: {type(e).__name__}: {e}")
            return
        if not inside:
            return
        loop = asyncio.get_event_loop()
        state = {"done": False}

        def answer(*args):
            def run():
                if state["done"]:
                    return
                state["done"] = True
                self._answered(view, args)
            try:
                loop.call_soon_threadsafe(run)
            except RuntimeError:
                pass

        try:
            try:
                api.request_query((int(pixel[0]), int(pixel[1])), answer, query_name=f"{NAME}.pick")
            except TypeError:
                api.request_query((int(pixel[0]), int(pixel[1])), answer)
        except Exception as e:
            print(f"{TAG} viewport query failed: {type(e).__name__}: {e}")
            return
        loop.call_later(PICK_TIMEOUT_S, lambda: answer() if not state["done"] else None)

    def _answered(self, view, args) -> None:
        if not args or not args[0]:
            self._show(None)
            self._selected = None
            self._notify("select", None)
            print(f"{TAG} empty space" if args else f"{TAG} no answer from the viewport")
            return
        path, hit = str(args[0]), [float(c) for c in args[1]]
        try:
            face = self.compute(path, hit, self._camera(view.api))
        except Exception as e:
            print(f"{TAG} face failed: {type(e).__name__}: {e}")
            return
        rec = self._remember(face)
        self._selected = rec["id"]
        self._show(dict(rec))
        self._print(rec)
        self._notify("select", rec["id"])

    @staticmethod
    def _text(rec) -> str:
        """표기: 이름 (있으면) + 중점 (prim 위치 기준, 월드 축)"""
        xyz = _xyz(rec["rel_center"])
        return f"{rec['label']}  {xyz}" if rec.get("label") else xyz

    def _print(self, rec) -> None:
        print(f"{TAG} {self._text(rec)}")

    # 저장한 면 -------------------------------------------------------------------------------

    @staticmethod
    def _same(a, b) -> bool:
        """같은 면인가: 같은 prim, 같은 메시 (서명), 같은 face_key. 메시가 아니면 맞힌 점이 같을 때"""
        if a["prim"] != b["prim"] or a["kind"] != b["kind"]:
            return False
        if a["face_key"] is None:
            return a["local_hit"] == b["local_hit"]
        return a["face_key"] == b["face_key"] and (a.get("mesh_sig") or {}).get("hash") == \
            (b.get("mesh_sig") or {}).get("hash")

    def _remember(self, face) -> dict:
        """선택한 면을 저장 목록에. 이미 있는 면이면 그 기록을 새 결과로 고친다"""
        for rec in self._saved:
            if self._same(rec, face):
                rec.update(face)
                return rec
        rec = dict(face)
        rec["id"] = str(self._next)  # 안쪽 id (보이지 않는다). 이름은 label (처음엔 빈칸)
        rec["label"] = ""
        self._next += 1
        self._saved.append(rec)
        self._notify("add", rec["id"])
        return rec

    def saved(self) -> list:
        """저장한 면 목록 (사본, 오래된 순): id, label, kind, prim, center (prim 위치 기준, 월드 축)"""
        return [{"id": r["id"], "label": r["label"], "kind": r["kind"], "prim": r["prim"],
                 "center": list(r["rel_center"])} for r in self._saved]

    def set_label(self, face_id, label) -> bool:
        """저장한 면의 이름 (key 처럼). 다시 선택하면 이름과 중점이 같이 나온다"""
        rec = next((r for r in self._saved if r["id"] == face_id), None)
        if rec is None or not isinstance(label, str):
            return False
        rec["label"] = label.strip()
        if self._selected == face_id:
            self._show(dict(rec))
        self._notify("label", face_id)
        return True

    def selected(self):
        return self._selected

    def select(self, face_id) -> bool:
        """저장한 면을 다시 찾아 표시한다. None 이면 표시를 지운다. 못 찾으면 False"""
        if face_id is None:
            self._selected = None
            self._show(None)
            self._notify("select", None)
            return True
        rec = next((r for r in self._saved if r["id"] == face_id), None)
        if rec is None:
            print(f"{TAG} select: no saved face {face_id}")
            return False
        try:
            face = self.refind(rec)
        except Exception as e:
            print(f"{TAG} select {face_id} failed: {type(e).__name__}: {e}")
            face = None
        if face is None:
            print(f"{TAG} {rec.get('label') or '(이름 없음)'}: face not found (prim gone or geometry changed)")
            self._notify("missing", face_id)
            return False
        rec.update(face)  # 지금 자리 / 지금 메시 기준으로 (다음 다시 찾기가 빠른 길로). label 은 그대로
        self._ensure_views()
        self._selected = face_id
        self._show(dict(rec))
        self._print(rec)
        self._notify("select", face_id)
        return True

    def remove(self, face_id) -> bool:
        before = len(self._saved)
        self._saved = [r for r in self._saved if r["id"] != face_id]
        if len(self._saved) == before:
            return False
        if self._selected == face_id:
            self._selected = None
            self._show(None)
        self._notify("remove", face_id)
        return True

    def refind(self, rec):
        """저장한 면을 지금 장면에서 다시 찾는다 (결과 형식, 못 찾으면 None).
        메시가 그대로 (서명 같음) 면 seed 에서 다시 묶고 face_key 로 확인. 바뀌었으면 지역 좌표의 맞힌 점에서
        다시 찾고, 지역 중심 / 법선이 저장값과 맞는지 본다. 물체를 옮겼으면 지금 자리로"""
        import omni.usd
        from pxr import Usd, UsdGeom
        np = _np()
        stage = omni.usd.get_context().get_stage()
        prim = stage.GetPrimAtPath(rec["prim"]) if stage is not None else None
        if prim is None or not prim.IsValid():
            return None
        time = Usd.TimeCode.Default()
        M = matrix_np(UsdGeom.Xformable(prim).ComputeLocalToWorldTransform(time)) \
            if prim.IsA(UsdGeom.Xformable) else np.eye(4)
        hit = _xf(M, np.asarray(rec["local_hit"], dtype=np.float64)[None])[0]
        up = [0.0, 0.0, 1.0] if UsdGeom.GetStageUpAxis(stage) == UsdGeom.Tokens.z else [0.0, 1.0, 0.0]
        data = self._mesh_data(stage, prim, M, time) if prim.IsA(UsdGeom.Mesh) else None
        if (data is None) != (rec["face_key"] is None):
            return None
        same_mesh = data is not None and data.sig.get("hash") == (rec.get("mesh_sig") or {}).get("hash")
        face = compute_face(data, M, hit, None, up, seed=rec["seed"] if same_mesh else None)
        face = to_json(face)
        if data is not None:
            if same_mesh:
                if face["face_key"] != rec["face_key"]:
                    return None
            else:  # 메시가 바뀌었다: 지역 중심 / 법선으로 같은 면인지 본다
                tol = data.tol * REFIND_TOL_SCALE
                lc_old, lc_new = np.asarray(rec["local"]["center"]), np.asarray(face["local"]["center"])
                n_old, n_new = np.asarray(rec["local"]["normal"]), np.asarray(face["local"]["normal"])
                if float(np.linalg.norm(lc_old - lc_new)) > tol or abs(float(n_old @ n_new)) < math.cos(math.radians(REFIND_ANGLE_DEG)):
                    return None
            # 법선은 저장할 때 방향 (카메라 쪽) 에 맞춘다
            n_saved_world = _unit(np.asarray(rec["local"]["normal"]) @ np.linalg.inv(M[:3, :3]).T)
            if n_saved_world is not None and float(np.asarray(face["normal"]) @ n_saved_world) < 0:
                face["normal"] = [-c for c in face["normal"]]
        face.update(prim=rec["prim"], hit=[float(c) for c in hit], origin=[float(c) for c in M[3, :3]],
                    rel_center=[float(face["center"][i] - M[3, i]) for i in range(3)],
                    mesh_sig=dict(data.sig) if data is not None else None,
                    algo={"version": ALGO_VERSION, "angle_deg": ANGLE_DEG, "dist_tol": PLANE_TOL_RATIO})
        return face

    def _ensure_views(self) -> None:
        """표시할 뷰포트 층이 없으면 (켜지 않았어도) bind 받은 뷰포트에 만든다 (클릭은 받지 않음)"""
        if self._views or self._vph is None:
            return
        try:
            api, frame = self._target(self._vph)
        except Exception:
            return
        vid = str(getattr(api, "id", "") or id(api))
        self._views[vid] = _View(self, api, frame)

    # 알림 -------------------------------------------------------------------------------------

    def add_listener(self, fn) -> None:
        """바뀔 때마다 fn(reason, face_id). reason: add / select / label / remove / missing"""
        if fn not in self._listeners:
            self._listeners.append(fn)

    def remove_listener(self, fn) -> None:
        if fn in self._listeners:
            self._listeners.remove(fn)

    def _notify(self, reason: str, face_id=None) -> None:
        for fn in list(self._listeners):
            try:
                fn(reason, face_id)
            except Exception as e:
                print(f"{TAG} listener failed: {type(e).__name__}: {e}")

    def _show(self, face) -> None:
        self.last = face
        for view in self._views.values():
            view.show(face)

    @staticmethod
    def _camera(api):
        try:
            from pxr import Gf
            cam = Gf.Matrix4d(api.view).GetInverse().Transform(Gf.Vec3d(0.0, 0.0, 0.0))
            return [float(cam[0]), float(cam[1]), float(cam[2])]
        except Exception:
            return None

    def compute(self, path: str, hit, camera=None) -> dict:
        """그 prim 의 맞힌 점의 면 (JSON 형식). 결과:
        prim, kind (planar / polygon / point), face_key, seed, count, center, normal, area, size, outline,
        origin (prim 의 월드 위치), rel_center (center - origin, 월드 축: 표기 / 저장에 쓰는 중점),
        hit, local_hit, local {center, normal}, mesh_sig {faces, points, hash}, algo {version, angle_deg, dist_tol}"""
        import omni.usd
        from pxr import Usd, UsdGeom
        np = _np()
        stage = omni.usd.get_context().get_stage()
        prim = stage.GetPrimAtPath(path) if stage is not None else None
        time = Usd.TimeCode.Default()
        if prim is None or not prim.IsValid():
            raise LookupError(f"no prim {path}")
        M = matrix_np(UsdGeom.Xformable(prim).ComputeLocalToWorldTransform(time)) \
            if prim.IsA(UsdGeom.Xformable) else np.eye(4)
        data = self._mesh_data(stage, prim, M, time) if prim.IsA(UsdGeom.Mesh) else None
        toward = (np.asarray(camera) - np.asarray(hit)) if camera is not None else None
        up = [0.0, 0.0, 1.0] if UsdGeom.GetStageUpAxis(stage) == UsdGeom.Tokens.z else [0.0, 1.0, 0.0]
        face = to_json(compute_face(data, M, hit, toward, up))
        face.update(prim=path, hit=[float(c) for c in hit], origin=[float(c) for c in M[3, :3]],
                    rel_center=[float(face["center"][i] - M[3, i]) for i in range(3)],
                    mesh_sig=dict(data.sig) if data is not None else None,
                    algo={"version": ALGO_VERSION, "angle_deg": ANGLE_DEG, "dist_tol": PLANE_TOL_RATIO})
        return face

    # 메시 데이터 캐시 -----------------------------------------------------------------------------

    def _mesh_data(self, stage, prim, M, time):
        from pxr import UsdGeom
        key = (str(prim.GetPath()), float(time.GetValue()) if not time.IsDefault() else None)
        self._watch(stage)
        data = self._cache.pop(key, None)
        if data is None:
            mesh = UsdGeom.Mesh(prim)
            pts = mesh.GetPointsAttr().Get(time)
            counts = mesh.GetFaceVertexCountsAttr().Get(time)
            fvi = mesh.GetFaceVertexIndicesAttr().Get(time)
            if pts is None or counts is None or fvi is None:
                return None
            data = MeshData.build(pts, counts, fvi, M)
            if data is None:
                return None
        self._cache[key] = data
        while len(self._cache) > CACHE_SIZE:
            self._cache.pop(next(iter(self._cache)))
        return data

    def _watch(self, stage) -> None:
        """prim 이 바뀌면 그 캐시를 버린다. 스테이지가 바뀌면 모두"""
        if self._notice is not None and self._notice_stage is stage:
            return
        self._revoke()
        self._cache = {}
        try:
            from pxr import Tf, Usd
            self._notice = Tf.Notice.Register(Usd.Notice.ObjectsChanged, self._changed, stage)
            self._notice_stage = stage
        except Exception as e:
            print(f"{TAG} cannot watch the stage: {type(e).__name__}: {e}")

    def _revoke(self) -> None:
        notice, self._notice, self._notice_stage = self._notice, None, None
        if notice is not None:
            try:
                notice.Revoke()
            except Exception:
                pass

    def _changed(self, notice, _stage) -> None:
        try:
            paths = [str(p.GetPrimPath()) for p in
                     list(notice.GetResyncedPaths()) + list(notice.GetChangedInfoOnlyPaths())]
        except Exception:
            return
        for key in list(self._cache):
            if any(key[0] == p or key[0].startswith(p.rstrip("/") + "/") for p in paths):
                self._cache.pop(key, None)

    def teardown(self) -> None:
        self.off()
        self._listeners = []


_ONE = None


def instance() -> Surface:
    global _ONE
    if _ONE is None:
        _ONE = Surface()
    return _ONE


def forget() -> None:
    global _ONE
    if _ONE is not None:
        _ONE.teardown()
        _ONE = None
