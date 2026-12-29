"""Pack each skill as a zip that can be uploaded on the Claude website.

    python tools/package_skills.py dist/skills

The zip holds one folder with the name of the skill, as the upload expects.
"""
import sys
import zipfile
from pathlib import Path

SKILLS = Path(__file__).resolve().parent.parent / "plugins" / "reqkb" / "skills"


def pack(out: Path) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    made = []
    for skill in sorted(path.parent for path in SKILLS.glob("*/SKILL.md")):
        target = out / f"{skill.name}.zip"
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(skill.rglob("*")):
                if path.is_file():
                    archive.write(path, path.relative_to(SKILLS).as_posix())
        made.append(target)
    return made


if __name__ == "__main__":
    for path in pack(Path(sys.argv[1])):
        print(path)
