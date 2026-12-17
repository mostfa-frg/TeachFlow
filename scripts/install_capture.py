"""Download multilingual speech weights on explicit installation, never during a lesson."""

from argparse import ArgumentParser
from pathlib import Path

from faster_whisper.utils import download_model

if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument(
        "--model", choices=["tiny", "base", "small", "medium"], default="small"
    )
    name = parser.parse_args().model
    dest = Path.home() / ".teachflow" / "models" / ("faster-whisper-" + name)
    dest.mkdir(parents=True, exist_ok=True)
    download_model(name, output_dir=str(dest))
    print(
        f"Add this line to .env and restart TeachFlow:\nTF_WHISPER_MODEL={dest.as_posix()}"
    )
