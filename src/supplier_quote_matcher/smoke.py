"""Smoke test: checks the configuration, the chat model and the embedding model end to end."""

from langchain.chat_models import init_chat_model
from langchain_openai import OpenAIEmbeddings

from supplier_quote_matcher.config import get_settings


def main() -> None:
    settings = get_settings()
    api_key = settings.openai_api_key.get_secret_value()

    model = init_chat_model(settings.chat_model, api_key=api_key)
    reply = model.invoke("Reply with exactly: OK")
    print("chat:", reply.content)

    embeddings = OpenAIEmbeddings(model=settings.embedding_model, api_key=api_key)
    vector = embeddings.embed_query("stainless steel bolt M8")
    print("embedding dimensions:", len(vector))


if __name__ == "__main__":
    main()
