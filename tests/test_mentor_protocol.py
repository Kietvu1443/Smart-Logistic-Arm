import pytest

from comms.mentor_session import Event, MentorSession, ProtocolError, encode_waypoints, job_command
from sim.mentor_transcript import MentorTranscript


TOKEN = "a" * 32
LIMITS = ((0, 180),) * 5 + ((50, 150),)
POSE = (90, 70, 180, 55, 82, 50)


def test_fragmentation_and_legacy_events_do_not_look_correlated():
    link = MentorTranscript(b"LOG:test\r\nRUN_START:1\r\nDO", b"NE\r\nACCEPT:",
                            f"{TOKEN}\nCOMPLETE:{TOKEN}\n".encode())
    session = MentorSession(link)
    assert [evt.kind for evt in session.receive()[0]] == ["TELEMETRY", "LEGACY_MOTION"]
    assert session.receive() == ([Event("LEGACY_MOTION", detail="DONE")], False)
    assert session.receive() == ([Event("ACCEPT", TOKEN), Event("COMPLETE", TOKEN)], False)
    assert session.receive() == ([], True)


def test_sensor_and_scale_events():
    link = MentorTranscript(f"DETECT:{TOKEN}\nWEIGHT:{TOKEN}:230.5\nCLEAR:{TOKEN}\n".encode())
    assert MentorSession(link).receive()[0] == [
        Event("DETECT", TOKEN), Event("WEIGHT", TOKEN, "230.5"), Event("CLEAR", TOKEN),
    ]


@pytest.mark.parametrize("data", [b"COMPLETE:\n", b"ACCEPT\n", b"x" * 1025, b"LOG:\xff\n"])
def test_invalid_framing_and_correlation_rejected(data):
    with pytest.raises(ProtocolError):
        MentorSession(MentorTranscript(data)).receive()


def test_whole_script_is_validated_before_encoding():
    script = encode_waypoints([POSE], LIMITS)
    assert job_command(TOKEN, "PICK", script) == f"JOB:{TOKEN}:PICK:90,70,180,55,82,50\n".encode()
    for invalid in ((), (POSE[:-1],), (POSE[:-1] + (49,),), (POSE[:-1] + (True,),)):
        with pytest.raises(ProtocolError):
            encode_waypoints(invalid, LIMITS)
    with pytest.raises(ProtocolError):
        job_command(TOKEN, "PICK", encode_waypoints([(180,) * 5 + (150,)] * 30, LIMITS))


def test_short_serial_write_is_a_link_error():
    class ShortWrite(MentorTranscript):
        def write(self, data):
            return len(data) - 1

    with pytest.raises(OSError, match="incomplete"):
        MentorSession(ShortWrite()).send(b"test\n")
