"""Only rasterize low-text pages. Run the PDF renderer outside FastAPI threads."""

import os
import re
import subprocess
import sys
from time import monotonic


def recognize(path, number):
    proc = subprocess.run(
        [sys.executable, os.path.abspath(__file__), str(path), str(number)],
        capture_output=True,
        timeout=12,
        check=True,
    )
    return (
        subprocess.run(
            ["tesseract", "stdin", "stdout", "-l", os.getenv("TF_OCR_LANG", "eng")],
            input=proc.stdout,
            capture_output=True,
            timeout=15,
            check=True,
        )
        .stdout.decode("utf8")
        .strip()
    )


def enrich(path, pages):
    threshold = int(os.getenv("TF_OCR_WORDS", "12"))
    remaining = int(os.getenv("TF_OCR_PAGES", "20"))
    deadline = monotonic() + 60
    missing = 0
    for n, native in enumerate(pages):
        words = len(re.findall(r"\w+", native))
        if words >= threshold:
            continue
        if remaining > 0 and monotonic() < deadline:
            remaining -= 1
            try:
                candidate = recognize(path, n)
                if len(re.findall(r"\w+", candidate)) > words:
                    pages[n] = candidate
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
        missing += not pages[n].strip()
    return missing


if __name__ == "__main__":
    import pymupdf

    with pymupdf.open(sys.argv[1]) as doc:
        page = doc[int(sys.argv[2])]
        scale = min(3, 3000 / max(page.rect.width, page.rect.height))
        sys.stdout.buffer.write(
            page.get_pixmap(
                matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csGRAY
            ).tobytes("png")
        )
