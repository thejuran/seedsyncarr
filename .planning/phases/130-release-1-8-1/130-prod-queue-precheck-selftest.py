"""
Fixture self-test for 130-prod-queue-precheck.py.

Piped on stdin into a SeedSyncarr container with the precheck's exact bytes in
PRECHECK_B64 (base64):
    docker exec -i -e PRECHECK_B64=<b64> -w /app/python <container> python3 -

It loads the precheck without running its __main__ branch, serves made-up
data from a stand-in HTTP server on 127.0.0.1 (a free port, inside the
container), and calls the precheck's entry function once per case. It makes no
request to any other host and changes nothing.
"""

import base64
import contextlib
import hashlib
import io
import json
import os
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PROBE = "SSA130.ProdProbe.20261129000000"
FAKE_KEY = "selftestFAKEkey0000000000000000aa"
BODY_SENTINEL = "BODYSENTINELxyz"
URL_PREFIX = "/fakearr"

STATE = {}

LINE_FORMS = re.compile(
    r"^(TARGET [a-z]+ host=[0-9A-Za-z.:\[\]-]+"
    r"|IDENTITY [a-z]+ appName=(Sonarr|Radarr) version=[0-9A-Za-z.+?-]+ ok"
    r"|QUEUE [a-z]+ records=[0-9]+ matches=[0-9]+"
    r"|PRECHECK ok targets=[a-z,]+"
    r"|PRECHECK FAIL (sonarr|radarr|-) [a-z_0-9:A-Z]+)$"
)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/server/config/get":
            self._send(200, STATE["config"])
            return
        if self.headers.get("X-Api-Key") != FAKE_KEY:
            self._send(401, {"error": BODY_SENTINEL})
            return
        if self.path == URL_PREFIX + "/api/v3/system/status":
            self._send(200, {"appName": STATE["app_name"], "version": "5.0.0.1", "note": BODY_SENTINEL})
            return
        if self.path == URL_PREFIX + "/api/v3/queue/details":
            self._send(STATE["queue_code"], STATE["queue_body"])
            return
        self._send(404, {"error": BODY_SENTINEL})


def rec(output_path, title=BODY_SENTINEL, has_path=True):
    r = {"downloadId": "ABC" + title[:3], "status": "downloading", "sizeleft": 0, "title": title}
    if has_path:
        r["outputPath"] = output_path
    return r


def main():
    src = base64.b64decode(os.environ["PRECHECK_B64"])
    print("SRC_SHA256=" + hashlib.sha256(src).hexdigest())
    ns = {"__name__": "precheck_under_test"}
    exec(compile(src, "precheck", "exec"), ns)
    run_precheck = ns["run_precheck"]

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = "http://127.0.0.1:{}".format(port)
    config_url = base + "/server/config/get"
    arr_url = base + URL_PREFIX

    def config(sonarr_enabled=True, radarr_enabled=False):
        return {
            "sonarr": {"enabled": sonarr_enabled, "sonarr_url": arr_url, "sonarr_api_key": "  " + FAKE_KEY + " "},
            "radarr": {"enabled": radarr_enabled, "radarr_url": "", "radarr_api_key": ""},
        }

    none_matching = [rec("/downloads/Other.Show.S01E01"), rec(None), rec("", has_path=False)]
    cases = [
        (1, config(), "Sonarr", 200, none_matching,
         "PRECHECK ok targets=sonarr", 0, "QUEUE sonarr records=3 matches=0"),
        (2, config(), "Sonarr", 200, [rec("/downloads/Other"), rec("/data/complete/" + PROBE)],
         "PRECHECK FAIL sonarr match_found", 1, "QUEUE sonarr records=2 matches=1"),
        (3, config(), "Sonarr", 200, [rec("/data/" + PROBE.lower()), rec("/data/" + PROBE + "/" + PROBE + ".mkv")],
         "PRECHECK ok targets=sonarr", 0, "QUEUE sonarr records=2 matches=0"),
        (4, config(), "Sonarr", 200, [rec("/downloads/Other"), rec(12345)],
         "PRECHECK FAIL sonarr bad_record", 1, None),
        (5, config(), "Sonarr", 200, {"records": [], "note": BODY_SENTINEL},
         "PRECHECK FAIL sonarr not_a_list", 1, None),
        (6, config(), "Radarr", 200, none_matching,
         "PRECHECK FAIL sonarr identity", 1, None),
        (7, config(False, False), "Sonarr", 200, none_matching,
         "PRECHECK FAIL - no_targets", 1, None),
        (8, config(), "Sonarr", 503, {"error": BODY_SENTINEL},
         "PRECHECK FAIL sonarr http_503", 1, None),
    ]

    failed = []
    try:
        for n, cfg, app_name, queue_code, queue_body, want_last, want_rc, want_line in cases:
            STATE.update(config=cfg, app_name=app_name, queue_code=queue_code, queue_body=queue_body)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = run_precheck(config_url, PROBE)
            lines = buf.getvalue().splitlines()
            problems = []
            if not lines or lines[-1] != want_last:
                problems.append("last_line")
            if rc != want_rc:
                problems.append("exit")
            if want_line is not None and want_line not in lines:
                problems.append("queue_line")
            for line in lines:
                if (FAKE_KEY in line or BODY_SENTINEL in line or URL_PREFIX in line
                        or "/api/" in line or "/server/" in line):
                    problems.append("leak")
                if not LINE_FORMS.match(line):
                    problems.append("form")
            print("CASE {} {} rc={} last={}".format(n, "ok" if not problems else "FAIL:" + ",".join(sorted(set(problems))),
                                                   rc, lines[-1] if lines and LINE_FORMS.match(lines[-1]) else "?"))
            if problems:
                failed.append(n)
    finally:
        server.shutdown()
        server.server_close()

    if failed:
        print("SELFTEST FAIL cases={}".format(",".join(str(n) for n in failed)))
        return 1
    print("SELFTEST ok cases={}".format(len(cases)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
