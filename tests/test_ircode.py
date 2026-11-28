import pytest

from ir_mqtt_bridge.ircode import IRCodeError, parse


def test_mode2_with_timeouts():
    text = "pulse 3400\nspace 1700\npulse 430\ntimeout 12000\npulse 3400\nspace 1700\npulse 430\ntimeout 12000\n"
    code = parse(text)
    assert code.durations == (3400, 1700, 430, 12000, 3400, 1700, 430)
    assert code.carrier is None


def test_frame_gap_only_applies_to_timeouts():
    text = "pulse 100\nspace 20000\npulse 100\ntimeout 12000\npulse 100\n"
    assert parse(text, frame_gap=45000).durations == (100, 20000, 100, 45000, 100)


def test_raw_format_comments_and_carrier():
    text = "# capture\ncarrier 36000\n+9000 -4500 +560 -560\n+560 # end\n# timeout 30000\n"
    code = parse(text)
    assert code.durations == (9000, 4500, 560, 560, 560)
    assert code.carrier == 36000


def test_merges_and_trims():
    code = parse("space 50\npulse 100\npulse 20\nspace 5\nspace 5\npulse 1\nspace 9\n")
    assert code.durations == (120, 10, 1)


def test_round_trip_ir_ctl():
    code = parse("carrier 38000\npulse 1\nspace 2\npulse 3\n")
    assert parse(code.to_ir_ctl()) == code


@pytest.mark.parametrize("text", ["", "space 10\n", "pulse x\n", "foo 1\n", "pulse 0\n"])
def test_errors(text):
    with pytest.raises(IRCodeError):
        parse(text)

