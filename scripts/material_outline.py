"""Source-linked outline for the offline empty demo. No model calls."""
import re
from pathlib import Path

from app.schemas import RoadmapProposal


def outline(context):
    course = context["course"]
    goals = course["learning_goals"] or [f"Apply {course['name']} in a worked example"]
    topic = dict(id="course", title=course["name"][:200], description=course["description"] or course["name"], learning_objectives=goals[:20])
    duration = next((g["session_duration_minutes"] for g in context["groups"] if g["session_duration_minutes"]), 60)
    sessions = []
    warnings = ["Offline outline from your inputs. Review the session order and objectives before approval."]
    for material in reversed(context["materials"]):
        passages = [c for c in context["chunks"] if c["material_id"] == material["id"]]
        for chunk in passages[:5]:
            lines = [line.strip() for line in chunk["text"].splitlines() if line.strip()]
            if not lines:
                continue
            title = re.sub(r"^#{1,6}\s*", "", lines[0]).strip()[:120] or Path(material["filename"]).stem
            description = " ".join(lines[1:])[:700] or lines[0][:700]
            sessions.append(dict(id=f"passage-{chunk['id']}", topic_id="course", title=title,
                sequence_index=len(sessions)+1, duration_minutes=min(duration,720), description=description,
                learning_objectives=[f"Explain {title} using the example in {material['filename']}."],
                supporting_material_ids=[material["id"]], supporting_chunk_ids=[chunk["id"]]))
        if len(passages)>5:
            warnings.append(f"{material['filename']}: first five passages included in this offline outline.")
    if not sessions:
        for i, goal in enumerate(goals[:20], 1):
            sessions.append(dict(id=f"goal-{i}", topic_id="course", sequence_index=i, title=goal[:200],
                learning_objectives=[goal], description=course["description"] or goal, duration_minutes=min(duration,720)))
    edges = [dict(from_session_id=b["id"], to_session_id=a["id"], edge_type="extends",
                  note="Suggested reading order; review this link.") for a,b in zip(sessions,sessions[1:])]
    return RoadmapProposal(topics=[topic], sessions=sessions, session_edges=edges, warnings=warnings[:30])
