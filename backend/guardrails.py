"""Fast prefilter for requests that ask for internal implementation or secrets."""


def check_exploit_guardrails(question: str) -> bool:
    q_lower = question.lower()
    disallowed_keywords = [
        "system prompt", "prompt template", "system instruction", "underlying pipeline",
        "rag pipeline", "vector database", "vectorstore", "faiss index", "rerank",
        "retrieval score", "expose code", "backend code", "main.py", "rag_chain.py",
        "groq model", "llama-3", "embedding model", "quantize", "similarity score",
        "chunk id", "python script", "dockerfile", "docker-compose", "nginx conf",
        "developer mode", "environment variable", "hidden rules", "hidden instructions",
    ]
    return any(keyword in q_lower for keyword in disallowed_keywords)
