from .surface import instance

__all__ = ["SurfaceService"]


class SurfaceService:
    """밖 (웹) 에서 부르는 API. 주고받는 페이로드는 {"items": [{"key", "name", "position"}], "selected": key}.
    Kit -> 웹: 클릭 알림 (add_listener). 웹 -> Kit: set_items"""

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
    def set_items(cls, payload):
        """웹 -> Kit. payload = {"items": [{"key", "name", "position"}], "selected": key 또는 None}.
        items 로 Kit 목록을 덮어쓰고 selected 를 표시한다 (None 이거나 items 에 없는 key 면 선택 풀림)"""
        return instance().set_items(payload)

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
        """Kit -> 웹. 뷰포트를 클릭할 때마다 fn(payload): 클릭한 표면을 Kit 목록에 넣은 뒤
        {"items": [{"key", "name", "position"}], "selected": 클릭한 key (빈 곳이면 None)}"""
        return instance().add_listener(fn)

    @classmethod
    def remove_listener(cls, fn):
        """알림을 끊는다"""
        return instance().remove_listener(fn)
