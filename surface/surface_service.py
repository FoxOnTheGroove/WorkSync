from .surface import instance

__all__ = ["SurfaceService"]


class SurfaceService:
    """밖에서 부르는 API 표면"""

    # -- 켜기 / 끄기 ----------------------------------------------------------------------------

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
        """끈다 (표시 지움, orbit 클릭 / Kit 선택 돌려줌). 저장한 면은 그대로"""
        return instance().off()

    # -- 저장한 면 ------------------------------------------------------------------------------

    @classmethod
    def get(cls):
        """지금 표시 중인 면 (마지막 클릭) 을 저장 목록에 넣는다. 저장한 줄, 없으면 None"""
        return instance().get()

    @classmethod
    def saved(cls):
        """선택했던 면 목록 (오래된 순): [{"surface_id", "label", "kind", "prim", "center", "surface_key"}].
        center = 중점에서 그 prim 의 월드 위치를 뺀 값 (월드 축)"""
        return instance().saved()

    @classmethod
    def set_label(cls, surface_id, label):
        """저장한 면의 이름. 다시 선택하면 이름과 중점이 같이 나온다"""
        return instance().set_label(surface_id, label)

    @classmethod
    def select(cls, surface_id):
        """저장한 면을 다시 찾아 표시한다 (None 이면 표시 지움). 못 찾으면 False"""
        return instance().select(surface_id)

    @classmethod
    def selected(cls):
        """지금 표시 중인 저장 id. 없으면 None"""
        return instance().selected()

    @classmethod
    def surface_key(cls, surface_id):
        """저장한 면의 surface key (밖에 저장해 두는 값. 같은 표면이면 같다). 없으면 None"""
        row = next((r for r in instance().saved() if r["surface_id"] == surface_id), None)
        return row["surface_key"] if row else None

    @classmethod
    def select_key(cls, surface_key):
        """surface key 로 표면을 찾아 표시한다 (Kit 을 다시 켰어도). 저장한 표면이면 그 줄을 고른다. 못 찾으면 False"""
        return instance().select_key(surface_key)

    @classmethod
    def remove(cls, surface_id):
        """저장한 면 하나를 목록에서 뺀다"""
        return instance().remove(surface_id)

    # -- 알림 -----------------------------------------------------------------------------------

    @classmethod
    def add_listener(cls, fn):
        """바뀔 때마다 fn(reason, surface_id). reason: pick (클릭, 저장 안 함) / add / select / label / remove / missing"""
        return instance().add_listener(fn)

    @classmethod
    def remove_listener(cls, fn):
        """알림을 끊는다"""
        return instance().remove_listener(fn)
