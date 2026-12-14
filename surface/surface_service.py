from .surface import instance

__all__ = ["SurfaceService"]


class SurfaceService:
    """밖에서 부르는 API 표면"""

    @classmethod
    def on(cls, vph=None):
        """그 뷰포트 (vph: viewport_api, ui_zstack. 없으면 Kit 활성 뷰포트) 에서 클릭으로 면 중점 찍기를 켠다"""
        return instance().on(vph)

    @classmethod
    def off(cls):
        """끈다 (표시 지움, orbit 클릭 / Kit 선택 돌려줌)"""
        return instance().off()
