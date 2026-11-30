from datetime import datetime, timezone

from fpl_agent.models import return_forecast as rf


def test_ban_ends_on_its_stated_date(db_conn, monkeypatch):
    class Row(dict):
        def __getitem__(self, k):
            return dict.__getitem__(self, k)

    class Conn:
        def execute(self, *_a, **_k):
            class Cur:
                def fetchone(self_inner):
                    return Row(status="s", news="Suspended until 5 Dec")
            return Cur()

    now = datetime(2026, 11, 30, tzinfo=timezone.utc)
    before = rf.return_forecast(Conn(), 1, datetime(2026, 12, 2, 19, 30, tzinfo=timezone.utc), now)
    on_day = rf.return_forecast(Conn(), 1, datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc), now)
    assert before.probability == 0.0
    assert on_day.probability == 1.0
