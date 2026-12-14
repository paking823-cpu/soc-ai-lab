#!/usr/bin/env python3
"""Wazuh integration: copy one alert into the soc-ai spool folder and exit.

Wazuh's integratord runs this once per matching alert. It passes the path of
a temporary file holding the alert JSON as the first argument.

This script does as little as possible so Wazuh is never slowed down:
  1. read the alert file,
  2. check it is a JSON object,
  3. write it to SPOOL_DIR/tmp, fsync it, then move it into SPOOL_DIR/incoming
     with os.replace (an atomic rename, so the worker never sees half a file),
  4. exit 0.

Standard library only. Must run on Python 3.9 or newer (Wazuh ships its own
Python; older managers may have an older system python3).
It never prints alert content. On error it prints one short line to stderr
and exits non-zero.
"""

import hashlib
import json
import os
import re
import sys
import time

DEFAULT_SPOOL_DIR = "/var/spool/soc-ai"
MAX_ALERT_BYTES = 5 * 1024 * 1024  # refuse absurdly large files
SAFE_ID = re.compile(r"[^A-Za-z0-9._-]")


def fail(message, code=1):
    """Print one line to stderr (no alert content) and exit non-zero."""
    sys.stderr.write("custom-ai-triage: " + message + "\n")
    sys.exit(code)


def read_alert(path):
    """Read the alert file and return (raw bytes, parsed dict)."""
    with open(path, "rb") as handle:
        raw = handle.read(MAX_ALERT_BYTES + 1)
    if len(raw) > MAX_ALERT_BYTES:
        fail("alert file too large")
    try:
        alert = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        fail("alert file is not valid JSON")
    if not isinstance(alert, dict):
        fail("alert JSON is not an object")
    return raw, alert


def spool_name(raw, alert):
    """Build a unique, safe file name: <utc time>-<alert id or hash>-<random>.json."""
    stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime())
    stamp += "%06d" % int((time.time() % 1) * 1_000_000)
    alert_id = alert.get("id")
    if isinstance(alert_id, (str, int)) and str(alert_id):
        ident = SAFE_ID.sub("_", str(alert_id))[:64]
    else:
        ident = hashlib.sha256(raw).hexdigest()[:16]
    suffix = os.urandom(3).hex()
    return "%s-%s-%s.json" % (stamp, ident, suffix)


def fsync_dir(path):
    """fsync a directory so the rename survives a power cut."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_atomically(spool_dir, name, raw):
    """Write raw bytes to tmp/, fsync, then os.replace into incoming/."""
    tmp_dir = os.path.join(spool_dir, "tmp")
    incoming_dir = os.path.join(spool_dir, "incoming")
    tmp_path = os.path.join(tmp_dir, name + ".part")
    final_path = os.path.join(incoming_dir, name)
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640)
    try:
        try:
            view = memoryview(raw)
            while view:
                written = os.write(fd, view)
                view = view[written:]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp_path, final_path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    fsync_dir(incoming_dir)


def main(argv):
    """Entry point. argv[1] is the alert file path; other args are ignored."""
    if len(argv) < 2:
        fail("usage: custom-ai-triage <alert_file> [ignored args]", code=2)
    spool_dir = os.environ.get("SOC_AI_SPOOL_DIR", DEFAULT_SPOOL_DIR)
    try:
        raw, alert = read_alert(argv[1])
        name = spool_name(raw, alert)
        write_atomically(spool_dir, name, raw)
    except OSError as error:
        # Only the error type and errno: never file content.
        fail("could not spool alert (%s, errno %s)" % (type(error).__name__, error.errno))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
