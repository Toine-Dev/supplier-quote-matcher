"""The batch scripts embed, evaluate and smoke must time-limit their OpenAI calls like the
API does: 60 s and 2 retries. Without a limit a stuck request waits 600 s (openai's
default), or forever when LangChain passes timeout=None explicitly.

Each test builds the real client, stops main() before any network or database call,
and checks the client that was built. No API key is read and no request is sent."""

from types import SimpleNamespace

import openai
import pytest

from supplier_quote_matcher import embed, evaluate, smoke

# The audited values, written out: not read from extract, so changing the constant
# there cannot make these tests pass on its own.
TIMEOUT_S = 60
MAX_RETRIES = 2


class Stop(Exception):
    """Raised by a patched step to end main() before any I/O."""


def stop(*_args, **_kwargs):
    raise Stop


@pytest.fixture(autouse=True)
def fake_settings(monkeypatch):
    # Environment variables take precedence over .env, so the real key is never read.
    monkeypatch.setenv("OPENAI_API_KEY", "test-not-a-key")
    monkeypatch.setenv("POSTGRES_PASSWORD", "test-not-a-password")


@pytest.fixture
def built_clients(monkeypatch):
    """Every openai.OpenAI built during the test, whatever route built it."""
    built = []
    original = openai.OpenAI.__init__

    def spy(self, *args, **kwargs):
        original(self, *args, **kwargs)
        built.append(self)

    monkeypatch.setattr(openai.OpenAI, "__init__", spy)
    return built


def assert_limited(client):
    assert client.timeout == TIMEOUT_S
    assert client.max_retries == MAX_RETRIES


def test_embed_client_is_time_limited(monkeypatch, built_clients):
    monkeypatch.setattr(embed, "connect", stop)  # the first I/O after the client
    with pytest.raises(Stop):
        embed.main()
    assert len(built_clients) == 1, "embed.main() built no client before connecting"
    assert_limited(built_clients[0])


def test_evaluate_client_is_time_limited(monkeypatch, built_clients):
    monkeypatch.setattr(evaluate, "load_lines", stop)  # the first I/O after the client
    with pytest.raises(Stop):
        evaluate.main()
    assert len(built_clients) == 1, "evaluate.main() built no client before loading"
    assert_limited(built_clients[0])


def test_smoke_chat_client_is_time_limited(monkeypatch):
    built = []
    real = smoke.init_chat_model

    def capture(*args, **kwargs):
        built.append(real(*args, **kwargs))
        raise Stop  # before model.invoke()

    monkeypatch.setattr(smoke, "init_chat_model", capture)
    with pytest.raises(Stop):
        smoke.main()
    assert len(built) == 1
    assert_limited(built[0].root_client)  # the client LangChain actually uses


def test_smoke_embedding_client_is_time_limited(monkeypatch):
    built = []
    real = smoke.OpenAIEmbeddings
    chat = SimpleNamespace(invoke=lambda _prompt: SimpleNamespace(content="OK"))

    def capture(*args, **kwargs):
        built.append(real(*args, **kwargs))
        raise Stop  # before embed_query()

    monkeypatch.setattr(smoke, "init_chat_model", lambda *a, **k: chat)
    monkeypatch.setattr(smoke, "OpenAIEmbeddings", capture)
    with pytest.raises(Stop):
        smoke.main()
    assert len(built) == 1
    assert_limited(built[0].client._client)  # the openai.OpenAI underneath
