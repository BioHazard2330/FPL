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
