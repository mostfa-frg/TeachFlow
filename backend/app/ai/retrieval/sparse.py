"""Deterministic BM25-style sparse vectors for Qdrant lexical retrieval."""

import hashlib
import math
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass

TOKEN_PATTERN = re.compile(r"[^\W_]+", re.UNICODE)
MAX_INDEX = 2_147_483_647

STOPWORDS = {
    # English
    "the", "a", "an", "and", "or", "but", "if", "then", "else", "of", "to", "in",
    "on", "at", "for", "from", "by", "with", "is", "are", "was", "were", "be",
    "been", "being", "it", "its", "this", "that", "these", "those", "as", "do",
    "does", "did", "can", "could", "should", "would", "will", "i", "you", "we",
    "they", "he", "she", "my", "our", "your", "their",
    # Arabic
    "في", "من", "على", "الى", "إلى", "عن", "مع", "هذا", "هذه", "ذلك", "التي",
    "الذي", "و", "او", "أو", "ثم", "ما", "هو", "هي", "ان", "أن", "كان", "كانت",
}


def normalize(value: str) -> str:
    value = unicodedata.normalize("NFKC", value or "").casefold()
    value = re.sub(r"[\u064b-\u065f\u0670\u0640]", "", value)
    return value.translate(str.maketrans("أإآى", "اااي"))


def tokenize(value: str) -> list[str]:
    tokens = TOKEN_PATTERN.findall(normalize(value))
    return [token for token in tokens if token not in STOPWORDS and (len(token) >= 2 or token.isdigit())]


def token_index(token: str) -> int:
    digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "big") % MAX_INDEX


@dataclass(frozen=True)
class SparseVectorData:
    indices: list[int]
    values: list[float]

    def as_tuple(self) -> tuple[list[int], list[float]]:
        return self.indices, self.values


class BM25SparseEncoder:
    """TF saturation + length normalization with in-process document-frequency IDF."""

    def __init__(self, k1: float = 1.5, b: float = 0.75, average_length: float = 80.0) -> None:
        self.k1 = k1
        self.b = b
        self.average_length = average_length
        self.doc_count = 0
        self.total_length = 0
        self.document_frequency: dict[str, int] = defaultdict(int)

    @property
    def average_doc_length(self) -> float:
        if self.doc_count <= 0:
            return self.average_length
        return max(1.0, self.total_length / self.doc_count)

    def idf(self, token: str) -> float:
        if self.doc_count <= 0:
            return 1.0
        df = self.document_frequency.get(token, 0)
        return math.log(1.0 + (self.doc_count - df + 0.5) / (df + 0.5))

    def observe(self, text: str) -> list[str]:
        tokens = tokenize(text)
        self.doc_count += 1
        self.total_length += len(tokens)
        for token in set(tokens):
            self.document_frequency[token] += 1
        return tokens

    def encode_document(self, text: str, *, observe: bool = True) -> SparseVectorData:
        tokens = self.observe(text) if observe else tokenize(text)
        if not tokens:
            return SparseVectorData([], [])
        counts = Counter(tokens)
        average = self.average_doc_length
        length = len(tokens)
        weights: dict[int, float] = defaultdict(float)
        for token, frequency in counts.items():
            index = token_index(token)
            numerator = frequency * (self.k1 + 1.0)
            denominator = frequency + self.k1 * (1.0 - self.b + self.b * length / average)
            weights[index] += self.idf(token) * (numerator / denominator)
        indices = sorted(weights)
        return SparseVectorData(indices, [round(weights[index], 6) for index in indices])

    def encode_query(self, text: str) -> SparseVectorData:
        tokens = tokenize(text)
        if not tokens:
            return SparseVectorData([], [])
        counts = Counter(tokens)
        weights: dict[int, float] = defaultdict(float)
        for token, frequency in counts.items():
            index = token_index(token)
            weights[index] += self.idf(token) * frequency
        indices = sorted(weights)
        return SparseVectorData(indices, [round(weights[index], 6) for index in indices])

    def state(self) -> dict[str, float | int]:
        return {
            "doc_count": self.doc_count,
            "total_length": self.total_length,
            "vocabulary": len(self.document_frequency),
        }
