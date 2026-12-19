from fpl_agent.optimization.week_plan import booked_chip_args, chip_booking, set_chip_booking


def test_booked_bench_boost_is_fixed_in_its_gameweek(db_conn):
    assert booked_chip_args(db_conn, 15, 5) == {"model_chips": False}
    set_chip_booking(db_conn, {"bboost": 16})
    assert chip_booking(db_conn) == {"bboost": 16}
    args = booked_chip_args(db_conn, 15, 5)
    assert args["chip_fixed"] == {"bboost": 16}
    assert args["model_chips"] and "bboost" not in args["used_chip_names"] and "wildcard" in args["used_chip_names"]


def test_booking_outside_the_horizon_is_ignored(db_conn):
    set_chip_booking(db_conn, {"bboost": 16})
    assert booked_chip_args(db_conn, 17, 5) == {"model_chips": False}
    assert booked_chip_args(db_conn, 10, 5) == {"model_chips": False}


def test_squad_value_counts_the_bench_in_full_under_a_bench_boost(monkeypatch):
    from types import SimpleNamespace

    import fpl_agent.optimization.transfers as tr

    xi = SimpleNamespace(starting=[SimpleNamespace(xp=5.0)] * 11, bench=[SimpleNamespace(xp=3.0)] * 4,
                         captain=SimpleNamespace(xp=6.0))
    monkeypatch.setattr(tr, "resolve_gw_xi", lambda conn, ids, event, cache: xi)
    plain = tr._squad_gw_ev(None, (), 16, {})
    assert plain == 55 + 6 + 12 * tr._BENCH_WEIGHT
    assert tr._squad_gw_ev(None, (), 16, {}, chip="bboost") == 55 + 6 + 12
    assert tr._squad_gw_ev(None, (), 16, {}, chip="3xc") == 55 + 12 + 12 * tr._BENCH_WEIGHT


def test_booked_chip_for_names_the_chip_of_that_week(db_conn):
    from fpl_agent.optimization.week_plan import booked_chip_for, set_chip_booking

    set_chip_booking(db_conn, {"bboost": 16})
    assert booked_chip_for(db_conn, 16) == "bboost"
    assert booked_chip_for(db_conn, 17) is None
