"""DownloadNamingTests.swift の移植。"""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from multimuse.core.download_naming import unique_destination


class DownloadNamingTests(unittest.TestCase):
    def make_dir(self) -> Path:
        d = Path(tempfile.mkdtemp(prefix="mm-naming-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        return d

    def test_no_conflict(self) -> None:
        url = unique_destination(self.make_dir(), "report.pdf", lambda p: False)
        self.assertEqual(url.name, "report.pdf")

    def test_single_conflict(self) -> None:
        existing = {"report.pdf"}
        url = unique_destination(self.make_dir(), "report.pdf",
                                 lambda p: p.name in existing)
        self.assertEqual(url.name, "report (1).pdf")

    def test_multiple_conflicts(self) -> None:
        existing = {"report.pdf", "report (1).pdf", "report (2).pdf"}
        url = unique_destination(self.make_dir(), "report.pdf",
                                 lambda p: p.name in existing)
        self.assertEqual(url.name, "report (3).pdf")

    def test_no_extension(self) -> None:
        existing = {"archive"}
        url = unique_destination(self.make_dir(), "archive",
                                lambda p: p.name in existing)
        self.assertEqual(url.name, "archive (1)")

    def test_dotfile_and_empty(self) -> None:
        existing = {".hidden"}
        url = unique_destination(self.make_dir(), ".hidden",
                                 lambda p: p.name in existing)
        self.assertEqual(url.name, ".hidden (1)", "先頭ドットは拡張子として扱わない")
        url2 = unique_destination(self.make_dir(), "", lambda p: False)
        self.assertEqual(url2.name, "download")

    def test_destination_inside_directory(self) -> None:
        directory = self.make_dir()
        url = unique_destination(directory, "a.txt", lambda p: False)
        self.assertTrue(str(url).startswith(str(directory)))
        self.assertTrue(url.name == "a.txt")

    def test_path_separators_stripped(self) -> None:
        directory = self.make_dir()
        url = unique_destination(directory, "evil/dir/report.pdf", lambda p: False)
        self.assertEqual(url.name, "report.pdf")
        self.assertTrue(str(url).startswith(str(directory)),
                       "suggestedFilename にパス区切りがあっても dir 外へ出ない")
        absolute = unique_destination(directory, "/etc/passwd", lambda p: False)
        self.assertEqual(absolute.name, "passwd")
        self.assertTrue(str(absolute).startswith(str(directory)))

    def test_dot_and_dot_dot_rejected(self) -> None:
        directory = self.make_dir()
        self.assertEqual(
            unique_destination(directory, ".", lambda p: False).name, "download",
            '"." はそのまま宛先にしない')
        self.assertEqual(unique_destination(directory, "..", lambda p: False).name,
                         "download")
        self.assertEqual(unique_destination(directory, "../..", lambda p: False).name,
                         "download")
        self.assertEqual(unique_destination(directory, "/", lambda p: False).name,
                         "download")
        self.assertEqual(unique_destination(directory, "foo/", lambda p: False).name,
                         "foo", "末尾スラッシュは basename で落ちる")

    def test_in_flight_reservation(self) -> None:
        """処理中のダウンロードの宛先とも衝突しない（ディスクにまだ現れない予約）。"""
        directory = self.make_dir()
        in_flight = frozenset({directory / "report.pdf"})
        url = unique_destination(directory, "report.pdf", lambda p: False,
                                  in_flight=in_flight)
        self.assertEqual(url.name, "report (1).pdf")


if __name__ == "__main__":
    unittest.main()
