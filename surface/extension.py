import omni.ext

from .dummy_ui import SurfaceDummyUI
from .surface import forget, instance

SHOW_DUMMY_UI = True                    # 시작할 때 시험 창을 띄우나


class SurfaceExtension(omni.ext.IExt):
    """킷이 잡는 진입점"""

    def on_startup(self, ext_id):
        """익스텐션 시작. 시험 창을 띄운다 (켜기는 SurfaceService.enable(True))"""
        instance()
        self._ui = SurfaceDummyUI()
        self._ui.build_ui()
        self._ui.show(SHOW_DUMMY_UI)

    def on_shutdown(self):
        """익스텐션 종료. 켜져 있으면 끄고 놓는다"""
        if self._ui:
            self._ui.destroy()
            self._ui = None
        forget()
