# src/supplier_quote_matcher/lc_retriever.py
"""A LangChain retriever over the hand-written SQL path.

Keeps the schema, the query and the exhaustive search; gains the Runnable
interface that LangGraph nodes and agents consume. The framework's value here
is the interface, not the retrieval -- so take the interface and nothing else.
"""

from typing import Any

from langchain_core.documents import Document
from langchain_core.retrievers import BaseRetriever

from .retrieve import embed_queries, search_vector


class CatalogueRetriever(BaseRetriever):
    conn: Any
    client: Any
    embedding_model: str
    variant: str = "B"
    k: int = 10

    def _get_relevant_documents(
        self, query: str, *, run_manager=None
    ) -> list[Document]:
        qvec = embed_queries(self.conn, [query], self.client, self.embedding_model)[
            query
        ]
        return [
            Document(
                page_content=query,
                metadata={"code": c.code, "similarity": c.similarity, "path": c.path},
            )
            for c in search_vector(
                self.conn, qvec, self.variant, self.embedding_model, self.k
            )
        ]
