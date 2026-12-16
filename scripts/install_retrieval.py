"""Download public model weights once. No TeachFlow records are read."""

from pathlib import Path

from sentence_transformers import CrossEncoder, SentenceTransformer

root = Path.home() / ".teachflow" / "models"
root.mkdir(parents=True, exist_ok=True)
for var, cls, name in [
    (
        "TEACHFLOW_EMBEDDING_MODEL",
        SentenceTransformer,
        "intfloat/multilingual-e5-small",
    ),
    ("TEACHFLOW_RERANKER", CrossEncoder, "cross-encoder/mmarco-mMiniLMv2-L12-H384-v1"),
]:
    folder = root / name.split("/")[-1]
    cls(name, trust_remote_code=False).save_pretrained(str(folder))
    print(f"{var}={folder.as_posix()}")
