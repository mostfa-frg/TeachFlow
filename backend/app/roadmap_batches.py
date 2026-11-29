"""Split roadmap evidence without losing passage identities or local graph links."""
import hashlib
import json


from app.graph import session_edges
from app.schemas import RoadmapProposal


def passage_batches(chunks, byte_budget):
    batch = []
    used = 0
    for chunk in chunks:
        size = len(json.dumps(chunk, ensure_ascii=False).encode("utf-8"))
        if batch and used + size > byte_budget:
            yield batch
            batch, used = [], 0
        batch.append(chunk)
        used += size
    if batch or not chunks:
        yield batch


def subdivide(batch):
    if len(batch) > 1:
        middle = len(batch) // 2
        return batch[:middle], batch[middle:]
    if batch and len(batch[0]["text"]) > 256:
        passage = batch[0]
        text = passage["text"]
        middle = len(text) // 2
        return [dict(passage, text=text[:middle])], [dict(passage, text=text[middle:], offset=passage.get("offset", 0) + middle)]
    return None


def combine(parts):
    if len(parts) == 1:
        return parts[0][1]
    topics, sessions, edges, dependencies, warnings = [], [], [], [], []
    for passages, part in parts:
        first = passages[0]
        anchor = f"{first['id']}/{first.get('offset',0)}"
        def stable(key):
            return "batch-" + hashlib.sha256(f"{anchor}/{key}".encode()).hexdigest()[:32]
        # Independent model calls may return the same local identifiers.
        topic_ids = {t.id: stable(t.id) for t in part.topics}
        session_ids = {s.id: stable(s.id) for s in part.sessions}
        for t in part.topics:
            topics.append(t.model_copy(update={"id":topic_ids[t.id]}))
        for s in part.sessions:
            sessions.append(s.model_copy(update=dict(id=session_ids[s.id], topic_id=topic_ids[s.topic_id],
                topic_ids=[topic_ids[t] for t in s.topic_ids])))
        for e in session_edges(part):
            edges.append(e.model_copy(update=dict(from_session_id=session_ids[e.from_session_id],
                                                  to_session_id=session_ids[e.to_session_id])))
        for d in part.dependencies:
            dependencies.append(d.model_copy(update=dict(prerequisite_topic_id=topic_ids[d.prerequisite_topic_id],
                                                         dependent_topic_id=topic_ids[d.dependent_topic_id])))
        warnings.extend(part.warnings)
    warnings.insert(0, f"Generated in {len(parts)} sections. Review topic overlap and prerequisites between sections.")
    return RoadmapProposal(topics=topics, sessions=sessions, dependencies=dependencies,
                           session_edges=edges, warnings=list(dict.fromkeys(warnings))[:30])
