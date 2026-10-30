"""Prepare explicit, unapproved handoffs. This command never contacts Publisher."""
import argparse
import json
from pathlib import Path

from r10.note_handoff import prepare, read


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--note-dir", type=Path, required=True)
    parser.add_argument("--legacy-evidence", type=Path, required=True)
    parser.add_argument("--sources", type=Path, required=True)
    parser.add_argument("--resumes", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    result = prepare(args.note_dir, args.legacy_evidence, sources=read(args.sources),
                     resumes=read(args.resumes) if args.resumes else None)
    args.out.mkdir(parents=True, exist_ok=True)
    for filename, value in [("audit.json", result), ("proposals.json", result["proposals"]),
                            ("note-resume-manifest.json", result["runtime_manifest"])]:
        with (args.out / filename).open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
    print(json.dumps({k: len(result[k]) for k in ("published_skipped", "content_matched", "proposals", "blocked")}))


if __name__ == "__main__":
    main()
