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
    """시험 창 (웹 대신). SurfaceService 만 쓴다.
    Kit -> 웹: 클릭 알림 {"items", "selected"} 를 받아 목록을 그대로 받는다.
    웹 -> Kit: 이름을 바꾸거나 줄을 고르거나 지우면 set_items({"items", "selected"}) 로 전체를 보낸다"""

    def __init__(self):
        self._window = None
        self._status = None
        self._list = None
        self._items = []        # 웹의 목록 [{"key", "name", "position"}]
        self._selected = None   # 웹이 아는 선택 key
        self._pending = False

    def build_ui(self):
        self._window = ui.Window(WINDOW_TITLE, width=WINDOW_WIDE, height=WINDOW_HIGH)
        with self._window.frame:
            with ui.VStack(spacing=5, style={"margin": 3}):
                with ui.HStack(height=0, spacing=4):
                    ui.Button("켜기", clicked_fn=functools.partial(self._enable, True))
                    ui.Button("끄기", clicked_fn=functools.partial(self._enable, False))
                    ui.Button("선택 해제", clicked_fn=functools.partial(self._select, None))
                self._status = ui.Label("꺼짐", height=0, word_wrap=True, style={"color": STATUS_COLOR})
                ui.Label("면을 클릭하면 Kit 목록에 들어가고 목록 전체가 온다. 왼쪽 칸에 이름, 좌표를 누르면 선택 "
                         "(좌표 = prim 위치 기준)", height=0, word_wrap=True)
                with ui.ScrollingFrame():
                    self._list = ui.VStack(height=0, spacing=2)
        SurfaceService.add_listener(self._on_notify)
        self._rebuild()

    # -- 웹 -> Kit --------------------------------------------------------------------------------

    def _enable(self, flag):
        ok = SurfaceService.enable(flag)
        if not flag:
            self._status.text = "꺼짐"
            self._selected = None
            self._rebuild_later()
        else:
            self._status.text = ("켜짐: 뷰포트에서 면을 클릭하세요" if ok
                                 else "켜지 못함: 호스트가 SurfaceService.bind(vph) 를 불렀는지 확인 (콘솔)")

    def _send(self):
        """웹의 목록 전체와 선택을 Kit 에 보낸다 (Kit 은 덮어쓴다)"""
        ok = SurfaceService.set_items({"items": [dict(it) for it in self._items], "selected": self._selected})
        if not ok:
            self._status.text = "선택한 면을 다시 찾지 못함 (prim 이 없거나 형상이 바뀜)"
            self._selected = None
        self._rebuild_later()

    def _item(self, key):
        return next((it for it in self._items if it["key"] == key), None)

    def _select(self, key, field=None):
        if key is not None and field is not None:  # 입력 중인 이름도 먼저 반영
            self._item(key)["name"] = field.model.get_value_as_string().strip()
        self._selected = key
        self._send()

    def _rename(self, key, model):
        item = self._item(key)
        if item is None:
            return
        item["name"] = model.get_value_as_string().strip()
        self._send()

    def _remove(self, key):
        self._items = [it for it in self._items if it["key"] != key]
        if self._selected == key:
            self._selected = None
        self._send()

    # -- Kit -> 웹 --------------------------------------------------------------------------------

    def _on_notify(self, payload):
        """클릭 알림: Kit 목록 전체와 선택 key 를 그대로 받는다"""
        self._items = [dict(it) for it in payload.get("items") or []]
        self._selected = payload.get("selected")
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
        self._list.clear()
        with self._list:
            if not self._items:
                ui.Label("(없음)", height=0, style={"color": STATUS_COLOR})
            for it in self._items:
                p, key = it["position"], it["key"]
                text = f"({p[0]:.3f}, {p[1]:.3f}, {p[2]:.3f})"
                color = PICKED_COLOR if key == self._selected else ROW_COLOR
                with ui.HStack(height=0, spacing=4):
                    field = ui.StringField(width=LABEL_WIDE)
                    field.model.set_value(it["name"])
                    field.model.add_end_edit_fn(functools.partial(self._rename, key))
                    ui.Button(text, clicked_fn=functools.partial(self._select, key, field),
                              style={"color": color, "Button.Label": {"color": color}}, tooltip=key)
                    ui.Button("x", width=24, clicked_fn=functools.partial(self._remove, key))

    def show(self, on: bool):
        if self._window is not None:
            self._window.visible = bool(on)

    def destroy(self):
        SurfaceService.remove_listener(self._on_notify)
        if self._window is not None:
            self._window.destroy()
            self._window = None
        self._list = None
