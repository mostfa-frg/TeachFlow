"""Generate drafts from three pinned public Software Carpentry lessons on a local live server."""
import argparse
from collections import Counter
import json
from pathlib import Path
import subprocess
import tempfile
import time
from uuid import uuid4

import httpx

COURSES = {
    "python-novice-inflammation": "b5cd6be541383192446c193699513d54e153f3b7",
    "shell-novice": "ca0cbfc98da3a09db9a05465c40c005d10cf10cb",
    "sql-novice-survey": "1646a67295fd999eed6bd0a2096e6f0a477a7868",
}


def evaluate(client, root, name, revision):
    repo = root / name
    subprocess.run(["git","clone","-q","https://github.com/swcarpentry/"+name, str(repo)],check=True)
    subprocess.run(["git","-C",str(repo),"checkout","-q",revision],check=True)
    files = sorted((repo/"episodes").glob("*.md"))
    course = client.post("/courses",json={"name":"Evaluation · "+name}).raise_for_status().json()
    path = "/courses/"+course["id"]
    for file in files:
        client.post(path+"/materials",files={"file":(file.name,file.read_bytes(),"text/markdown")}).raise_for_status()
    start = time.monotonic()
    key = str(uuid4())
    result = client.post(path+"/planning-jobs",headers={"Idempotency-Key":key}).raise_for_status().json()
    while result["status"] in {"queued","running"}:
        time.sleep(2)
        result = client.get(path+"/planning-jobs/"+key).raise_for_status().json()
    attempts = client.get(path+"/planning-jobs/"+key+"/attempts").raise_for_status().json()
    stages = Counter(r["stage"] for r in attempts)
    record = dict(course=name,revision=revision,files=len(files),elapsed_seconds=round(time.monotonic()-start,2),
                  first_try_valid=result["status"]=="done" and bool(stages) and max(stages.values())==1,
                  retries=sum(n-1 for n in stages.values()), instructor_sessions_edited=None,
                  job=result,attempts=attempts)
    if result["status"]=="done":
        draft = client.get("/roadmaps/"+result["roadmap_id"]).raise_for_status().json()
        record["uncited_sessions"] = [s["title"] for s in draft["sessions"] if not s["supporting_chunk_ids"]]
        record["goals_for_manual_review"] = [g for s in draft["sessions"] for g in s["learning_objectives"]
            if len(g.split())<4 or g.lower().startswith(("understand","know","learn about"))]
    return record


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    with httpx.Client(base_url="http://127.0.0.1:8000/api/v1",timeout=60,trust_env=False) as client:
        probe=client.get("/assistant/models").raise_for_status()
        if probe.headers.get("X-TeachFlow-Demo")=="recorded":
            raise SystemExit("Start the live server before evaluating.")
        with tempfile.TemporaryDirectory() as root, args.output.open("x",encoding="utf-8") as out:
            for name,revision in COURSES.items():
                row=evaluate(client,Path(root),name,revision)
                print(json.dumps(row,ensure_ascii=False),file=out,flush=True)
                print(name,row["job"]["status"],flush=True)
