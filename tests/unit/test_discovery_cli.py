"""Discovery output, failure messages, and HTTP client cleanup."""

import sys
from unittest.mock import Mock

import httpx
import pytest

from user import main as cli


@pytest.mark.parametrize("reply,output,error", [
    ([], "No robots are currently available.\n", None),
    (
        [{"robot_id": "robot_001", "online": True},
         {"robot_id": "robot_002", "online": True}],
        "ROBOT ID\tSTATUS\nrobot_001\tonline\nrobot_002\tonline\n",
        None,
    ),
    (httpx.ConnectError("offline"), "", "Cloud Service unavailable"),
    ({"unexpected": "response"}, "", "Cloud Service returned an invalid robot list"),
])
def test_list_output_and_client_cleanup(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    reply: object, output: str, error: str | None,
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/robots"
        if isinstance(reply, Exception):
            raise reply
        return httpx.Response(200, json=reply)

    client = httpx.Client(
        base_url="http://cloud:8000", transport=httpx.MockTransport(respond)
    )
    constructor = Mock(return_value=client)
    monkeypatch.setattr(cli.httpx, "Client", constructor)
    monkeypatch.setattr(sys, "argv", [
        "user.main", "--cloud-url", "http://cloud:8000", "list"
    ])
    if error is None:
        cli.main()
    else:
        with pytest.raises(SystemExit) as exit_error:
            cli.main()
        assert exit_error.value.code == 1

    captured = capsys.readouterr()
    assert captured.out == output
    if error is None:
        assert captured.err == ""
    else:
        assert error in captured.err
    assert client.is_closed
    assert constructor.call_args.kwargs["timeout"] == httpx.Timeout(2.0)
