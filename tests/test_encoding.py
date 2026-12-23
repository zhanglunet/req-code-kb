"""Old Chinese files saved as GBK must stay searchable; what cannot be
decoded must be reported, not guessed.

    python3 tests/test_encoding.py
"""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from reqkb.parse import decode_text, parse_file  # noqa: E402

GUIDE = "# 授权方案\n\n## 审批流程\n\n授权申请提交后，由部门负责人审批，审批通过才能开通。\n"
CODE = '# -*- coding: gbk -*-\ndef approve(req):\n    """审批授权申请"""\n    return req\n'
REQ = "# 授权需求\n\n说明授权申请的审批流程。\n"


class EncodingTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "source"
        self.repo.mkdir()

    def build(self, req):
        path = self.root / "request.md"
        path.write_bytes(req)
        return subprocess.run(
            [sys.executable, "-m", "reqkb", "build", "--repo", str(self.repo),
             "--req", str(path), "--kb", str(self.root / "kb"), "--yes"],
            cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
            timeout=30)

    def test_gbk_files_are_decoded(self):
        for text in (GUIDE, CODE, REQ):
            self.assertEqual(decode_text(text.encode("gbk")), (text, True))
        path = self.repo / "a.py"
        path.write_bytes(CODE.encode("gbk"))
        info = parse_file("a.py", str(path))
        self.assertIn("approve", info.symbols)
        self.assertIn("审批授权申请", info.text)

    def test_utf8_is_never_reinterpreted(self):
        self.assertEqual(decode_text(GUIDE.encode()), (GUIDE, True))
        self.assertEqual(decode_text(CODE.encode("utf-8-sig")), (CODE, True))
        # One bad byte must not turn a whole UTF-8 file into other characters.
        text, ok = decode_text(GUIDE.encode() + b"\xff\n")
        self.assertFalse(ok)
        self.assertTrue(text.startswith(GUIDE))

    def test_other_encodings_are_not_taken_for_gbk(self):
        for text, encoding in (
            ("Un café à la crème, déjà goûté par l'élève.\n", "latin-1"),
            ("Größe und Übergröße für Mädchen\n", "latin-1"),
            ("授權申請提交後，由部門負責人審批，審批通過才能開通。\n", "big5"),
            ("承認の流れを説明するドキュメントです。\n", "shift_jis"),
        ):
            self.assertFalse(decode_text(text.encode(encoding))[1], encoding)

    def test_build_finds_gbk_document_and_reports_undecodable_one(self):
        (self.repo / "方案.md").write_bytes(GUIDE.encode("gbk"))
        (self.repo / "menu.md").write_bytes("# Menu\n\ncafé à la crème\n".encode("latin-1"))
        for i in range(3):
            (self.repo / f"other{i}.md").write_text(f"# 其他 {i}\n\n天气记录\n", encoding="utf-8")
        for encoding in ("utf-8", "gbk"):  # the requirement itself may be GBK too
            result = self.build(REQ.encode(encoding))
            self.assertEqual(result.returncode, 0, result.stderr)
            index = json.loads((self.root / "kb/index.json").read_text(encoding="utf-8"))
            self.assertEqual(index["request"]["files"][0], "方案.md")
            page = (self.root / "kb/requirements/request.md").read_text(encoding="utf-8")
            self.assertIn("说明授权申请的审批流程", page)
            self.assertIn("无法识别编码", result.stderr)
            self.assertIn("menu.md", result.stderr)
            self.assertNotIn("方案.md", result.stderr)

    def test_undecodable_requirement_is_refused(self):
        (self.repo / "a.md").write_text(GUIDE, encoding="utf-8")
        result = self.build("Un café à la crème\n".encode("latin-1"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("UTF-8", result.stderr)
        self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
