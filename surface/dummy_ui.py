import asyncio
import functools

import omni.ui as ui

from .surface_service import SurfaceService

WINDOW_TITLE = "Surface (test)"         # 시험 창 제목
WINDOW_WIDE = 380                       # 시험 창 폭
LABEL_WIDE = 110                        # 이름 칸 폭
WINDOW_HIGH = 360                       # 시험 창 높이
STATUS_COLOR = 0xFFB0B0B0               # 상태 글자색
PICKED_COLOR = 0xFFFFF21A               # 지금 표시 중인 줄 글자색 (청록)
ROW_COLOR = 0xFFDDDDDD                  # 다른 줄 글자색


class SurfaceDummyUI:
    """시험 창: 켜기 / 끄기, 선택했던 면 목록 (누르면 다시 선택). SurfaceService 만 쓴다"""

    def __init__(self):
        self._window = None
        self._status = None
        self._list = None
        self._pending = False

    def build_ui(self):
        self._window = ui.Window(WINDOW_TITLE, width=WINDOW_WIDE, height=WINDOW_HIGH)
        with self._window.frame:
            with ui.VStack(spacing=5, style={"margin": 3}):
                with ui.HStack(height=0, spacing=4):
                    ui.Button("켜기", clicked_fn=self._on)
                    ui.Button("끄기", clicked_fn=self._off)
                    ui.Button("get", clicked_fn=self._get)
                    ui.Button("표시 지움", clicked_fn=functools.partial(SurfaceService.select, None))
                self._status = ui.Label("꺼짐", height=0, word_wrap=True, style={"color": STATUS_COLOR})
                ui.Label("면을 클릭하고 [get] 으로 저장. 왼쪽 칸에 이름, 좌표를 누르면 다시 선택 (좌표 = prim 위치 기준)",
                         height=0, word_wrap=True)
                with ui.ScrollingFrame():
                    self._list = ui.VStack(height=0, spacing=2)
        SurfaceService.add_listener(self._on_change)
        self._rebuild()

    # -- 버튼 -------------------------------------------------------------------------------------

    def _on(self):
        ok = SurfaceService.on()
        self._status.text = ("켜짐: 뷰포트에서 면을 클릭하세요" if ok
                             else "켜지 못함: 호스트가 SurfaceService.bind(vph) 를 불렀는지 확인 (콘솔)")

    def _get(self):
        row = SurfaceService.get()
        self._status.text = "저장함" if row else "저장할 면이 없음: 먼저 뷰포트에서 면을 클릭하세요"

    def _off(self):
        SurfaceService.off()
        self._status.text = "꺼짐"

    def _pick(self, surface_id, field=None):
        if field is not None:  # 입력 중인 이름도 먼저 반영
            SurfaceService.set_label(surface_id, field.model.get_value_as_string())
        if not SurfaceService.select(surface_id):
            self._status.text = "다시 찾지 못함 (prim 이 없거나 형상이 바뀜)"

    def _set_label(self, surface_id, model):
        SurfaceService.set_label(surface_id, model.get_value_as_string())

    def _remove(self, surface_id):
        SurfaceService.remove(surface_id)

    # -- 목록 -------------------------------------------------------------------------------------

    def _on_change(self, reason, surface_id=None):
        if reason in ("missing", "label"):
            return  # 이름 입력 중에는 목록을 다시 짓지 않는다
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
        picked = SurfaceService.selected()
        self._list.clear()
        with self._list:
            rows = SurfaceService.saved()
            if not rows:
                ui.Label("(없음)", height=0, style={"color": STATUS_COLOR})
            for r in rows:
                c = r["center"]
                text = f"({c[0]:.3f}, {c[1]:.3f}, {c[2]:.3f})"
                color = PICKED_COLOR if r["surface_id"] == picked else ROW_COLOR
                with ui.HStack(height=0, spacing=4):
                    field = ui.StringField(width=LABEL_WIDE)
                    field.model.set_value(r["label"])
                    field.model.add_end_edit_fn(functools.partial(self._set_label, r["surface_id"]))
                    ui.Button(text, clicked_fn=functools.partial(self._pick, r["surface_id"], field),
                              style={"color": color, "Button.Label": {"color": color}},
                              tooltip=f"{r['prim']}  ({r['kind']})")
                    ui.Button("x", width=24, clicked_fn=functools.partial(self._remove, r["surface_id"]))

    def show(self, on: bool):
        if self._window is not None:
            self._window.visible = bool(on)

    def destroy(self):
        SurfaceService.remove_listener(self._on_change)
        if self._window is not None:
            self._window.destroy()
            self._window = None
        self._list = None
