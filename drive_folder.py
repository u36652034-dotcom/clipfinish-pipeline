#!/usr/bin/env python3
"""Find a Drive folder by name under a parent folder, write its link.

Used by the GitHub Actions workflow after uploading the finished clips:
the batch folder was created by rclone, and the Web UI needs its link.
Looks up the folder with the Drive API using the service-account key,
then writes JSON: {batch_id, drive_folder_id, drive_folder_url, files}.

Usage:
    python3 tools/drive_folder.py --parent <folder-id> --name <batch-id> \
        --sa-json /tmp/sa.json --out drive.json
"""
import argparse
import json
import sys

from google.oauth2 import service_account
from googleapiclient.discovery import build


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--parent", required=True, help="Parent folder id (Clipping Assests / videos)")
    ap.add_argument("--name", required=True, help="Batch folder name")
    ap.add_argument("--sa-json", required=True)
    ap.add_argument("--out", default="drive.json")
    args = ap.parse_args()

    creds = service_account.Credentials.from_service_account_file(
        args.sa_json, scopes=["https://www.googleapis.com/auth/drive"]
    )
    svc = build("drive", "v3", credentials=creds)
    q = (
        f"name = '{args.name}' and '{args.parent}' in parents "
        "and mimeType = 'application/vnd.google-apps.folder' and trashed = false"
    )
    res = svc.files().list(q=q, fields="files(id,name)", pageSize=5).execute()
    files = res.get("files", [])
    if not files:
        print(f"ERROR: no folder named {args.name!r} under parent {args.parent}", file=sys.stderr)
        return 1
    folder = files[0]
    kids = (
        svc.files()
        .list(q=f"'{folder['id']}' in parents and trashed = false",
              fields="files(id,name,size)", pageSize=100)
        .execute()
        .get("files", [])
    )
    data = {
        "batch_id": args.name,
        "drive_folder_id": folder["id"],
        "drive_folder_url": f"https://drive.google.com/drive/folders/{folder['id']}",
        "files": [{"name": f["name"], "size": int(f.get("size", 0))} for f in kids],
    }
    with open(args.out, "w") as fh:
        json.dump(data, fh, indent=2)
    print(f"Drive folder: {data['drive_folder_url']} ({len(kids)} files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
