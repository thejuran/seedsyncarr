"""
Read-only queue precheck for the production queue-check probe.

Piped on stdin into a running SeedSyncarr container:
    docker exec -i -e PROBE_NAME=<name> -w /app/python <container> python3 -

It reads the application's own configuration from the application's own API
inside the container, and for every enabled Sonarr/Radarr integration:
  - checks the instance identity at <configured url>/api/v3/system/status,
  - fetches <configured url>/api/v3/queue/details exactly the way the
    application's queue client does (same path, timeout, size limit, no
    redirects),
  - validates every record with the application's own record rule, and
  - counts the records whose basename, by the application's own rule,
    equals PROBE_NAME.

It sends GET requests only and changes nothing. It never prints the
configuration, an API key, a header, a URL path, a response body or an
exception message.

Output lines (only these forms):
    TARGET <code> host=<host:port>
    IDENTITY <code> appName=<value> version=<value> ok
    QUEUE <code> records=<n> matches=<m>
    PRECHECK ok targets=<codes>                          (exit 0)
    PRECHECK FAIL <code or -> <reason>                   (exit 1)
An invalid PROBE_NAME exits 2 before any request is made.
"""

import json
import os
import re
import sys
import urllib.parse

CONFIG_URL = "http://127.0.0.1:8800/server/config/get"

PROBE_NAME_RE = re.compile(r"^SSA130\.ProdProbe\.[0-9]{14}$")
VERSION_RE = re.compile(r"^[0-9A-Za-z.+\-]{1,40}$")
REDACTED = "**REDACTED**"

# (code, expected appName, url field, key field)
ARRS = (
    ("sonarr", "Sonarr", "sonarr_url", "sonarr_api_key"),
    ("radarr", "Radarr", "radarr_url", "radarr_api_key"),
)


class _Fail(Exception):
    def __init__(self, code, reason):
        super().__init__(reason)
        self.code = code
        self.reason = reason


def _read_bounded(response, limit, chunk_bytes):
    buf = bytearray()
    for chunk in response.iter_content(chunk_size=chunk_bytes):
        buf.extend(chunk)
        if len(buf) > limit:
            return None
    return bytes(buf)


def _check_target(code, app_name, url, raw_key, probe_name, mods):
    requests = mods["requests"]
    client = mods["ArrQueueClient"]
    to_record = mods["_to_record"]
    basename = mods["_basename"]

    if not isinstance(url, str) or not url:
        raise _Fail(code, "url")
    try:
        parts = urllib.parse.urlsplit(url)
        has_creds = parts.username is not None or parts.password is not None
    except ValueError:
        raise _Fail(code, "url")
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc or has_creds or "@" in parts.netloc:
        raise _Fail(code, "url")
    print("TARGET {} host={}".format(code, parts.netloc))

    if raw_key == REDACTED:
        # The API returned redacted keys: the configuration was not readable in full.
        raise _Fail("-", "config")
    key = mods["normalize_arr_api_key"](raw_key)
    if not mods["is_valid_arr_api_key"](key):
        raise _Fail(code, "key")

    base = url.rstrip("/")
    headers = {"X-Api-Key": key}

    # Identity of the instance at the configured URL.
    try:
        response = requests.get(base + "/api/v3/system/status", headers=headers,
                                timeout=client.TIMEOUT, allow_redirects=False, stream=True)
        try:
            if response.status_code != 200:
                raise _Fail(code, "identity")
            body = _read_bounded(response, client.MAX_RESPONSE_BYTES, client.CHUNK_BYTES)
        finally:
            response.close()
    except _Fail:
        raise
    except Exception as e:
        raise _Fail(code, "request_error:" + type(e).__name__)
    if body is None:
        raise _Fail(code, "identity")
    try:
        status = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise _Fail(code, "identity")
    if not isinstance(status, dict) or status.get("appName") != app_name:
        raise _Fail(code, "identity")
    version = status.get("version")
    if not isinstance(version, str) or not VERSION_RE.match(version):
        version = "?"
    print("IDENTITY {} appName={} version={} ok".format(code, app_name, version))

    # The queue, read the way the application reads it.
    try:
        response = requests.get(base + client.QUEUE_PATH, headers=headers,
                                timeout=client.TIMEOUT, allow_redirects=False, stream=True)
        try:
            if response.status_code != 200:
                raise _Fail(code, "http_{}".format(int(response.status_code)))
            body = _read_bounded(response, client.MAX_RESPONSE_BYTES, client.CHUNK_BYTES)
        finally:
            response.close()
    except _Fail:
        raise
    except Exception as e:
        raise _Fail(code, "request_error:" + type(e).__name__)
    if body is None:
        raise _Fail(code, "too_large")
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise _Fail(code, "unparseable")
    if not isinstance(payload, list):
        raise _Fail(code, "not_a_list")

    matches = 0
    for raw in payload:
        record = to_record(raw)
        if record is None:
            raise _Fail(code, "bad_record")
        output_path = raw.get("outputPath")
        name = basename(output_path) if output_path else None
        if name != record.basename:
            # The two application rules disagree: do not guess.
            raise _Fail(code, "bad_record")
        if name is not None and name == probe_name:
            matches += 1
    print("QUEUE {} records={} matches={}".format(code, len(payload), matches))
    if matches != 0:
        raise _Fail(code, "match_found")


def run_precheck(config_url, probe_name):
    """Run the precheck against the configuration at `config_url`. Returns the exit status."""
    if not isinstance(probe_name, str) or not PROBE_NAME_RE.match(probe_name):
        sys.stderr.write("invalid PROBE_NAME\n")
        return 2

    try:
        try:
            import requests
            from common import normalize_arr_api_key, is_valid_arr_api_key
            from controller.arr_queue import ArrQueueClient, _basename, _to_record
        except Exception:
            raise _Fail("-", "import")
        mods = {
            "requests": requests,
            "normalize_arr_api_key": normalize_arr_api_key,
            "is_valid_arr_api_key": is_valid_arr_api_key,
            "ArrQueueClient": ArrQueueClient,
            "_basename": _basename,
            "_to_record": _to_record,
        }

        try:
            response = requests.get(config_url, timeout=ArrQueueClient.TIMEOUT,
                                    allow_redirects=False, stream=True)
            try:
                if response.status_code != 200:
                    raise _Fail("-", "config")
                body = _read_bounded(response, ArrQueueClient.MAX_RESPONSE_BYTES, ArrQueueClient.CHUNK_BYTES)
            finally:
                response.close()
            if body is None:
                raise _Fail("-", "config")
            config = json.loads(body)
        except _Fail:
            raise
        except Exception:
            raise _Fail("-", "config")
        if not isinstance(config, dict):
            raise _Fail("-", "config")

        targets = []
        for code, app_name, url_field, key_field in ARRS:
            section = config.get(code)
            if not isinstance(section, dict) or not isinstance(section.get("enabled"), bool):
                raise _Fail("-", "config")
            if section["enabled"]:
                targets.append((code, app_name, section.get(url_field), section.get(key_field)))
        del config
        if not targets:
            raise _Fail("-", "no_targets")

        for code, app_name, url, raw_key in targets:
            _check_target(code, app_name, url, raw_key, probe_name, mods)

        print("PRECHECK ok targets={}".format(",".join(t[0] for t in targets)))
        return 0
    except _Fail as f:
        print("PRECHECK FAIL {} {}".format(f.code, f.reason))
        return 1


if __name__ == "__main__":
    sys.exit(run_precheck(CONFIG_URL, os.environ.get("PROBE_NAME", "")))
