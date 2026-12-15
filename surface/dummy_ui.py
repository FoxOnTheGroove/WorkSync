import asyncio
import functools

import omni.ui as ui

from .surface_service import SurfaceService

WINDOW_TITLE = "Surface (test)"         # 시험 창 제목
WINDOW_WIDE = 380                       # 시험 창 폭
LABEL_WIDE = 110                        # 라벨 칸 폭
WINDOW_HIGH = 360                       # 시험 창 높이
STATUS_COLOR = 0xFFB0B0B0               # 상태 글자색
PICKED_COLOR = 0xFFFFF21A               # 지금 표시 중인 줄 글자색 (노랑)
ROW_COLOR = 0xFFDDDDDD                  # 다른 줄 글자색


class SurfaceDummyUI:
    """시험 창 (웹 대신). 라벨-면 목록 [{"label", "center", "surface_key"}] 을 이 창이 메모리에 갖고,
    Kit 과는 SurfaceService 로 그 세 값만 주고받는다 (웹과 같은 조건)"""

    def __init__(self):
        self._window = None
        self._status = None
        self._list = None
        self._rows = []         # 웹의 목록 (Kit 은 모른다)
        self._pending = False

    def build_ui(self):
        self._window = ui.Window(WINDOW_TITLE, width=WINDOW_WIDE, height=WINDOW_HIGH)
        with self._window.frame:
            with ui.VStack(spacing=5, style={"margin": 3}):
                with ui.HStack(height=0, spacing=4):
                    ui.Button("켜기", clicked_fn=functools.partial(self._enable, True))
                    ui.Button("끄기", clicked_fn=functools.partial(self._enable, False))
                    ui.Button("get", clicked_fn=self._get)
                    ui.Button("표시 지움", clicked_fn=functools.partial(SurfaceService.select, None))
                self._status = ui.Label("꺼짐", height=0, word_wrap=True, style={"color": STATUS_COLOR})
                ui.Label("면을 클릭하고 [get] 으로 목록에 넣기. 왼쪽 칸에 라벨, 좌표를 누르면 다시 선택 (좌표 = prim 위치 기준)",
                         height=0, word_wrap=True)
                with ui.ScrollingFrame():
                    self._list = ui.VStack(height=0, spacing=2)
        SurfaceService.add_listener(self._on_change)
        self._rebuild()

    # -- 버튼 -------------------------------------------------------------------------------------

    def _enable(self, flag):
        ok = SurfaceService.enable(flag)
        if not flag:
            self._status.text = "꺼짐"
        else:
            self._status.text = ("켜짐: 뷰포트에서 면을 클릭하세요" if ok
                                 else "켜지 못함: 호스트가 SurfaceService.bind(vph) 를 불렀는지 확인 (콘솔)")

    def _row(self, key):
        return next((r for r in self._rows if r["surface_key"] == key), None)

    def _get(self):
        cur = SurfaceService.current()
        if cur is None:
            self._status.text = "넣을 면이 없음: 먼저 뷰포트에서 면을 클릭하세요"
            return
        row = self._row(cur["surface_key"])
        if row is None:
            self._rows.append({"label": "", "center": cur["center"], "surface_key": cur["surface_key"]})
            self._status.text = "목록에 넣음"
        else:
            row["center"] = cur["center"]
            self._status.text = "이미 목록에 있음"
        self._rebuild_later()

    def _pick(self, key, field=None):
        row = self._row(key)
        if row is None:
            return
        if field is not None:  # 입력 중인 라벨도 먼저 반영
            row["label"] = field.model.get_value_as_string().strip()
        if not SurfaceService.select(key, row["label"]):
            self._status.text = "다시 찾지 못함 (prim 이 없거나 형상이 바뀜)"

    def _set_label(self, key, model):
        row = self._row(key)
        if row is None:
            return
        row["label"] = model.get_value_as_string().strip()
        cur = SurfaceService.current()
        if cur is not None and cur["surface_key"] == key:  # 지금 표시 중이면 Kit 표기도
            SurfaceService.select(key, row["label"])

    def _remove(self, key):
        self._rows = [r for r in self._rows if r["surface_key"] != key]
        cur = SurfaceService.current()
        if cur is not None and cur["surface_key"] == key:
            SurfaceService.select(None)
        self._rebuild_later()

    # -- Kit 알림 ---------------------------------------------------------------------------------

    def _on_change(self, reason, row=None):
        if reason == "missing":
            return
        if reason == "pick":  # 목록에 있는 면을 클릭했으면 그 라벨을 붙여 다시 표시
            known = self._row(row["surface_key"])
            if known is not None and known["label"]:
                asyncio.get_event_loop().call_soon(SurfaceService.select, known["surface_key"], known["label"])
        if reason == "select" and row is not None:
            known = self._row(row["surface_key"])
            if known is not None:
                known["center"] = row["center"]
        self._rebuild_later()  # 버튼 콜백 안에서 그 버튼을 지우지 않게 다음 루프에

    def _rebuild_later(self):
        if self._pending:
            return
        self._pending = True

        def run():
            self._pending = False
            self._rebuild()

        asyncio.get_event_loop().call_soon(run)

    def _rebuild(self):
        if self._list is None:
            return
        cur = SurfaceService.current()
        picked = cur["surface_key"] if cur else None
        self._list.clear()
        with self._list:
            if not self._rows:
                ui.Label("(없음)", height=0, style={"color": STATUS_COLOR})
            for r in self._rows:
                c, key = r["center"], r["surface_key"]
                text = f"({c[0]:.3f}, {c[1]:.3f}, {c[2]:.3f})"
                color = PICKED_COLOR if key == picked else ROW_COLOR
                with ui.HStack(height=0, spacing=4):
                    field = ui.StringField(width=LABEL_WIDE)
                    field.model.set_value(r["label"])
                    field.model.add_end_edit_fn(functools.partial(self._set_label, key))
                    ui.Button(text, clicked_fn=functools.partial(self._pick, key, field),
                              style={"color": color, "Button.Label": {"color": color}}, tooltip=key)
                    ui.Button("x", width=24, clicked_fn=functools.partial(self._remove, key))

    def show(self, on: bool):
        if self._window is not None:
            self._window.visible = bool(on)

    def destroy(self):
        SurfaceService.remove_listener(self._on_change)
        if self._window is not None:
            self._window.destroy()
            self._window = None
        self._list = None
