from .surface import instance

__all__ = ["SurfaceService"]


class SurfaceService:
    """밖 (웹) 에서 부르는 API. 주고받는 값은 {"label", "center", "surface_key"} 뿐.
    라벨-면 목록은 밖이 갖고, Kit 은 지금 표시 중인 면 하나만 안다"""

    # -- 뷰포트 / 켜기 끄기 ---------------------------------------------------------------------

    @classmethod
    def bind(cls, vph):
        """쓸 뷰포트 (호스트의 vph: viewport_api, ui_zstack). 뷰포트는 이것으로만 받는다"""
        return instance().bind(vph)

    @classmethod
    def enable(cls, flag: bool):
        """True: 클릭으로 면 중점 찍기를 켠다 (bind 먼저). False: 끈다 (표시 지움, orbit 클릭 / Kit 선택 돌려줌)"""
        return instance().enable(flag)

    @classmethod
    def is_enabled(cls):
        return instance().is_enabled()

    # -- 면 -------------------------------------------------------------------------------------

    @classmethod
    def select(cls, target):
        """target = surface key 문자열, 또는 표면 정보 {"label", "center", "surface_key"}.
        그 표면을 찾아 표시한다 (표면 정보면 그 label 로, key 만이면 기본 라벨 Point_n). None 이면 표시 지움. 못 찾으면 False.
        surface_key = "prim 경로#다각형 번호" (그 면 안 가장 작은 다각형 번호. 메시가 아니면 "prim 경로#x,y,z")"""
        return instance().select(target)

    @classmethod
    def get(cls):
        """지금 표시 중인 표면 정보 {"label", "center", "surface_key"}. 없으면 None. 웹이 아무 때나 부른다.
        뷰포트에서 찍은 표면의 label 은 기본 라벨 Point_n (이 Kit 세션에서 표면마다 번호, 같은 표면이면 같은 번호).
        웹은 surface_key 로 자기 목록과 비교해, 이미 있는 표면이면 label 을 무시한다.
        center = 중점에서 그 prim 의 월드 위치를 뺀 값 (월드 축)"""
        return instance().get()

    # -- 알림 -----------------------------------------------------------------------------------

    @classmethod
    def add_listener(cls, fn):
        """바뀔 때마다 fn(reason, row). row = {"label", "center", "surface_key"}.
        reason: pick (뷰포트 클릭, label 은 기본 라벨 Point_n) / select / clear (row None) / missing (center None)"""
        return instance().add_listener(fn)

    @classmethod
    def remove_listener(cls, fn):
        """알림을 끊는다"""
        return instance().remove_listener(fn)
