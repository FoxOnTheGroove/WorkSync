"""usdz 비교 도구 (Kit 밖, 단독 실행. Windows / Linux)

루트 경로 아래 하위 폴더들에 같은 이름으로 들어 있는 usdz 들이 서로 같은지 판단한다.
기준 폴더 (기본: 이름순 첫 폴더) 의 usdz 와 다른 폴더의 같은 이름 usdz 를 하나씩 비교한다.

필요한 것
    pip install usd-core          (pxr)
    pip install pillow            (텍스처 픽셀 비교. 없으면 텍스처는 바이트로만 판단)
    numpy                          (있으면 큰 배열 비교가 빠르다. 없어도 된다)
    omniverse:// 경로를 직접 읽으려면 Omniverse Client 라이브러리 (import omni.client) 가 필요하다.
    없으면 그 폴더를 로컬로 내려받거나 (Omniverse Drive / Navigator 다운로드) 로컬 경로로 돌린다.

쓰는 법
    python usdz_compare.py <루트 경로> [--tol 1e-6] [--ref 기준폴더이름] [--log 보고서.txt] [--detail 상세.txt]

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
    판정 (동형): 프림 계층, 변환, 메시 (위상 / 버텍스 / 법선), primvar (st 등), 텍스처 (픽셀) 가 같거나 허용 오차 안.
                 머티리얼 값, 스테이지 설정, 기타 속성은 차이만 보여 주고 판정에 안 센다 (--strict 면 센다)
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
        return "diff", f"{_short(a)} → {_short(b)}"
    la = None
    if not isinstance(a, (str, bytes)) and not isinstance(b, (str, bytes)):
        try:
            la, lb = len(a), len(b)  # 배열: 원소 개수 (버텍스, UV 쌍 등) 부터
        except TypeError:
            la = lb = None
        if la is not None and la != lb:
            return "diff", f"원소 개수 {la:,} → {lb:,}"
    na, nb = _numbers(a), _numbers(b)
    if na is not None and nb is not None:
        if len(na) != len(nb):
            return "diff", f"값 개수 {len(na):,} → {len(nb):,}"
        if len(na) == 0:
            return "same", ""
        # 원소 (버텍스 하나 = 좌표 k 개) 단위로 센다
        n_el = la if la and len(na) % la == 0 else len(na)
        k = len(na) // n_el
        if _np is not None:
            x = _np.asarray(na, dtype=float).reshape(n_el, k)
            y = _np.asarray(nb, dtype=float).reshape(n_el, k)
            d = _np.where(_np.isnan(x) & _np.isnan(y), 0.0, _np.abs(x - y))
            d = _np.where(_np.isnan(d), _np.inf, d)
            per = d.max(axis=1)  # 원소마다 가장 큰 좌표 차이
            worst = float(per.max())
            changed = int((per > 0).sum())
            over = int((per > tol).sum())
            first = int(_np.argmax(per > 0)) if changed else -1
        else:
            per = []
            for e in range(n_el):
                m = 0.0
                for c in range(k):
                    xv, yv = na[e * k + c], nb[e * k + c]
                    if math.isnan(xv) and math.isnan(yv):
                        continue
                    m = max(m, abs(xv - yv) if not (math.isnan(xv) or math.isnan(yv)) else math.inf)
                per.append(m)
            worst = max(per)
            changed = sum(1 for m in per if m > 0)
            over = sum(1 for m in per if m > tol)
            first = next((e for e, m in enumerate(per) if m > 0), -1)
        if worst == 0:
            return "same", ""
        state = "within" if worst <= tol else "diff"
        if len(na) <= 4:  # 숫자 하나, 색, 작은 벡터: 값을 그대로
            fa = ", ".join(f"{float(v):.6g}" for v in na)
            fb = ", ".join(f"{float(v):.6g}" for v in nb)
            return state, (f"{fa} → {fb}" if len(na) == 1 else f"({fa}) → ({fb})")
        text = f"원소 {changed:,}/{n_el:,} 다름"
        if state == "diff" and over != changed:
            text += f" (허용 오차 넘음 {over:,})"
        return state, f"{text}, 최대 차이 {worst:.3g}, 첫 위치 #{first}"
    ta, tb = _text(a), _text(b)
    return ("same", "") if ta == tb else ("diff", f"{_short(ta)} → {_short(tb)}")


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
        self.lines = []          # 상세 로그 (--detail)
        self.items = []          # (코드, 자리, 상태, 설명) 다름 / 오차 안
        self.notes = []          # (코드, 자리, 설명) 판정에 안 세는 참고
        self.counts = {"same": 0, "within": 0, "diff": 0}
        self.by_code = {}
        self._shown = {}

    def check(self, code: str, where: str, state: str, note: str = "") -> None:
        self.counts[state] += 1
        if state == "same":
            return
        self.items.append((code, where, state, note))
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
        self.notes.append((code, where, text))
        self.lines.append(f"  [{code}] {where}  참고  {text}")

    def value(self, code: str, where: str, a, b) -> None:
        state, note = compare_values(a, b, self.tol)
        self.check(code, where, state, note)


_IMAGE_EXT = (".png", ".jpg", ".jpeg", ".tga", ".bmp", ".tif", ".tiff", ".gif", ".webp")


def used_files(stage: Usd.Stage) -> set:
    """장면이 실제로 쓰는 패키지 안 파일 (레이어 + 속성의 에셋 경로). 패키지 안 경로로"""
    used = set()

    def inner(resolved: str):
        # usdz 안 파일은 ".../x.usdz[0/tex.png]" 꼴로 해석된다
        if resolved and resolved.endswith("]") and "[" in resolved:
            used.add(resolved[resolved.rindex("[") + 1:-1])

    for layer in stage.GetUsedLayers():
        inner(layer.identifier)
    for prim in stage.TraverseAll():
        for attr in prim.GetAttributes():
            try:
                v = attr.Get()
            except Exception:
                continue
            values = v if isinstance(v, (list, tuple)) or type(v).__name__ == "AssetPathArray" else [v]
            for x in values:
                if isinstance(x, Sdf.AssetPath):
                    inner(x.resolvedPath)
    return used


def compare_images(a: bytes, b: bytes):
    """(상태, 설명). Pillow 로 픽셀 비교. 없으면 None"""
    try:
        from PIL import Image, ImageChops
    except Exception:
        return None
    try:
        ia, ib = Image.open(io.BytesIO(a)), Image.open(io.BytesIO(b))
        if ia.size != ib.size:
            return "diff", f"이미지 크기 {ia.size[0]}x{ia.size[1]} → {ib.size[0]}x{ib.size[1]}"
        ia, ib = ia.convert("RGBA"), ib.convert("RGBA")
        d = ImageChops.difference(ia, ib)
        # 채널마다 최대 차이 (getbbox 는 RGBA 면 알파만 봐서 색 변화를 놓친다)
        worst = max(max((i for i, n in enumerate(d.getchannel(c).histogram()) if n), default=0) for c in "RGBA")
        if worst == 0:
            return "same", ""
        flags = [d.getchannel(c).point(lambda x: 255 if x else 0) for c in "RGBA"]
        any_ch = ImageChops.lighter(ImageChops.lighter(flags[0], flags[1]), ImageChops.lighter(flags[2], flags[3]))
        changed = ia.size[0] * ia.size[1] - any_ch.histogram()[0]
        total = ia.size[0] * ia.size[1]
        return "diff", f"픽셀 {changed:,}/{total:,} 다름 ({changed / total:.2%}), 채널 최대 차이 {worst}/255"
    except Exception as e:
        return "diff", f"이미지를 못 열어 바이트로 판단: 내용 다름 ({type(e).__name__})"


def compare_packages(za, zb, rep: Report, used_a: set, used_b: set) -> None:
    """A: 패키지. 보이는 결과에 영향이 있는 차이만 '다름'으로 센다.
    레이어 파일 (내용은 B~G 에서 비교), 장면이 안 쓰는 파일, 다시 인코딩만 된 이미지 (픽셀 같음) 는 참고"""
    na, nb = za.namelist(), zb.namelist()
    for name in sorted(set(na) ^ set(nb)):
        side = "기준에만" if name in na else "비교 폴더에만"
        if name.lower().endswith(_LAYER_EXT):
            rep.note("A1", name, f"레이어 파일 이름 다름 ({side} 있음, 내용은 장면 비교에서 확인)")
        elif name not in (used_a if name in na else used_b):
            rep.note("A1", name, f"장면이 안 쓰는 파일 ({side} 있음)")
        else:
            rep.check("A1", name, "diff", f"장면이 쓰는 파일이 {side} 있음")
    if na[:1] != nb[:1]:  # 이름만 다를 수 있다 (내용은 B~G 에서 비교)
        rep.note("A3", "첫 레이어 이름", f"{na[:1]} → {nb[:1]}")
    for name in sorted(set(na) & set(nb)):
        da, db = za.read(name), zb.read(name)
        if hashlib.sha256(da).digest() == hashlib.sha256(db).digest():
            rep.check("A2", name, "same")
            continue
        if name.lower().endswith(_LAYER_EXT):
            rep.note("A2", name, "레이어 파일 바이트 다름 (값은 장면 비교에서 확인)")
            continue
        if name not in used_a and name not in used_b:
            rep.note("A2", name, "장면이 안 쓰는 파일 내용 다름")
            continue
        if name.lower().endswith(_IMAGE_EXT):
            got = compare_images(da, db)
            where = f"텍스처 {name}"
            if got is None:
                rep.check("F22", where, "diff", "이미지 바이트 다름 (Pillow 가 없어 픽셀 비교 못 함)")
            elif got[0] == "same":
                rep.note("A2", name, "이미지 다시 인코딩됨 (픽셀 같음)")
                rep.check("F22", where, "same")
            else:
                rep.check("F22", where, "diff", got[1])
            continue
        rep.check("A2", name, "diff", "파일 내용 다름 (sha256)")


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
    # B6: 레이어 메타데이터. 저장할 때마다 바뀌는 값 (뷰포트 카메라, 렌더 설정 등) 이 들어가 판정에는 안 센다
    cla, clb = dict(sa.GetRootLayer().customLayerData), dict(sb.GetRootLayer().customLayerData)
    for key in sorted(set(cla) | set(clb)):
        state, note = compare_values(cla.get(key), clb.get(key), rep.tol)
        if state != "same":
            rep.note("B6", f"customLayerData {key}", note)

    # C7: 프림 경로
    pa = {p.GetPath(): p for p in sa.TraverseAll()}
    pb = {p.GetPath(): p for p in sb.TraverseAll()}
    for path in sorted(set(pa) - set(pb)):
        rep.check("C7", str(path), "diff", "기준에만 있음 (비교 폴더에 없음)")
    for path in sorted(set(pb) - set(pa)):
        rep.check("C7", str(path), "diff", "비교 폴더에만 있음")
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
        ka, kb = [c.GetName() for c in a.GetAllChildren()], [c.GetName() for c in b.GetAllChildren()]
        common = set(ka) & set(kb)  # 있고 없고는 C7 이 본다. 여기서는 양쪽 다 있는 자식의 순서만
        rep.value("C9", f"{where} 자식 순서", [n for n in ka if n in common], [n for n in kb if n in common])
        # D11: 월드 변환
        if a.IsA(UsdGeom.Xformable) and b.IsA(UsdGeom.Xformable):
            ma = UsdGeom.Xformable(a).ComputeLocalToWorldTransform(time)
            mb = UsdGeom.Xformable(b).ComputeLocalToWorldTransform(time)
            rep.value("D11", f"{where} 월드 행렬", ma, mb)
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
                rep.check(code, w, "diff", "기준에만 있음" if name in aa else "비교 폴더에만 있음")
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
            # 메시 / primvar / 변환 속성의 메타데이터 (interpolation, elementSize 등) 는 그 속성과 같은 분류 (판정에 들어간다)
            meta_code = code if code[0] in "DE" else "G25"
            for key in sorted((set(ma_) | set(mb_)) - meta_skip):
                rep.value(meta_code, f"{w} 메타 {key}", ma_.get(key), mb_.get(key))
        # G24: 관계
        ra = {x.GetName(): x for x in a.GetRelationships()}
        rb = {x.GetName(): x for x in b.GetRelationships()}
        for name in sorted(set(ra) | set(rb)):
            code = "F19" if name.startswith("material:binding") else "G24"
            if name not in ra or name not in rb:
                rep.check(code, f"{where}.{name}", "diff", "기준에만 있음" if name in ra else "비교 폴더에만 있음")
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
    if data_a == data_b:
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
        compare_packages(zipfile.ZipFile(io.BytesIO(data_a)), zipfile.ZipFile(io.BytesIO(data_b)), rep,
                         used_files(sa), used_files(sb))
        compare_stages(sa, sb, rep)
    finally:
        del sa, sb
    return verdict(False, rep), rep


# -- 실행 ----------------------------------------------------------------------------------


# 분류: (이름, 코드들, 판정에 넣는가). 판정 = 프림 계층, 변환, 메시, primvar, 텍스처·에셋 (데이터가 같으면 동형)
CATEGORIES = (
    ("프림 계층", ("C7", "C8", "C9"), True),
    ("변환", ("D10", "D11"), True),
    ("메시", ("E12", "E13", "E14", "E17", "E18"), True),
    ("primvar", ("E15", "E16"), True),
    ("텍스처·에셋", ("F22", "A1", "A2"), True),
    ("머티리얼 값·연결", ("F19", "F20", "F21"), False),
    ("스테이지 설정", ("B4", "B5", "B6"), False),
    ("기타 속성·메타데이터", ("G23", "G24", "G25", "A3"), False),
)
_CAT = {code: name for name, codes, _j in CATEGORIES for code in codes}
_ORDER = [name for name, _c, _j in CATEGORIES]
_NOTE_TEXT = {"A1": "패키지 파일 목록 (레이어 이름 / 안 쓰는 파일)", "A2": "패키지 파일 바이트 (레이어 / 다시 인코딩 / 안 쓰는 파일)", "A3": "패키지 첫 레이어 파일 이름",
              "B6": "레이어 메타데이터 customLayerData"}


def ref_stats(data: bytes, work: str) -> str:
    """기준 usdz 의 구성 한 줄: 프림, 메시, 점, 머티리얼, 텍스처 (패키지 안 비 USD 파일)"""
    names = zipfile.ZipFile(io.BytesIO(data)).namelist()
    textures = sum(1 for n in names if not n.lower().endswith(_LAYER_EXT))
    path = os.path.join(work, "ref.usdz")
    os.makedirs(work, exist_ok=True)
    with open(path, "wb") as h:
        h.write(data)
    stage = Usd.Stage.Open(path)
    prims = meshes = points = materials = 0
    for p in stage.TraverseAll():
        prims += 1
        if p.IsA(UsdGeom.Mesh):
            meshes += 1
            pts = UsdGeom.Mesh(p).GetPointsAttr().Get()
            points += len(pts) if pts is not None else 0
        elif p.IsA(UsdShade.Material):
            materials += 1
    del stage
    return f"프림 {prims:,} · 메시 {meshes:,} · 점 {points:,} · 머티리얼 {materials:,} · 텍스처 {textures:,}"


def _folders(fs, others) -> str:
    return "모든 비교 폴더" if len(fs) == len(others) and len(fs) > 1 else ", ".join(fs)


def run(root: str, tol: float = 1e-6, ref: str = None, max_lines: int = 30, out=print, detail=None,
        per_cat: int = 3, strict: bool = False) -> list:
    """루트 아래 폴더들의 같은 이름 usdz 비교, 보고서 형식으로 out 에 쓴다.
    detail 이 있으면 줄 단위 상세 로그를 거기에. 돌려주는 값: [(이름, 판정, 같은 폴더 수, 폴더 수, 다른 폴더 {폴더: [분류]})]"""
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
    names = sorted(set().union(*files.values()))
    others_all = [f for f in folders if f != base]
    judged = {name for name, _c, j in CATEGORIES if j or strict}
    out("USDZ 동형 검증 보고")
    out(f"루트      : {root}")
    out(f"기준 폴더 : {base}   비교 폴더 {len(others_all)}개   허용 오차 {tol:g}")
    out(f"판정 항목 : {', '.join(n for n in _ORDER if n in judged)}")
    rest = [n for n in _ORDER if n not in judged]
    if rest:
        out(f"판정 외   : {', '.join(rest)} (차이는 보여 주지만 판정에 안 셈)")
    out("판정 기준 : 판정 항목이 모두 기준과 같거나 허용 오차 안이면 동형")
    summary = []
    work = tempfile.mkdtemp(prefix="usdz_compare_")
    try:
        for k, name in enumerate(names, 1):
            have = [f for f in folders if name in files[f]]
            missing = [f for f in folders if name not in files[f]]
            out("")
            if base not in have:
                out(f"[{k}] {name} — 비교 안 함 (기준 폴더 {base} 에 없음)")
                summary.append((name, "비교 안 함", 0, len(folders), {}))
                continue
            others = [f for f in have if f != base]
            if not others:
                out(f"[{k}] {name} — 비교 불가 (기준 폴더 {base} 에만 있음)")
                summary.append((name, "비교 불가", 1, len(folders), {}))
                continue
            reports, failed = {}, {}
            for folder in others:
                pa, pb = _join(_join(root, base), name), _join(_join(root, folder), name)
                try:
                    v, rp = compare_pair(pa, pb, tol, max_lines, os.path.join(work, f"{k}_{folder}"))
                    reports[folder] = (v, rp)
                except Exception as e:
                    failed[folder] = f"{type(e).__name__}: {e}"
                if detail is not None:
                    detail(f"=== {name}  {base} vs {folder}: " + (reports[folder][0] if folder in reports
                                                                   else f"비교 실패 {failed[folder]}"))
                    if folder in reports:
                        for line in reports[folder][1].lines:
                            detail(line)
            try:
                stats = ref_stats(read_bytes(_join(_join(root, base), name)), os.path.join(work, f"{k}_ref"))
            except Exception as e:
                stats = f"구성을 못 읽음 ({type(e).__name__})"
            def cats_of(rp, state, inside):
                return {_CAT.get(c, "기타 속성·메타데이터") for c, _w, st, _n in rp.items
                        if st == state and (_CAT.get(c, "기타 속성·메타데이터") in judged) == inside}

            diff_folders = {f: sorted(cats_of(rp, "diff", True), key=_ORDER.index)
                            for f, (v, rp) in reports.items() if cats_of(rp, "diff", True)}
            same_n = 1 + sum(1 for f in reports if f not in diff_folders)
            iso = not diff_folders and not failed and not missing
            label = "동형" if iso else "동형 아님"
            head = f"같음 {same_n}/{len(folders)}"
            if diff_folders:
                head += f", 다름 {len(diff_folders)}: {', '.join(diff_folders)}"
            if missing:
                head += f", 없음 {len(missing)}: {', '.join(missing)}"
            if failed:
                head += f", 실패 {len(failed)}: {', '.join(failed)}"
            out(f"[{k}] {name} — {label} ({head})")
            out(f"    구성 : {stats}")
            bad = set().union(*[cats_of(rp, "diff", True) for _v, rp in reports.values()]) if reports else set()
            same_cats = [n for n in _ORDER if n in judged and n not in bad]
            out(f"    동일 : {', '.join(same_cats) if same_cats else '없음'}")

            def show(title, inside):
                cats = set().union(*[cats_of(rp, "diff", inside) for _v, rp in reports.values()]) if reports else set()
                if not cats:
                    if inside:
                        out(f"    {title} : 없음")
                    return
                out(f"    {title} :")
                for cat in [n for n in _ORDER if n in cats]:
                    grouped = {}
                    for f, (v, rp) in reports.items():
                        for code, where, st, note in rp.items:
                            if st == "diff" and _CAT.get(code, "기타 속성·메타데이터") == cat:
                                grouped.setdefault(where, []).append((f, note))
                    for n_shown, (where, hits) in enumerate(grouped.items()):
                        if n_shown == per_cat:
                            out(f"      · {cat} — 그 밖 {len(grouped) - per_cat}곳 (--detail 로그 참고)")
                            break
                        notes = {n for _f, n in hits}
                        note = hits[0][1] if len(notes) == 1 else f"{hits[0][1]} 등 (폴더마다 값 다름)"
                        out(f"      · {cat} — {where}: {note}  [{_folders([f for f, _n in hits], others)}]")

            show("차이", True)
            show("판정 외 차이", False)
            within = {}
            for f, (v, rp) in reports.items():
                for code, where, st, note in rp.items:
                    if st == "within":
                        within.setdefault(_CAT.get(code, "기타 속성·메타데이터"), set()).add(f)
            if within:
                out("    오차 안: " + "; ".join(f"{cat} [{_folders(sorted(fs), others)}]"
                                              for cat, fs in sorted(within.items(), key=lambda x: _ORDER.index(x[0]))))
            notes = {}
            for f, (v, rp) in reports.items():
                for code, where, text in rp.notes:
                    key = _NOTE_TEXT.get(code, code) + (f" ({where.split()[-1]})" if code == "B6" else "")
                    notes.setdefault(key, set()).add(f)
            if notes:
                out("    참고 : " + "; ".join(f"{key} 다름 [{_folders(sorted(fs), others)}]"
                                           for key, fs in notes.items()) + " — 데이터와 무관, 판정에 안 셈")
            for f, err in failed.items():
                out(f"    실패 : {f} — {err}")
            summary.append((name, label, same_n, len(folders), diff_folders))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    out("")
    out("요약")
    width = max([len(r[0]) for r in summary] + [4])
    out(f"  {'파일'.ljust(width)}  {'판정':<6}  {'같음':>6}  다른 폴더 (다른 항목)")
    for name, label, same_n, total, diff_folders in summary:
        others_txt = "; ".join(f"{f} ({', '.join(cats)})" for f, cats in diff_folders.items()) or "-"
        out(f"  {name.ljust(width)}  {label:<6}  {f'{same_n}/{total}':>6}  {others_txt}")
    iso_n = sum(1 for r in summary if r[1] == "동형")
    out(f"  → 동형 {iso_n} / {len(summary)} 종")
    return summary


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="폴더들의 같은 이름 usdz 가 같은지 비교")
    parser.add_argument("root", help="루트 경로 (omniverse://... 또는 로컬 폴더)")
    parser.add_argument("--tol", type=float, default=1e-6, help="숫자 허용 오차 (기본 1e-6, 0 이면 완전 일치만)")
    parser.add_argument("--ref", default=None, help="기준 폴더 이름 (기본: 이름순 첫 폴더)")
    parser.add_argument("--log", default=None, help="결과를 이 파일에도 쓴다 (UTF-8)")
    parser.add_argument("--max-lines", type=int, default=30, help="상세 로그에서 항목별로 보여 줄 차이 줄 수 (기본 30)")
    parser.add_argument("--detail", default=None, help="줄 단위 상세 로그 파일 (UTF-8)")
    parser.add_argument("--strict", action="store_true",
                        help="머티리얼 값, 스테이지 설정, 기타 속성까지 판정에 넣는다 (기본: 계층 / 변환 / 메시 / primvar / 텍스처만)")
    args = parser.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # Windows 콘솔 한글
    except Exception:
        pass
    log = open(args.log, "w", encoding="utf-8") if args.log else None
    det = open(args.detail, "w", encoding="utf-8") if args.detail else None

    def out(line: str) -> None:
        print(line)
        if log:
            log.write(line + "\n")

    try:
        results = run(args.root, args.tol, args.ref, args.max_lines, out,
                      detail=(lambda line: det.write(line + "\n")) if det else None, strict=args.strict)
    finally:
        for f in (log, det):
            if f:
                f.close()
    return 0 if all(r[1] == "동형" for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
