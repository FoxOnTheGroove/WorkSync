import omni.ui as ui

from .surface_service import SurfaceService

WINDOW_TITLE = "Surface (test)"         # 시험 창 제목
WINDOW_WIDE = 260                       # 시험 창 폭
WINDOW_HIGH = 90                        # 시험 창 높이
STATUS_COLOR = 0xFFB0B0B0               # 상태 글자색


class SurfaceDummyUI:
    """시험 창: 켜기 / 끄기 (SurfaceService 만 쓴다). 결과는 뷰포트 표시와 콘솔에"""

    def __init__(self):
        self._window = None
        self._status = None

    def build_ui(self):
        self._window = ui.Window(WINDOW_TITLE, width=WINDOW_WIDE, height=WINDOW_HIGH)
        with self._window.frame:
            with ui.VStack(spacing=5, style={"margin": 3}):
                with ui.HStack(height=0, spacing=4):
                    ui.Button("켜기", clicked_fn=self._on)
                    ui.Button("끄기", clicked_fn=self._off)
                self._status = ui.Label("꺼짐", height=0, style={"color": STATUS_COLOR})

    def _on(self):
        ok = SurfaceService.on()
        self._status.text = ("켜짐: 뷰포트에서 면을 클릭하세요 (결과는 뷰포트와 콘솔)" if ok
                             else "켜지 못함: 호스트가 SurfaceService.bind(vph) 를 불렀는지 확인 (콘솔)")

    def _off(self):
        SurfaceService.off()
        self._status.text = "꺼짐"

    def show(self, on: bool):
        if self._window is not None:
            self._window.visible = bool(on)

    def destroy(self):
        if self._window is not None:
            self._window.destroy()
            self._window = None
