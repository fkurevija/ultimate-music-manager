import json
import sqlite3
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "lidarr_sync.py"


def build_db(tmp: Path) -> tuple[Path, Path]:
    music = tmp / "music"
    (music / "Artist" / "Album").mkdir(parents=True)
    (music / "Artist" / "Album" / "01.flac").write_text("a")
    (music / "Artist" / "Album" / "03.flac").write_text("b")

    db = tmp / "lidarr.db"
    con = sqlite3.connect(db)
    con.executescript(
        """
        CREATE TABLE Albums (Id INTEGER PRIMARY KEY, Title TEXT);
        CREATE TABLE Artists (Id INTEGER PRIMARY KEY, CleanName TEXT);
        CREATE TABLE TrackFiles (Id INTEGER PRIMARY KEY, AlbumId INTEGER, Path TEXT);
        CREATE TABLE Tracks (Id INTEGER PRIMARY KEY, TrackFileId INTEGER);
        """
    )
    con.execute("INSERT INTO Artists VALUES (1, 'artist')")
    con.execute("INSERT INTO Albums VALUES (1, 'Album')")
    con.execute("INSERT INTO Albums VALUES (2, 'Other')")
    con.executemany(
        "INSERT INTO TrackFiles VALUES (?, ?, ?)",
        [
            (1, 1, "/media/Music/Artist/Album/01.flac"),
            (2, 1, "/media/Music/Artist/Album/02.flac"),  # missing
            (3, 2, "/media/Music/Artist/Album/03.flac"),
        ],
    )
    con.executemany("INSERT INTO Tracks VALUES (?, ?)", [(1, 1), (2, 2), (3, 3)])
    con.commit()
    con.close()
    return db, music


def run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True)


def test_dry_run_reports_only_missing_rows(tmp_path: Path):
    db, music = build_db(tmp_path)
    out = tmp_path / "report.json"
    r = run("--db", str(db), "--music-root", str(music), "--json", str(out))
    assert r.returncode == 0, r.stderr
    report = json.loads(out.read_text())
    assert report["stale_count"] == 1
    assert report["tracks_affected"] == 1
    assert report["albums_affected"] == 1


def test_apply_deletes_only_missing_row_and_unlinks_its_track(tmp_path: Path):
    db, music = build_db(tmp_path)
    r = run(
        "--db", str(db), "--music-root", str(music),
        "--apply", "--no-lidarr-control",
        "--backup-dir", str(tmp_path / "backup"),
    )
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "backup").exists()

    con = sqlite3.connect(db)
    tfs = {row[0] for row in con.execute("SELECT Id FROM TrackFiles")}
    tracks = dict(con.execute("SELECT Id, TrackFileId FROM Tracks"))
    con.close()
    assert 2 not in tfs  # missing file removed
    assert 1 in tfs and 3 in tfs  # existing rows untouched
    assert tracks[2] == 0  # track unlinked
    assert tracks[1] == 1 and tracks[3] == 3


def test_apply_refuses_to_guess_whether_lidarr_is_running(tmp_path: Path):
    db, music = build_db(tmp_path)
    r = run("--db", str(db), "--music-root", str(music), "--apply")
    assert r.returncode == 2
    assert "API key" in r.stdout or "API key" in r.stderr