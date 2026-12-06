from unittest.mock import AsyncMock, Mock

from autogod_code.config import Seat
from autogod_code.llm import Client


def test_unknown_seat_load_state_does_not_allow_a_wake(run_immediate):
    models = Mock()
    models.json.return_value = {"data": [{"id": "fixture"}]}
    transport = Mock()
    transport.get = AsyncMock(side_effect=[models, TimeoutError()])
    client = Client()
    client._http = transport
    seat = Seat("5070", "Test seat", "http://fixture.invalid/v1", may_wake=False)

    state = run_immediate(client.probe(seat))

    assert not client.usable(seat, state)
