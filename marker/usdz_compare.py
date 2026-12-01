"""usdz 비교 도구 (Kit 밖, 단독 실행. Windows / Linux)

루트 경로 아래 하위 폴더들에 같은 이름으로 들어 있는 usdz 들이 서로 같은지 판단한다.
기준 폴더 (기본: 이름순 첫 폴더) 의 usdz 와 다른 폴더의 같은 이름 usdz 를 하나씩 비교한다.

필요한 것
    pip install usd-core          (pxr)
    numpy                          (있으면 큰 배열 비교가 빠르다. 없어도 된다)
    omniverse:// 경로를 직접 읽으려면 Omniverse Client 라이브러리 (import omni.client) 가 필요하다.
    없으면 그 폴더를 로컬로 내려받거나 (Omniverse Drive / Navigator 다운로드) 로컬 경로로 돌린다.

쓰는 법
    python usdz_compare.py <루트 경로> [--tol 1e-6] [--ref 기준폴더이름] [--log 결과.txt] [--max-lines 30]

    예) python usdz_compare.py omniverse://server/Projects/Release
        python usdz_compare.py "D:\\work\\Release" --tol 1e-5 --log result.txt

검증 항목 (로그의 [코드])
    A 패키지     A1 안의 파일 목록  A2 파일별 sha256  A3 첫 레이어
    B 스테이지   B4 upAxis / metersPerUnit / defaultPrim  B5 시간 정보  B6 레이어 메타데이터
    C 프림 구조  C7 프림 경로  C8 타입 / 스키마 / kind / active / instanceable  C9 자식 순서
    D 변환       D10 xformOpOrder 와 xformOp 값  D11 월드 변환 행렬
    E 지오메트리 E12 위상  E13 points (지역 / 월드)  E14 normals  E15 UV  E16 그 밖의 primvar
                 E17 extent / subdivisionScheme / doubleSided / orientation  E18 GeomSubset
    F 머티리얼   F19 연결된 머티리얼  F20 셰이더 id / 입력값  F21 셰이더 연결  F22 텍스처 경로
    G 그 밖      G23 그 밖의 속성 (값 / 시간 샘플)  G24 관계  G25 프림 / 속성 메타데이터
    H 요약       판정: 완전 동일 (바이트) / 값 동일 / 허용 오차 안에서 동일 / 다름
"""

import argparse
import hashlib
import io
import math
import os
import shutil
import sys
import tempfile
import zipfile

try:
    import numpy as _np
except Exception:  # numpy 없이도 돈다
    _np = None

from pxr import Sdf, Usd, UsdGeom, UsdShade

# -- 경로 (로컬 / omniverse://) ----------------------------------------------------------


def _remote(path: str) -> bool:
    head = path.split("://", 1)
    return len(head) == 2 and head[0].isalpha() and len(head[0]) > 1  # C:\ 같은 드라이브 문자는 로컬


def _client():
    try:
        import omni.client
        return omni.client
    except Exception:
        raise SystemExit(
            "omniverse:// 경로를 읽으려면 Omniverse Client 라이브러리 (import omni.client) 가 필요합니다.\n"
            "없으면 그 폴더를 로컬로 내려받아 로컬 경로로 실행하세요.")


def _join(base: str, name: str) -> str:
    if _remote(base):
        return base.rstrip("/") + "/" + name
    return os.path.join(base, name)


def list_dir(path: str):
    """(하위 폴더 이름들, 파일 이름들)"""
    if _remote(path):
        client = _client()
        result, entries = client.list(path)
        if result != client.Result.OK:
            raise SystemExit(f"폴더를 못 읽었습니다: {path} ({result})")
        folders, files = [], []
        for e in entries:
            name = e.relative_path.rstrip("/")
            (folders if e.flags & client.ItemFlags.CAN_HAVE_CHILDREN else files).append(name)
        return sorted(folders), sorted(files)
    if not os.path.isdir(path):
        raise SystemExit(f"폴더가 없습니다: {path}")
    names = sorted(os.listdir(path))
    return ([n for n in names if os.path.isdir(os.path.join(path, n))],
            [n for n in names if os.path.isfile(os.path.join(path, n))])


def read_bytes(path: str) -> bytes:
    if _remote(path):
        client = _client()
        result, _version, content = client.read_file(path)
        if result != client.Result.OK:
            raise RuntimeError(f"못 읽었습니다: {path} ({result})")
        return bytes(memoryview(content))
    with open(path, "rb") as f:
        return f.read()


# -- 값 비교 -----------------------------------------------------------------------------


def _numbers(v):
    """숫자 / 숫자 배열 / Gf 벡터, 행렬을 float 목록으로. 숫자가 아니면 None"""
    if v is None or isinstance(v, (str, bytes, bool)):
        return None
    if isinstance(v, (int, float)):
        return [float(v)]
    if _np is not None:
        try:
            arr = _np.asarray(v, dtype=float)
            if arr.dtype.kind == "f":
                return arr.reshape(-1)
        except Exception:
            pass
    try:
        out = []
        for x in v:
            sub = _numbers(x)
            if sub is None:
                return None
            out.extend(sub)
        return out
    except TypeError:
        return None


def _text(v) -> str:
    if isinstance(v, Sdf.AssetPath):
        return v.path  # 해석된 경로는 패키지 이름이 들어가 늘 다르다. 작성된 경로만 본다
    if isinstance(v, (list, tuple)) or type(v).__name__.endswith("Array"):
        try:
            return "[" + ", ".join(_text(x) for x in v) + "]"
        except TypeError:
            pass
    return str(v)


def compare_values(a, b, tol: float):
    """(상태, 설명). 상태: same / within / diff"""
    if a is None and b is None:
        return "same", ""
    if (a is None) != (b is None):
        return "diff", f"{_short(a)} vs {_short(b)}"
    na, nb = _numbers(a), _numbers(b)
    if na is not None and nb is not None:
        if len(na) != len(nb):
            return "diff", f"개수 {len(na)} vs {len(nb)}"
        if len(na) == 0:
            return "same", ""
        if _np is not None:
            x, y = _np.asarray(na, dtype=float), _np.asarray(nb, dtype=float)
            both_nan = _np.isnan(x) & _np.isnan(y)
            d = _np.where(both_nan, 0.0, _np.abs(x - y))
            d = _np.where(_np.isnan(d), _np.inf, d)
            worst, count = float(d.max()), int((d > 0).sum())
        else:
            worst, count = 0.0, 0
            for x, y in zip(na, nb):
                if math.isnan(x) and math.isnan(y):
                    continue
                dd = abs(x - y) if not (math.isnan(x) or math.isnan(y)) else math.inf
                if dd > 0:
                    count += 1
                    worst = max(worst, dd)
        if worst == 0:
            return "same", ""
        state = "within" if worst <= tol else "diff"
        return state, f"{count}/{len(na)} 값 다름, 최대 차이 {worst:.3g}"
    ta, tb = _text(a), _text(b)
    return ("same", "") if ta == tb else ("diff", f"{_short(ta)} vs {_short(tb)}")


def _short(v, n: int = 80) -> str:
    t = v if isinstance(v, str) else _text(v)
    return t if len(t) <= n else t[:n] + "…"


# -- 분류 (로그 코드) ----------------------------------------------------------------------

_E17 = {"extent", "subdivisionScheme", "doubleSided", "orientation"}
_E12 = {"faceVertexCounts", "faceVertexIndices", "holeIndices"}


def _code(prim, name: str) -> str:
    if name.startswith("xformOp") :
        return "D10"
    if name in _E12:
        return "E12"
    if name == "points":
        return "E13"
    if name in ("normals", "primvars:normals"):
        return "E14"
    if name.startswith("primvars:st") or name.startswith("primvars:uv") or name.startswith("primvars:UV"):
        return "E15"
    if name.startswith("primvars:"):
        return "E16"
    if name in _E17:
        return "E17"
    if prim.IsA(UsdShade.Shader) or prim.IsA(UsdShade.Material) or prim.IsA(UsdShade.NodeGraph):
        if name.startswith("info:"):
            return "F20"
        if name.startswith("inputs:") or name.startswith("outputs:"):
            return "F20"
    return "G23"


# -- 한 쌍 비교 -----------------------------------------------------------------------------


class Report:
    def __init__(self, tol: float, max_lines: int):
        self.tol = tol
        self.max_lines = max_lines
        self.lines = []
        self.counts = {"same": 0, "within": 0, "diff": 0}
        self.by_code = {}
        self._shown = {}

    def check(self, code: str, where: str, state: str, note: str = "") -> None:
        self.counts[state] += 1
        if state == "same":
            return
        c = self.by_code.setdefault(code, {"within": 0, "diff": 0})
        c[state] += 1
        shown = self._shown.get(code, 0)
        if shown < self.max_lines:
            self._shown[code] = shown + 1
            label = "다름" if state == "diff" else "허용 오차 안"
            self.lines.append(f"  [{code}] {where}  {label}  {note}")
        elif shown == self.max_lines:
            self._shown[code] = shown + 1
            self.lines.append(f"  [{code}] … (더 있음, --max-lines 로 늘릴 수 있다)")

    def note(self, code: str, where: str, text: str) -> None:
        """판정에 안 세는 참고 줄"""
        self.lines.append(f"  [{code}] {where}  참고  {text}")

    def value(self, code: str, where: str, a, b) -> None:
        state, note = compare_values(a, b, self.tol)
        self.check(code, where, state, note)


def compare_packages(a: bytes, b: bytes, rep: Report) -> bool:
    """A: 패키지. 바이트까지 완전히 같으면 True"""
    if a == b:
        return True
    za, zb = zipfile.ZipFile(io.BytesIO(a)), zipfile.ZipFile(io.BytesIO(b))
    na, nb = za.namelist(), zb.namelist()
    if set(na) != set(nb):
        only_a, only_b = sorted(set(na) - set(nb)), sorted(set(nb) - set(na))
        rep.check("A1", "파일 목록", "diff", f"기준에만 {only_a[:5]}, 대상에만 {only_b[:5]}")
    else:
        rep.check("A1", "파일 목록", "same")
    rep.check("A3", "첫 레이어", "same" if na[:1] == nb[:1] else "diff", f"{na[:1]} vs {nb[:1]}")
    for name in sorted(set(na) & set(nb)):
        ha = hashlib.sha256(za.read(name)).hexdigest()
        hb = hashlib.sha256(zb.read(name)).hexdigest()
        if ha == hb:
            rep.check("A2", name, "same")
        elif name.lower().endswith(_LAYER_EXT):
            # 레이어 파일은 다시 저장만 해도 바이트가 바뀐다. 값은 B~G 에서 비교하므로 참고만
            rep.note("A2", name, "레이어 바이트 다름 (값은 아래 항목에서 비교)")
        else:
            rep.check("A2", name, "diff", "내용 다름 (sha256)")  # 텍스처 등은 바이트가 곧 내용
    return False


_LAYER_EXT = (".usd", ".usda", ".usdc")


def _attr_value(attr):
    try:
        return attr.Get()
    except Exception:
        return None


def compare_stages(sa: Usd.Stage, sb: Usd.Stage, rep: Report) -> None:
    # B: 스테이지 메타데이터
    rep.value("B4", "upAxis", UsdGeom.GetStageUpAxis(sa), UsdGeom.GetStageUpAxis(sb))
    rep.value("B4", "metersPerUnit", UsdGeom.GetStageMetersPerUnit(sa), UsdGeom.GetStageMetersPerUnit(sb))
    rep.value("B4", "defaultPrim", str(sa.GetDefaultPrim().GetPath()) if sa.GetDefaultPrim() else "",
              str(sb.GetDefaultPrim().GetPath()) if sb.GetDefaultPrim() else "")
    for key, fa, fb in (("startTimeCode", sa.GetStartTimeCode, sb.GetStartTimeCode),
                        ("endTimeCode", sa.GetEndTimeCode, sb.GetEndTimeCode),
                        ("timeCodesPerSecond", sa.GetTimeCodesPerSecond, sb.GetTimeCodesPerSecond)):
        rep.value("B5", key, fa(), fb())
    rep.value("B6", "customLayerData", dict(sa.GetRootLayer().customLayerData),
              dict(sb.GetRootLayer().customLayerData))

    # C7: 프림 경로
    pa = {p.GetPath(): p for p in sa.TraverseAll()}
    pb = {p.GetPath(): p for p in sb.TraverseAll()}
    for path in sorted(set(pa) - set(pb)):
        rep.check("C7", str(path), "diff", "기준에만 있음")
    for path in sorted(set(pb) - set(pa)):
        rep.check("C7", str(path), "diff", "대상에만 있음")
    time = Usd.TimeCode.Default()
    for path in sorted(set(pa) & set(pb)):
        a, b = pa[path], pb[path]
        rep.check("C7", str(path), "same")
        where = str(path)
        # C8, C9
        rep.value("C8", f"{where} 타입", a.GetTypeName(), b.GetTypeName())
        rep.value("C8", f"{where} 스키마", list(a.GetAppliedSchemas()), list(b.GetAppliedSchemas()))
        rep.value("C8", f"{where} kind", Usd.ModelAPI(a).GetKind(), Usd.ModelAPI(b).GetKind())
        rep.value("C8", f"{where} active", a.IsActive(), b.IsActive())
        rep.value("C8", f"{where} instanceable", a.IsInstanceable(), b.IsInstanceable())
        rep.value("C9", f"{where} 자식 순서", [c.GetName() for c in a.GetAllChildren()],
                  [c.GetName() for c in b.GetAllChildren()])
        # D11: 월드 변환
        if a.IsA(UsdGeom.Xformable) and b.IsA(UsdGeom.Xformable):
            ma = UsdGeom.Xformable(a).ComputeLocalToWorldTransform(time)
            mb = UsdGeom.Xformable(b).ComputeLocalToWorldTransform(time)
            rep.value("D11", f"{where} 월드 행렬", ma, mb)
            # E13 월드 points
            if a.IsA(UsdGeom.PointBased) and b.IsA(UsdGeom.PointBased):
                pts_a = UsdGeom.PointBased(a).GetPointsAttr().Get(time)
                pts_b = UsdGeom.PointBased(b).GetPointsAttr().Get(time)
                if pts_a is not None and pts_b is not None and len(pts_a) == len(pts_b):
                    wa = [ma.Transform(p) for p in pts_a]
                    wb = [mb.Transform(p) for p in pts_b]
                    rep.value("E13", f"{where} 월드 points", wa, wb)
        # F19: 연결된 머티리얼
        if a.IsA(UsdGeom.Imageable) or a.IsA(UsdGeom.Subset):
            ba = UsdShade.MaterialBindingAPI(a).ComputeBoundMaterial()[0]
            bb = UsdShade.MaterialBindingAPI(b).ComputeBoundMaterial()[0]
            rep.value("F19", f"{where} 머티리얼", str(ba.GetPath()) if ba else "", str(bb.GetPath()) if bb else "")
        # E18: GeomSubset
        if a.IsA(UsdGeom.Subset):
            rep.value("E18", f"{where} indices", UsdGeom.Subset(a).GetIndicesAttr().Get(),
                      UsdGeom.Subset(b).GetIndicesAttr().Get())
        # G25: 프림 메타데이터 (타입, 스키마는 C8 에서 봤다)
        skip = {"typeName", "apiSchemas", "specifier", "kind", "active", "instanceable"}
        ma_, mb_ = a.GetAllAuthoredMetadata(), b.GetAllAuthoredMetadata()
        for key in sorted((set(ma_) | set(mb_)) - skip):
            rep.value("G25", f"{where} 메타 {key}", ma_.get(key), mb_.get(key))
        # 속성
        aa = {x.GetName(): x for x in a.GetAttributes()}
        ab = {x.GetName(): x for x in b.GetAttributes()}
        for name in sorted(set(aa) | set(ab)):
            code = _code(a, name)
            w = f"{where}.{name}"
            if name not in aa or name not in ab:
                rep.check(code, w, "diff", "기준에만 있음" if name in aa else "대상에만 있음")
                continue
            xa, xb = aa[name], ab[name]
            rep.value(code, f"{w} 타입", str(xa.GetTypeName()), str(xb.GetTypeName()))
            va, vb = _attr_value(xa), _attr_value(xb)
            if code == "F20" and isinstance(va, Sdf.AssetPath):
                code = "F22"
            rep.value(code, w, va, vb)
            ta, tb = xa.GetTimeSamples(), xb.GetTimeSamples()
            if ta or tb:
                rep.value(code, f"{w} 시간 샘플 시각", list(ta), list(tb))
                for t in sorted(set(ta) & set(tb)):
                    rep.value(code, f"{w} @{t}", xa.Get(t), xb.Get(t))
            if xa.HasAuthoredConnections() or xb.HasAuthoredConnections():
                rep.value("F21", f"{w} 연결", [str(p) for p in xa.GetConnections()],
                          [str(p) for p in xb.GetConnections()])
            meta_skip = {"default", "timeSamples", "typeName", "connectionPaths", "variability", "custom"}
            ma_, mb_ = xa.GetAllAuthoredMetadata(), xb.GetAllAuthoredMetadata()
            for key in sorted((set(ma_) | set(mb_)) - meta_skip):
                rep.value("G25", f"{w} 메타 {key}", ma_.get(key), mb_.get(key))
        # G24: 관계
        ra = {x.GetName(): x for x in a.GetRelationships()}
        rb = {x.GetName(): x for x in b.GetRelationships()}
        for name in sorted(set(ra) | set(rb)):
            code = "F19" if name.startswith("material:binding") else "G24"
            if name not in ra or name not in rb:
                rep.check(code, f"{where}.{name}", "diff", "기준에만 있음" if name in ra else "대상에만 있음")
                continue
            rep.value(code, f"{where}.{name}", [str(p) for p in ra[name].GetTargets()],
                      [str(p) for p in rb[name].GetTargets()])


def verdict(byte_same: bool, rep: Report) -> str:
    if byte_same:
        return "완전 동일 (바이트)"
    if rep.counts["diff"]:
        return "다름"
    if rep.counts["within"]:
        return "허용 오차 안에서 동일"
    return "값 동일 (바이트는 다름)"


def compare_pair(path_a: str, path_b: str, tol: float, max_lines: int, work: str):
    """두 usdz 비교 -> (판정, Report)"""
    rep = Report(tol, max_lines)
    data_a, data_b = read_bytes(path_a), read_bytes(path_b)
    if compare_packages(data_a, data_b, rep):
        return verdict(True, rep), rep
    # 임시 폴더에 받아 연다 (omniverse:// 도 Kit 밖 pxr 로 열 수 있게)
    fa = os.path.join(work, "a", os.path.basename(path_a.replace("/", os.sep)))
    fb = os.path.join(work, "b", os.path.basename(path_b.replace("/", os.sep)))
    for f, data in ((fa, data_a), (fb, data_b)):
        os.makedirs(os.path.dirname(f), exist_ok=True)
        with open(f, "wb") as h:
            h.write(data)
    sa, sb = Usd.Stage.Open(fa), Usd.Stage.Open(fb)
    try:
        compare_stages(sa, sb, rep)
    finally:
        del sa, sb
    return verdict(False, rep), rep


# -- 실행 ----------------------------------------------------------------------------------


def run(root: str, tol: float = 1e-6, ref: str = None, max_lines: int = 30, out=print) -> list:
    """루트 아래 폴더들의 같은 이름 usdz 비교. [(이름, 폴더, 판정, 다름 수, 오차 안 수)]"""
    folders, _files = list_dir(root)
    if not folders:
        raise SystemExit(f"하위 폴더가 없습니다: {root}")
    files = {}
    for folder in folders:
        _sub, names = list_dir(_join(root, folder))
        files[folder] = {n for n in names if n.lower().endswith(".usdz")}
    base = ref or folders[0]
    if base not in files:
        raise SystemExit(f"기준 폴더가 없습니다: {base} (있는 폴더: {folders})")
    out(f"루트: {root}")
    out(f"폴더 {len(folders)}개, 기준: {base}, 허용 오차: {tol}")
    names = sorted(set().union(*files.values()))
    results = []
    work = tempfile.mkdtemp(prefix="usdz_compare_")
    try:
        for name in names:
            have = [f for f in folders if name in files[f]]
            missing = [f for f in folders if name not in files[f]]
            out("")
            out(f"=== {name}  (있는 폴더 {len(have)}/{len(folders)})")
            if missing:
                out(f"  없는 폴더: {', '.join(missing)}")
            if base not in have:
                out(f"  기준 폴더 {base} 에 없어 비교하지 않음")
                continue
            for folder in have:
                if folder == base:
                    continue
                pa, pb = _join(_join(root, base), name), _join(_join(root, folder), name)
                try:
                    v, rep = compare_pair(pa, pb, tol, max_lines, os.path.join(work, f"{len(results)}"))
                except Exception as e:
                    out(f"  - {folder}: 비교 실패: {type(e).__name__}: {e}")
                    results.append((name, folder, "비교 실패", 0, 0))
                    continue
                out(f"  - {folder}: {v}  (같음 {rep.counts['same']}, 오차 안 {rep.counts['within']}, "
                    f"다름 {rep.counts['diff']})")
                for line in rep.lines:
                    out(line)
                if rep.by_code:
                    out("    항목별: " + ", ".join(f"{c} 다름 {n['diff']} / 오차 안 {n['within']}"
                                              for c, n in sorted(rep.by_code.items())))
                results.append((name, folder, v, rep.counts["diff"], rep.counts["within"]))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    out("")
    out("=== 요약 (기준: " + base + ")")
    width = max([len(r[0]) for r in results] + [4])
    for name, folder, v, nd, nw in results:
        out(f"  {name.ljust(width)}  {folder}  {v}" + (f"  (다름 {nd}, 오차 안 {nw})" if nd or nw else ""))
    return results


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="폴더들의 같은 이름 usdz 가 같은지 비교")
    parser.add_argument("root", help="루트 경로 (omniverse://... 또는 로컬 폴더)")
    parser.add_argument("--tol", type=float, default=1e-6, help="숫자 허용 오차 (기본 1e-6, 0 이면 완전 일치만)")
    parser.add_argument("--ref", default=None, help="기준 폴더 이름 (기본: 이름순 첫 폴더)")
    parser.add_argument("--log", default=None, help="결과를 이 파일에도 쓴다 (UTF-8)")
    parser.add_argument("--max-lines", type=int, default=30, help="항목별로 보여 줄 차이 줄 수 (기본 30)")
    args = parser.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # Windows 콘솔 한글
    except Exception:
        pass
    log = open(args.log, "w", encoding="utf-8") if args.log else None

    def out(line: str) -> None:
        print(line)
        if log:
            log.write(line + "\n")

    try:
        results = run(args.root, args.tol, args.ref, args.max_lines, out)
    finally:
        if log:
            log.close()
    return 1 if any(r[2] in ("다름", "비교 실패") for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
