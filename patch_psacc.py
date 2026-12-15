"""Patch psa_car_controller/psa/setup/github.py so shared cloud IPs (Render)
don't fail with KeyError: 'tree' when api.github.com is rate-limited."""
from __future__ import annotations

import glob
from pathlib import Path

PATCHED_CONTENT = '''import bz2
import logging
from hashlib import sha1
from os import path

import requests

logger = logging.getLogger(__name__)
TIMEOUT_IN_S = 20


def get_github_sha_from_file(user, repo, directory, filename):
    res = requests.get(
        "https://api.github.com/repos/{}/{}/git/trees/main:{}".format(user, repo, directory),
        timeout=TIMEOUT_IN_S,
    ).json()
    if "tree" not in res:
        logger.warning("GitHub API rate-limited or missing 'tree': %s", res)
        return None
    file_info = next((file for file in res["tree"] if file["path"] == filename), None)
    return file_info["sha"] if file_info else None


def github_file_need_to_be_downloaded(user, repo, directory, filename):
    if not path.isfile(filename):
        return True
    try:
        with open(filename, "rb") as file_for_hash:
            data = file_for_hash.read()
            filesize = len(data)
        prefix = "blob " + str(filesize) + "\\0"
        sha_of_downloaded_file = sha1(prefix.encode("utf-8") + data).hexdigest()
        sha_of_git_file = get_github_sha_from_file(user, repo, directory, filename)
        if not sha_of_git_file or sha_of_downloaded_file == sha_of_git_file:
            return False
    except Exception as exc:
        logger.warning("Skipping GitHub SHA check due to error: %s", exc)
        return False
    return True


def urlretrieve_from_github(user, repo, directory, filename, branch="main"):
    archive_name = filename + ".bz2"
    if github_file_need_to_be_downloaded(user, repo, directory, archive_name) or not path.isfile(filename):
        with open(archive_name, "wb") as f:
            url = "https://github.com/{}/{}/raw/{}/{}{}".format(user, repo, branch, directory, archive_name)
            r = requests.get(
                url,
                headers={"Accept": "application/vnd.github.VERSION.raw"},
                stream=True,
                timeout=TIMEOUT_IN_S,
            )
            r.raise_for_status()
            for chunk in r.iter_content(1024):
                f.write(chunk)
        with bz2.BZ2File(archive_name, "rb") as file, open(filename, "wb") as out_file:
            out_file.write(file.read())
'''

matches = glob.glob("/opt/psacc-venv/lib/python*/site-packages/psa_car_controller/psa/setup/github.py")
if not matches:
    raise SystemExit("Could not locate psa_car_controller/psa/setup/github.py to patch")

for target in matches:
    Path(target).write_text(PATCHED_CONTENT, encoding="utf-8")
    print(f"Patched {target}")
