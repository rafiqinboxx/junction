#!/usr/bin/env python3
"""Read-only dependency inspection. Does not authenticate or invoke providers."""
import json
import platform
import shutil
import sqlite3
import sys
from zoneinfo import ZoneInfo


def main():
    result = {'python':platform.python_version(), 'platform':sys.platform,
              'supported_runtime':sys.version_info >= (3,9) and sys.platform in {'darwin','linux'},
              'sqlite':sqlite3.sqlite_version, 'timezone_data':str(ZoneInfo('Asia/Kolkata')),
              'codex_on_path':bool(shutil.which('codex')), 'node_on_path':bool(shutil.which('node')),
              'account_authentication':'Not checked', 'google_connectors':'Not checked',
              'local_mode_requires_accounts':False}
    print(json.dumps(result, indent=2))
    return 0 if result['supported_runtime'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
