"""Create a private local configuration. Never rewrite an existing .env."""

from pathlib import Path
from secrets import token_urlsafe
from cryptography.fernet import Fernet

root = Path(__file__).resolve().parents[1]
models = Path.home() / ".teachflow" / "models"
config = (root / ".env.example").read_text(encoding="utf8")
pw = token_urlsafe(32)
for key, value in {
    "POSTGRES_PASSWORD": pw,
    "TEACHFLOW_INVITE": token_urlsafe(32),
    "TEAMS_TOKEN_KEY": Fernet.generate_key().decode(),
    "TEACHFLOW_EMBEDDING_MODEL": (models / "multilingual-e5-small").as_posix(),
    "TEACHFLOW_RERANKER": (models / "mmarco-mMiniLMv2-L12-H384-v1").as_posix(),
}.items():
    config = config.replace(key + "=\n", key + "=" + value + "\n")
with (root / ".env").open("x", encoding="utf8") as handle:
    handle.write(config.replace("CHANGE_ME", pw))
print("Created .env. Use TEACHFLOW_INVITE there to register locally.")
