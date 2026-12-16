"""Local previews and source locations for instructor-supplied files."""

import csv
import io
import re
from datetime import datetime, timedelta

from pydantic import ValidationError

from app.schemas import GroupCreate

CODE_TYPES = {".py", ".js", ".ts", ".java", ".json"}
DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
DAY_CODES = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]


def passage_spans(body, size, fences=()):
    start = 0
    overlap = min(200, size // 4)
    while start < len(body):
        end = min(start + size, len(body))
        if end < len(body):
            window = body[start:end]
            for pattern in (r"\n\s*\n", r"[.!?؟]\s+", r"\n"):
                breaks = [m.end() for m in re.finditer(pattern, window) if m.end() >= size // 2]
                if breaks:
                    end = start + breaks[-1]
                    break
            for left,right in fences:
                if left < end < right and right-left <= size:
                    end = left if left > start + overlap else right
                    break
        if body[start:end].strip():
            yield start, end
        if end == len(body):
            break
        following = max(start+1, end-overlap)
        start = next((right for left,right in fences if left < following < right and right<=end), following)


def markdown_sections(body):
    heading, start, offset = "Document", 0, 0
    fence, fences = None, []
    for line in body.splitlines(keepends=True):
        marker = re.match(r" {0,3}(`{3,}|~{3,})", line)
        if fence:
            if marker and marker[1].startswith(fence) and not line[marker.end():].strip():
                fences.append((opened-start,offset+len(line)-start))
                fence = None
        elif marker:
            fence, opened = marker[1], offset
        elif line.startswith("#"):
            yield heading, start, offset, fences
            heading, start, fences = line.strip("# \r\n")[:120] or "Document", offset, []
        offset += len(line)
    if fence:
        fences.append((opened-start,len(body)-start))
    yield heading, start, len(body), fences


def document_chunks(text, extension, size=1600):
    if extension in CODE_TYPES:
        starts=[]
        if extension==".py":
            import ast
            try:
                starts=[min([n.lineno]+[d.lineno for d in n.decorator_list]) for n in ast.parse(text).body
                        if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef))]
            except (SyntaxError,ValueError,RecursionError):
                pass
        elif extension != ".json":
            starts=[i for i,line in enumerate(text.splitlines(),1)
                    if re.match(r"^(?:export |public |abstract |async |default )*(?:class|function|interface|enum)\s",line)]
        if starts:
            lines=text.splitlines(keepends=True)
            boundaries=sorted({1,*starts,len(lines)+1})
            for first,last in zip(boundaries,boundaries[1:]):
                block="".join(lines[first-1:last-1])
                for a,b in passage_spans(block,size):
                    lo=first+block.count("\n",0,a)
                    hi=first+block.count("\n",0,b-1)
                    yield f"Lines {lo}–{hi}",block[a:b]
            return
    if extension == ".md":
        for heading, offset, limit, fences in markdown_sections(text):
            for a,b in passage_spans(text[offset:limit], size, fences):
                first = text.count("\n",0,offset+a)+1
                last = text.count("\n",0,offset+b-1)+1
                yield f"{heading}, lines {first}–{last}", text[offset+a:offset+b]
    else:
        for page, body in enumerate(text.split("\f") if extension == ".pdf" else [text],1):
            for a,b in passage_spans(body,size):
                prefix = f"Page {page}, chars" if extension == ".pdf" else "Chars"
                yield f"{prefix} {a}–{b}", body[a:b]


def csv_rows(body):
    reader = csv.DictReader(io.StringIO(body.lstrip("\ufeff")))
    required = {"name", "weekday", "start_time", "duration_minutes", "start_date"}
    if not required <= set(reader.fieldnames or []):
        raise ValueError("CSV header must include " + ", ".join(sorted(required)))
    for line, row in enumerate(reader, 2):
        try:
            group = GroupCreate(
                name=row["name"],
                weekday=row["weekday"].strip().title(),
                start_time=row["start_time"],
                start_date=row["start_date"],
                session_duration_minutes=row["duration_minutes"],
            )
            yield line, group, None
        except (ValidationError, ValueError, AttributeError) as exc:
            yield line, None, str(exc).split(" [type=")[0][:300]


def calendar_stamp(value):
    for fmt in ("%Y%m%dT%H%M%S", "%Y%m%dT%H%M"):
        try:
            return datetime.strptime(value.removesuffix("Z"), fmt)
        except ValueError:
            continue
    raise ValueError("Expected a timed DTSTART and DTEND.")


def parse_event(fields):
    name = fields.get("SUMMARY", "").replace("\\,", ",")
    start, end = (calendar_stamp(fields.get(k, "")) for k in ("DTSTART", "DTEND"))
    duration = int((end - start).total_seconds() / 60)
    rule = (
        dict(item.split("=", 1) for item in fields["RRULE"].split(";"))
        if fields.get("RRULE")
        else {}
    )
    if rule and (
        rule.get("FREQ") != "WEEKLY"
        or rule.get("INTERVAL", "1") != "1"
        or set(rule) - {"FREQ", "BYDAY", "INTERVAL"}
    ):
        raise ValueError(
            "Only unbounded weekly recurrences with optional BYDAY are supported. Enter other schedules manually."
        )
    weekdays = rule.get("BYDAY", DAY_CODES[start.weekday()]).split(",")
    for day in weekdays:
        if day not in DAY_CODES:
            raise ValueError("Invalid weekly BYDAY.")
        begins = start.date() + timedelta(
            days=(DAY_CODES.index(day) - start.weekday()) % 7
        )
        yield GroupCreate(
            name=name if len(weekdays) == 1 else f"{name} · {day}",
            weekday=DAYS[DAY_CODES.index(day)],
            start_time=start.time().strftime("%H:%M"),
            start_date=begins,
            session_duration_minutes=duration,
            schedule_description="Weekly" if rule else "One-time event",
        )


def calendar_preview(body, extension):
    groups, errors = [], []
    if extension == ".csv":
        for line, group, error in csv_rows(body):
            if error:
                errors.append(dict(row=line, message=error))
            else:
                groups.append(group)
    elif extension == ".ics":
        fields = None
        for line, raw in enumerate(re.sub(r"\r?\n[ \t]", "", body).splitlines(), 1):
            if raw == "BEGIN:VEVENT":
                fields, first = {}, line
            elif raw == "END:VEVENT" and fields is not None:
                try:
                    groups.extend(list(parse_event(fields)))
                except ValueError as exc:
                    errors.append(dict(row=first, message=str(exc)[:300]))
                fields = None
            elif fields is not None and ":" in raw:
                key, value = raw.split(":", 1)
                fields[key.split(";")[0]] = value
        if fields is not None:
            errors.append(dict(row=first, message="Missing END:VEVENT."))
        if not groups and not errors:
            raise ValueError("No VEVENT records found.")
    else:
        raise ValueError("Choose an ICS or CSV file.")
    return dict(groups=groups, errors=errors)


def index_legacy_exports(db, course_id, material_dir):
    """Recover legacy text exports once, retaining their original character offsets."""
    from pathlib import Path

    from sqlalchemy import select
    from sqlalchemy.exc import IntegrityError

    from app.models import Material, MaterialChunk

    rows = db.scalars(
        select(Material).where(
            Material.course_id == course_id,
            Material.extracted_name.is_not(None),
            ~Material.chunks.any(),
        )
    )
    changed = False
    for material in rows:
        name = material.extracted_name
        if Path(name).name != name:
            continue
        path = material_dir / name
        if not path.is_file():
            continue
        parts = document_chunks(path.read_text(encoding="utf-8"), ".txt")
        try:
            with db.begin_nested():
                db.add_all(
                    [
                        MaterialChunk(
                            material_id=material.id, position=i, locator=loc, text=part
                        )
                        for i, (loc, part) in enumerate(parts)
                    ]
                )
            changed = True
        except IntegrityError:
            # Another request indexed this file first.
            continue
    if changed:
        db.commit()
