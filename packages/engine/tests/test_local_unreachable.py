"""A request to an Ollama server that cannot be reached is a failed request on its
audit row, streamed or not."""
import httpx
import pytest

from tests.test_provider_error_path import gateway  # noqa: F401


class Refused:
    """A stream whose connection is refused."""

    async def __aenter__(self):
        raise httpx.ConnectError("connection refused")

    async def __aexit__(self, *exc):
        return False


@pytest.mark.parametrize("stream", [False, True], ids=["whole", "streamed"])
def test_an_unreachable_ollama_is_an_error_on_the_row(gateway, stream):  # noqa: F811
    g = gateway(200, {}, raises=httpx.ConnectError("connection refused"))
    g.upstream.stream = lambda *args, **kwargs: Refused()
    r = g.client.post("/v1/chat/completions",
                      json={"model": "ollama/llama3.2", "messages": [{"role": "user", "content": "hello"}],
                            "stream": stream},
                      headers={"Authorization": "Bearer oxy_live_test"})
    [row] = g.rows
    assert (row["status"], row["cost"]) == ("error", 0)
    assert "11434" not in r.text  # the server's address is not the caller's business
