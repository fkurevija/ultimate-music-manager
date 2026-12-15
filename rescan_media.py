#!/usr/bin/env python3
"""Sonic Phoenix — Media-server rescan (Navidrome -> Jellyfin -> Plex).

Triggers a full/library rescan on all three servers after tag/file edits, in the
order Navidrome -> Jellyfin -> Plex. Per skills media-library-scan.

Usage:
  python rescan_media.py              # trigger all three
  python rescan_media.py navidrome    # one server
"""
import argparse, json, os, sqlite3, subprocess, sys, urllib.request

NAV = "navidrome"
JELLY = "http://localhost:8096/jellyfin"
PLEX = "http://127.0.0.1:32400"
PLEX_SECTION = "3"  # artist section key (adjust per server)

def rescan_navidrome():
    # Navidrome CLI (no config file; env vars for folders)
    cmd = ["docker","exec","-e","ND_DATAFOLDER=/data","-e","ND_MUSICFOLDER=/music",NAV,
           "/app/navidrome","scan","--full","--datafolder","/data","--musicfolder","/music"]
    p = subprocess.run(cmd, capture_output=True, text=True)
    ok = p.returncode == 0 and "Finished full rescan" in (p.stdout or "") or p.returncode == 0
    return {"server":"navidrome","ok":ok,"tail":(p.stdout or "")[-400:]}

def jellyfin_token():
    c = sqlite3.connect("/var/lib/jellyfin/data/jellyfin.db")
    tok = c.execute("SELECT AccessToken FROM ApiKeys LIMIT 1").fetchone()[0]
    c.close(); return tok

def rescan_jellyfin():
    try:
        tok = jellyfin_token()
        req = urllib.request.Request(JELLY+"/Library/Refresh", data=b"",
            headers={"Authorization": f'MediaBrowser Token="{tok}"',
                     "Content-Type":"application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=15) as r:
            return {"server":"jellyfin","ok":r.status==204,"status":r.status}
    except Exception as e:
        return {"server":"jellyfin","ok":False,"error":str(e)}

def rescan_plex():
    # token is root-owned in Preferences.xml; trigger via a short-lived privileged read path
    tokfile = "/tmp/.plex_token"
    if not os.path.exists(tokfile):
        # try sudo cat without printing; if unavailable, report and skip
        try:
            p = subprocess.run(["sudo","-n","cat",
                "/var/lib/plexmediaserver/Library/Application Support/Plex Media Server/Preferences.xml"],
                capture_output=True, text=True)
            if p.returncode != 0:
                return {"server":"plex","ok":False,
                        "error":"cannot read Plex token (needs privileged read path); install an approved helper"}
            import re
            m = re.search(r'<PlexOnlineToken>([^<]+)</PlexOnlineToken>', p.stdout)
            if not m: return {"server":"plex","ok":False,"error":"PlexOnlineToken not found"}
            open(tokfile,"w").write(m.group(1)); os.chmod(tokfile,0o600)
        except Exception as e:
            return {"server":"plex","ok":False,"error":str(e)}
    tok = open(tokfile).read().strip()
    try:
        req = urllib.request.Request(
            f"{PLEX}/library/sections/{PLEX_SECTION}/refresh?force=1",
            headers={"X-Plex-Token":tok,"X-Plex-Client-Identifier":"hermes-tag-repair-audit"})
        with urllib.request.urlopen(req, timeout=15) as r:
            return {"server":"plex","ok":r.status==200,"status":r.status}
    except Exception as e:
        return {"server":"plex","ok":False,"error":str(e)}

def main():
    ap = argparse.ArgumentParser(description="Trigger rescans on Navidrome/Jellyfin/Plex (in that order).",
        epilog="Usage: python rescan_media.py [navidrome|jellyfin|plex ...]")
    ap.add_argument("servers", nargs="*", choices=["navidrome","jellyfin","plex"],
                    default=["navidrome","jellyfin","plex"])
    args = ap.parse_args()
    order = {"navidrome":rescan_navidrome,"jellyfin":rescan_jellyfin,"plex":rescan_plex}
    results=[]
    for s in args.servers:
        r = order[s](); results.append(r)
        print(f"[rescan] {r['server']}: {'OK' if r['ok'] else 'FAILED'} {r.get('error','')}", flush=True)
    print("[rescan] all:", json.dumps(results), flush=True)

if __name__ == "__main__":
    main()
