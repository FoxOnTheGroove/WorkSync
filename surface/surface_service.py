from .surface import instance

__all__ = ["SurfaceService"]


class SurfaceService:
    """밖에서 부르는 API 표면"""

    @classmethod
    def bind(cls, vph):
        """쓸 뷰포트 (호스트의 vph: viewport_api, ui_zstack) 를 기억한다. 켜지는 않는다"""
        return instance().bind(vph)

    @classmethod
    def on(cls, vph=None):
        """클릭으로 면 중점 찍기를 켠다. vph 가 없으면 bind 로 받은 뷰포트"""
        return instance().on(vph)

    @classmethod
    def off(cls):
        """끈다 (표시 지움, orbit 클릭 / Kit 선택 돌려줌)"""
        return instance().off()
