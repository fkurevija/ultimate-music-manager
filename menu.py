#!/usr/bin/env python3
"""Ultimate Music Manager — interactive text menu.

Run from the repo root:
    python menu.py

Each option runs the corresponding pipeline script with the right arguments.
Sub-menus group related operations. Pick a number, or type 'q' to quit.
"""
from __future__ import annotations

import os
import subprocess
import sys
from typing import Callable

REPO_ROOT = os.path.dirname(os.path.abspath(__file__))
VENV_PYTHON = os.path.join(REPO_ROOT, ".venv", "bin", "python")
SYSTEM_PYTHON = sys.executable or "python3"


def python(script: str, *args: str) -> int:
    """Run a Python script with the venv python if available, else system python."""
    exe = VENV_PYTHON if os.path.exists(VENV_PYTHON) else SYSTEM_PYTHON
    cmd = [exe, os.path.join(REPO_ROOT, script), *args]
    print(f"\n$ {' '.join(cmd)}\n")
    return subprocess.run(cmd, cwd=REPO_ROOT).returncode


def shell(cmd: str) -> int:
    print(f"\n$ {cmd}\n")
    return subprocess.run(cmd, cwd=REPO_ROOT, shell=True).returncode


def pause() -> None:
    input("\nPress Enter to return to the menu...")


def section(title: str) -> None:
    print("\n" + "=" * 60)
    print(f"  {title}")
    print("=" * 60)


def menu(title: str, items: list[tuple[str, Callable[[], int]]]) -> None:
    while True:
        section(title)
        for i, (label, _) in enumerate(items, 1):
            print(f"  {i}. {label}")
        print("  b. Back")
        print("  q. Quit")
        choice = input("\n> ").strip().lower()
        if choice in ("q", "quit", "exit"):
            print("Goodbye!")
            raise SystemExit(0)
        if choice in ("b", "back"):
            return
        if choice.isdigit():
            idx = int(choice) - 1
            if 0 <= idx < len(items):
                _, fn = items[idx]
                try:
                    fn()
                except Exception as exc:  # noqa: BLE001
                    print(f"\nERROR: {exc}")
                pause()
        else:
            print("Invalid choice. Try again.")


# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------

def env_setup() -> int:
    return shell("bash scripts/preflight.sh")


def check_config() -> int:
    return python("config.py")


def show_state() -> int:
    return python("pipeline_state.py", "show")


def reset_state() -> int:
    confirm = input("Reset pipeline state ledger? This clears resume progress. (y/N): ").strip().lower()
    if confirm == "y":
        return python("pipeline_state.py", "--reset")
    print("Cancelled.")
    return 0


# Phase 1
def phase1_menu() -> None:
    menu(
        "Phase 1 — Extract & Identify",
        [
            ("01A — Extract ID3/FLAC metadata (tagged vs untagged)", lambda: python("01A_extract_metadata.py")),
            ("01D — Shazam ALL files (fingerprint everything)", lambda: python("01D_shazam_all_files.py")),
            ("01B — Shazam only untagged files", lambda: python("01B_shazam_identify.py")),
            ("01C — Propagate Shazam match by hash group", lambda: python("01C_shazam_by_hash.py")),
            ("01E — Spot-check Shazam matching", lambda: python("01E_test_matching.py")),
        ],
    )


# Phase 2
def phase2_menu() -> None:
    menu(
        "Phase 2 — Catalog & Deduplicate",
        [
            ("02A — SHA-256 catalog + duplicate detection", lambda: python("02A_catalog_music.py")),
            ("02B — Analyse duplicate catalog (read-only)", lambda: python("02B_analyze_catalog.py")),
            ("02D — Organize into Language/Artist/Album", lambda: python("02D_organize_music.py")),
            ("02C — Organize using hash catalog (alt)", lambda: python("02C_organize_files.py")),
        ],
    )


# Phase 3
def phase3_menu() -> None:
    menu(
        "Phase 3 — Consolidate & Structure",
        [
            ("03A — Consolidate artist folders (dry-run)", lambda: python("03A_consolidate_by_artist.py", "--dry-run")),
            ("03A — Consolidate artist folders (execute)", lambda: python("03A_consolidate_by_artist.py")),
            ("03D — Titanium resort (structural enforcement)", lambda: python("03D_titanium_resort.py")),
            ("03F — Resolve near-duplicates (binary)", lambda: python("03F_reorganize_binary.py")),
        ],
    )


# Phase 4
def phase4_menu() -> None:
    menu(
        "Phase 4 — Metadata Enrichment",
        [
            ("04I — Polish & enrich v6 (iTunes + LrcLib + artwork)", lambda: python("04I_polish_and_enrich_v6.py")),
        ],
    )


# Phase 5
def phase5_menu() -> None:
    menu(
        "Phase 5 — Finalize",
        [
            ("05I — Finalize catalog (master snapshot)", lambda: python("05I_finalize_catalog.py")),
            ("05A — Repair JSON artifacts", lambda: python("05A_repair_json.py")),
            ("Vacuum empty folders", lambda: python("05E_final_cleanup.py")),
        ],
    )


# Phase 6 — Spotify
def phase6_menu() -> None:
    menu(
        "Phase 6 — Spotify Sync",
        [
            ("06B — Spotify OAuth setup (run once)", lambda: python("06B_spotify_setup.py")),
            ("06C — Backup existing playlists", lambda: python("06C_spotify_backup.py")),
            ("06D — Sync library to Spotify playlists", lambda: python("06D_spotify_sync_engine.py")),
            ("06E — Spotify discovery/essentials playlists", lambda: python("06E_spotify_discovery_sync.py")),
        ],
    )


# Lidarr Library Repair
def lidarr_menu() -> None:
    menu(
        "Lidarr — Library Repair (Metadata Sync)",
        [
            ("Step 1 — AcoustID scan of every file", lambda: python("/tmp/acoustid_scan_v6.py")),
            ("Step 2 — Cross-reference vs Lidarr (find missing)", lambda: python("lidarr_crossref.py")),
            ("Step 3 — Filter studio albums/EPs only", lambda: python("filter_studio_albums.py")),
            ("Step 4 — Add missing studio albums to Lidarr", lambda: python("add_to_lidarr_v3.py")),
            ("Step 5 — Unmonitor non-studio albums", lambda: python("unmonitor_non_studio.py")),
            ("Sync Lidarr DB after repair (dry-run)", lambda: python("lidarr_sync.py")),
            ("Sync Lidarr DB after repair (--apply)", lambda: python("lidarr_sync.py", "--apply")),
            ("Step 6 — Push Lidarr metadata to file tags (--apply)", lambda: python("enrich_in_place.py", "--apply")),
            ("Step 6 — Push Lidarr metadata to file tags (--dry preview)", lambda: python("enrich_in_place.py", "--dry")),
        ],
    )


# In-place enrichment (Lidarr-managed)
def in_place_menu() -> None:
    menu(
        "In-Place Enrichment (Lidarr-managed library)",
        [
            ("enrich_in_place.py --dry (preview only)", lambda: python("enrich_in_place.py", "--dry")),
            ("enrich_in_place.py --apply (write tags)", lambda: python("enrich_in_place.py", "--apply")),
            ("enrich_in_place.py --from-report <file>", lambda: _from_report()),
            ("enrich_in_place.py with --lyrics", lambda: _with_lyrics()),
        ],
    )


def _from_report() -> int:
    path = input("Path to reviewed report JSON: ").strip()
    if not path:
        print("No path given.")
        return 0
    return python("enrich_in_place.py", "--from-report", path, "--apply")


def _with_lyrics() -> int:
    return python("enrich_in_place.py", "--apply", "--lyrics")


# Library audit / rescan (read-only surveys + media-server rescan)
def audit_menu() -> None:
    menu(
        "Library Audit / Rescan",
        [
            ("Broken-album scan (read-only)", lambda: python("scan_broken_albums.py")),
            ("Disc-misfile / missing-disc audit (read-only)", lambda: python("audit_disc_misfile.py")),
            ("MBID-conflict scan (read-only)", lambda: python("audit_mbid_conflicts.py")),
            ("Duplicate album check (filesystem + Jellyfin/Plex/Navidrome)", lambda: python("duplicate_albums.py")),
            ("Structural audit — phantom/empty folders + year-dups (read-only)", lambda: python("audit_structural.py")),
            ("Artist-tag audit — within-album + folder-vs-tag mismatches (read-only)", lambda: python("audit_artist_tags.py")),
            ("AcoustID + MusicBrainz untagged-album match (read-only)", lambda: python("audit_acoustid_match.py")),
            ("Rescan media servers (Navidrome/Jellyfin/Plex)", lambda: python("rescan_media.py")),
        ],
    )


# Status / utilities
def status_menu() -> None:
    menu(
        "Status & Utilities",
        [
            ("Pipeline status dashboard", lambda: shell("bash scripts/status.sh")),
            ("Show pipeline state ledger", show_state),
            ("Check environment config", check_config),
            ("Reset pipeline state ledger", reset_state),
        ],
    )


# Top-level
def main() -> None:
    items = [
        ("1. Environment & setup", env_setup),
        ("2. Phase 1 — Extract & Identify (Shazam)", phase1_menu),
        ("3. Phase 2 — Catalog & Deduplicate", phase2_menu),
        ("4. Phase 3 — Consolidate & Structure", phase3_menu),
        ("5. Phase 4 — Metadata Enrichment (iTunes/LrcLib)", phase4_menu),
        ("6. Phase 5 — Finalize Catalog", phase5_menu),
        ("7. Phase 6 — Spotify Sync", phase6_menu),
        ("8. Lidarr — Library Repair (Metadata Sync)", lidarr_menu),
        ("9. In-Place Enrichment (Lidarr-managed)", in_place_menu),
        ("10. Library Audit / Rescan", audit_menu),
        ("0. Status & Utilities", status_menu),
    ]
    while True:
        section("Ultimate Music Manager — Main Menu")
        for i, (label, _) in enumerate(items, 1):
            print(f"  {i}. {label}")
        print("  q. Quit")
        choice = input("\n> ").strip().lower()
        if choice in ("q", "quit", "exit"):
            print("Goodbye!")
            return
        if choice.isdigit():
            idx = int(choice) - 1
            if 0 <= idx < len(items):
                _, fn = items[idx]
                try:
                    fn()
                except Exception as exc:  # noqa: BLE001
                    print(f"\nERROR: {exc}")
                pause()
        else:
            print("Invalid choice. Try again.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nInterrupted. Goodbye!")
        raise SystemExit(0)
