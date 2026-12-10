"""
Tests for the read-only broken-album scanner (scan_broken_albums.py).

Covers the flagging logic (build_report) and an end-to-end run over a temp
MUSIC_ROOT containing clean and intentionally broken albums, plus a legitimate
multi-disc set that must NOT be flagged as a split. The scanner never modifies
files, so these tests only assert what the report flags.
"""

from __future__ import annotations

import csv
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from tests.test_hardening import seed_mp3  # noqa: E402

_spec = importlib.util.spec_from_file_location("scan_broken_albums", ROOT / "scan_broken_albums.py")
scan = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(scan)


def _make(root: Path, artist: str, album: str, tracks: list[tuple[str, str]], subdir: str = ""):
    """Create <root>/<artist>/<album>[/<subdir>]/NN - title.mp3 with tags."""
    from mutagen.id3 import ID3, TRCK
    d = root / artist / album
    if subdir:
        d = d / subdir
    d.mkdir(parents=True, exist_ok=True)
    for i, (title, trk) in enumerate(tracks, start=1):
        p = d / f"{i:02d} - {title}.mp3"
        seed_mp3(p, artist=artist, album=album, title=title)
        audio = ID3(str(p))  # EasyID3 has no 'track' key; set TRCK at the frame level
        audio.add(TRCK(encoding=3, text=[trk]))
        audio.save()


def _make_in(root: Path, relpath: str, artist: str, album: str, title: str, track: str):
    """Create one file at <root>/<relpath> with the given tags (arbitrary folder)."""
    from mutagen.id3 import ID3, TRCK
    p = root / relpath / f"01 - {title}.mp3"
    p.parent.mkdir(parents=True, exist_ok=True)
    seed_mp3(p, artist=artist, album=album, title=title)
    audio = ID3(str(p))
    audio.add(TRCK(encoding=3, text=[track]))
    audio.save()
    return p


class TriageTests(unittest.TestCase):
    def test_tiers_and_order(self):
        records = [
            # tier 1 fragment (tiny + suggestive)
            ("/m/F/A/1.mp3", {"artist": "Frag Artist", "album": "Best of Frag (Remixes)", "title": "A", "track": "1"}),
            ("/m/F/A/2.mp3", {"artist": "Frag Artist", "album": "Best of Frag (Remixes)", "title": "B", "track": "2"}),
            # tier 2 split (album-related folders)
            ("/m/Split Artist/Split Album/1.mp3", {"artist": "Split Artist", "album": "Split Album", "title": "X", "track": "1"}),
            ("/m/Split Artist/Split Album/2.mp3", {"artist": "Split Artist", "album": "Split Album", "title": "Y", "track": "2"}),
            ("/m/Split Artist/Split Album Extras/3.mp3", {"artist": "Split Artist", "album": "Split Album", "title": "Z", "track": "3"}),
            # tier 3 duplicate (single folder, dup title)
            ("/m/D/D/1.mp3", {"artist": "Dup Artist", "album": "Dup Album", "title": "Song", "track": "1"}),
            ("/m/D/D/2.mp3", {"artist": "Dup Artist", "album": "Dup Album", "title": "Song", "track": "2"}),
            ("/m/D/D/3.mp3", {"artist": "Dup Artist", "album": "Dup Album", "title": "Other", "track": "3"}),
            # tier 4 missing only
            ("/m/M/M/1.mp3", {"artist": "Miss Artist", "album": "Miss Album", "title": "One", "track": ""}),
            ("/m/M/M/2.mp3", {"artist": "Miss Artist", "album": "Miss Album", "title": "Two", "track": ""}),
        ]
        rows = scan.build_triage(records, Path("/m"))
        self.assertEqual([r["tier"] for r in rows[:4]], [1, 2, 3, 4])
        self.assertEqual(rows[0]["artist"], "Frag Artist")
        self.assertEqual(rows[1]["artist"], "Split Artist")
        self.assertEqual(rows[2]["artist"], "Dup Artist")
        self.assertEqual(rows[3]["artist"], "Miss Artist")
        self.assertIn("Quarantine", rows[0]["action"])
        self.assertIn("merge", rows[1]["action"])
        self.assertIn("Dedupe", rows[2]["action"])
        # clean multi-disc must not appear at all
        self.assertNotIn("Multi Disc", [r["album"] for r in rows])

    def test_triage_csv_roundtrip(self):
        import tempfile
        records = [
            ("/m/F/A/1.mp3", {"artist": "Frag Artist", "album": "Best of Frag (Remixes)", "title": "A", "track": "1"}),
            ("/m/F/A/2.mp3", {"artist": "Frag Artist", "album": "Best of Frag (Remixes)", "title": "B", "track": "2"}),
        ]
        rows = scan.build_triage(records, Path("/m"))
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "triage.csv"
            scan._write_triage_csv(rows, out)
            imported = list(csv.DictReader(out.read_text().splitlines()))
            self.assertEqual(len(imported), 1)
            self.assertEqual(imported[0]["tier"], "1")
            self.assertEqual(imported[0]["artist"], "Frag Artist")
            self.assertEqual(imported[0]["action"], rows[0]["action"])


class BuildReportTests(unittest.TestCase):
    def test_flags_and_clean(self):
        records = [
            # clean album: distinct titles, sequential tracks, one folder
            ("/m/Clean Artist/Clean Album/1.mp3", {"artist": "Clean Artist", "album": "Clean Album", "title": "One", "track": "1"}),
            ("/m/Clean Artist/Clean Album/2.mp3", {"artist": "Clean Artist", "album": "Clean Album", "title": "Two", "track": "2"}),
            ("/m/Clean Artist/Clean Album/3.mp3", {"artist": "Clean Artist", "album": "Clean Album", "title": "Three", "track": "3"}),
            # duplicate titles
            ("/m/Dup Artist/Dup Album/1.mp3", {"artist": "Dup Artist", "album": "Dup Album", "title": "Song", "track": "1"}),
            ("/m/Dup Artist/Dup Album/2.mp3", {"artist": "Dup Artist", "album": "Dup Album", "title": "Song", "track": "2"}),
            ("/m/Dup Artist/Dup Album/3.mp3", {"artist": "Dup Artist", "album": "Dup Album", "title": "Other", "track": "3"}),
            # tiny suggestive fragment (2 tracks, "Remixes" in name)
            ("/m/Frag Artist/Best of Frag (Remixes)/1.mp3", {"artist": "Frag Artist", "album": "Best of Frag (Remixes)", "title": "A", "track": "1"}),
            ("/m/Frag Artist/Best of Frag (Remixes)/2.mp3", {"artist": "Frag Artist", "album": "Best of Frag (Remixes)", "title": "B", "track": "2"}),
            # split across NON-disc folders (same artist+album tags, 2 dirs)
            ("/m/Split Artist/Split Album/1.mp3", {"artist": "Split Artist", "album": "Split Album", "title": "X", "track": "1"}),
            ("/m/Split Artist/Split Album/2.mp3", {"artist": "Split Artist", "album": "Split Album", "title": "Y", "track": "2"}),
            ("/m/Split Artist/Split Album Extras/3.mp3", {"artist": "Split Artist", "album": "Split Album", "title": "Z", "track": "3"}),
            # legitimate multi-disc (Disc1/Disc2 subfolders) — NOT a broken split
            ("/m/Multi Artist/Multi Disc/Disc1/1.mp3", {"artist": "Multi Artist", "album": "Multi Disc", "title": "A", "track": "1"}),
            ("/m/Multi Artist/Multi Disc/Disc1/2.mp3", {"artist": "Multi Artist", "album": "Multi Disc", "title": "B", "track": "2"}),
            ("/m/Multi Artist/Multi Disc/Disc2/1.mp3", {"artist": "Multi Artist", "album": "Multi Disc", "title": "C", "track": "1"}),
            # tag collision: same album tag in an UNRELATED folder -> not a split
            ("/m/Collision Artist/Collision Album/1.mp3", {"artist": "Collision Artist", "album": "Collision Album", "title": "One", "track": "1"}),
            ("/m/Collision Artist/Some Random Folder/2.mp3", {"artist": "Collision Artist", "album": "Collision Album", "title": "Two", "track": "2"}),
            ("/m/Track Artist/Track Issues/1.mp3", {"artist": "Track Artist", "album": "Track Issues", "title": "P", "track": "0"}),
            ("/m/Track Artist/Track Issues/2.mp3", {"artist": "Track Artist", "album": "Track Issues", "title": "Q", "track": "2"}),
            ("/m/Track Artist/Track Issues/3.mp3", {"artist": "Track Artist", "album": "Track Issues", "title": "R", "track": "2"}),
        ]
        report = scan.build_report(records, Path("/m"))
        by_album = {f["album"]: f for f in report["flags"]}
        self.assertNotIn("Clean Album", by_album, "clean album must not be flagged")
        self.assertNotIn("Multi Disc", by_album, "legit multi-disc must not be flagged")
        self.assertNotIn("Collision Album", by_album, "tag collision in unrelated folder must not be flagged")
        self.assertIn("duplicate_titles", [h["type"] for h in by_album["Dup Album"]["flags"]])
        self.assertIn("tiny_suggestive_incomplete", [h["type"] for h in by_album["Best of Frag (Remixes)"]["flags"]])
        self.assertIn("split_across_folders", [h["type"] for h in by_album["Split Album"]["flags"]])
        types = [h["type"] for h in by_album["Track Issues"]["flags"]]
        self.assertIn("track_00", types)
        self.assertIn("duplicate_track_numbers", types)


class ReadTagsFormatTests(unittest.TestCase):
    """read_tags must read each container with its real keys.

    Regression: the old implementation used \\xa9artist/\\xa9album/\\xa9title for
    MP4 (the real atoms are \\xa9art/\\xa9alb/\\xa9nam) and str()'d list/frame
    values, so tagged MP4/FLAC files read back empty or with "['text']" noise.
    """
    class _Frame:
        def __init__(self, text): self.text = text

    def _fake_file(self, cls_name, tags):
        cls = type(cls_name, (), {})
        obj = cls()
        obj.tags = tags
        return obj

    def _read(self, cls_name, tags):
        fake = self._fake_file(cls_name, tags)
        with mock.patch.object(scan.mutagen, "File", return_value=fake):
            return scan.read_tags(Path("x.bin"))

    def test_mp4_reads_copyright_atoms_and_trkn(self):
        # mutagen MP4: atoms are lists, trkn is [(n, total)]
        tags = self._read("MP4", {"\xa9art": ["Artist"], "\xa9alb": ["Album"],
                                 "\xa9nam": ["Title"], "trkn": [(4, 6)]})
        self.assertEqual(tags, {"artist": "Artist", "album": "Album",
                               "title": "Title", "track": "4"})

    def test_flac_reads_vorbis_comment_lists(self):
        tags = self._read("FLAC", {"artist": ["Artist"], "album": ["Album"],
                                  "title": ["Title"], "track": ["3"]})
        self.assertEqual(tags, {"artist": "Artist", "album": "Album",
                               "title": "Title", "track": "3"})

    def test_mp3_reads_id3_frames(self):
        tags = self._read("MP3", {"TPE1": self._Frame(["Artist"]),
                                 "TALB": self._Frame(["Album"]),
                                 "TIT2": self._Frame(["Title"]),
                                 "TRCK": self._Frame(["3"])})
        self.assertEqual(tags, {"artist": "Artist", "album": "Album",
                               "title": "Title", "track": "3"})

    def test_missing_tags_returns_empty(self):
        self.assertEqual(self._read("MP4", {}), {"artist": "", "album": "",
                                                 "title": "", "track": ""})


class EndToEndTests(unittest.TestCase):
    def test_scan_temp_root(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            root = base / "Music"
            data = base / ".data"
            _make(root, "Clean Artist", "Clean Album", [("One", "1"), ("Two", "2"), ("Three", "3")])
            _make(root, "Dup Artist", "Dup Album", [("Song", "1"), ("Song", "2"), ("Other", "3")])
            _make(root, "Frag Artist", "Best of Frag (Remixes)", [("A", "1"), ("B", "2")])
            _make(root, "Split Artist", "Split Album", [("X", "1"), ("Y", "2")])
            _make_in(root, "Split Artist/Split Album Extras", "Split Artist", "Split Album", "Z", "3")
            _make(root, "Multi Artist", "Multi Disc", [("A", "1"), ("B", "2")], subdir="Disc1")
            _make(root, "Multi Artist", "Multi Disc", [("C", "1")], subdir="Disc2")
            _make(root, "Track Artist", "Track Issues", [("P", "0"), ("Q", "2"), ("R", "2")])

            out = data / "report.json"
            with mock.patch.object(config, "MUSIC_ROOT", root), \
                 mock.patch.object(config, "DATA_DIR", data), \
                 mock.patch.object(config, "STATE_DIR", base / ".state"):
                rc = scan.main(["--root", str(root), "--output", str(out), "--no-checkpoint"])
            self.assertEqual(rc, 0)
            self.assertTrue(out.exists())
            report = json.loads(out.read_text())
            by_album = {f["album"]: f for f in report["flags"]}
            self.assertNotIn("Clean Album", by_album)
            self.assertNotIn("Multi Disc", by_album, "legit multi-disc must not be flagged")
            self.assertNotIn("Collision Album", by_album, "tag collision in unrelated folder must not be flagged")
            self.assertIn("duplicate_titles", [h["type"] for h in by_album["Dup Album"]["flags"]])
            self.assertIn("tiny_suggestive_incomplete", [h["type"] for h in by_album["Best of Frag (Remixes)"]["flags"]])
            self.assertIn("split_across_folders", [h["type"] for h in by_album["Split Album"]["flags"]])
            self.assertIn("track_00", [h["type"] for h in by_album["Track Issues"]["flags"]])
            # nothing was modified: clean album still has its 3 files
            self.assertEqual(len(list((root / "Clean Artist" / "Clean Album").glob("*.mp3"))), 3)


if __name__ == "__main__":
    unittest.main()
