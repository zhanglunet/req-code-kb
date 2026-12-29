"""Copy the parts of docs/for-ai.md that the skills need into the skills.

An installed skill is only its own folder, so it cannot link to docs/.
Run this after changing docs/for-ai.md; tests/test_skills.py checks it.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "docs" / "for-ai.md"
SKILLS = ROOT / "plugins" / "reqkb" / "skills"
DOCS_URL = "https://github.com/zhanglunet/req-code-kb/blob/main/docs/"
NOTE = "<!-- 由 tools/skill_docs.py 从 docs/for-ai.md 生成，不要直接改这里。 -->\n\n"
# Copy: the section of the source it holds.
COPIES = {
    SKILLS / "reqkb-impact" / "references" / "json.md": "改代码之前先查",
    SKILLS / "reqkb-setup" / "references" / "setup.md": "接入",
}


def section(title: str) -> str:
    text = SOURCE.read_text(encoding="utf-8")
    # The section ends at the next heading, but "改代码之前" is one inside an example.
    body = re.search(rf"^## {re.escape(title)}\n.*?(?=^## (?!改代码之前$)|\Z)", text, re.S | re.M)[0]
    body = re.sub(r"\]\((?!https?://|#)([^)\s]+)\)", rf"]({DOCS_URL}\1)", body)
    return NOTE + body.removeprefix("#").rstrip() + "\n"


if __name__ == "__main__":
    for path, title in COPIES.items():
        path.parent.mkdir(exist_ok=True)
        path.write_text(section(title), encoding="utf-8")
        print(path.relative_to(ROOT))
