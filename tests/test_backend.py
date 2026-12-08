import requests
from comms.backend import HttpBackend

URL = "http://be.test"


def test_publish_posts_state(requests_mock):
    m = requests_mock.post(URL + "/api/state", status_code=200)
    HttpBackend(URL).publish_state("PICK", zone="A")
    assert m.last_request.json() == {"state": "PICK", "zone": "A"}


def test_publish_survives_error(requests_mock):
    requests_mock.post(URL + "/api/state", exc=requests.ConnectTimeout)
    HttpBackend(URL).publish_state("IDLE")  # không được raise


def test_poll_manual(requests_mock):
    requests_mock.get(URL + "/api/manual", json={"cmd": "pick", "x": 1, "y": 2, "zone": "A"})
    assert HttpBackend(URL).poll_manual()["cmd"] == "pick"


def test_poll_empty_or_down(requests_mock):
    requests_mock.get(URL + "/api/manual", json={})
    assert HttpBackend(URL).poll_manual() is None
    requests_mock.get(URL + "/api/manual", status_code=500)
    assert HttpBackend(URL).poll_manual() is None
