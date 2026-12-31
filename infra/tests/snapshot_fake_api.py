#!/usr/bin/env python3
"""The part of the Proxmox API that roles/proxmox_snapshot calls, for
snapshot_e2e.sh. Usage: snapshot_fake_api.py DIR

DIR/snapshots holds the snapshot names of guest 100, one per line, and
DIR/snapshots-VMID those of any other guest. They are read on every call,
so the test sets them up and reads them back. DIR/log gets one line per
call, DIR/port the port once the server listens.
"""
import json
import os
import re
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, unquote

DIR = sys.argv[1]
LXC = re.compile(r"/api2/json/nodes/stubnode/lxc/([0-9]+)/snapshot(?:/([^/]+))?")
TASKS = "/api2/json/nodes/stubnode/tasks/"
TOKEN = "PVEAPIToken=test@pam!stub=stub-secret"
UPID = "UPID:stubnode:00000001:00000001:00000001:vzsnapshot:%s:test@pam!stub:"


def path_of(vmid):
    name = "snapshots" if vmid == "100" else "snapshots-" + vmid
    return os.path.join(DIR, name)


def load(vmid):
    with open(path_of(vmid)) as f:
        return f.read().split()


def save(vmid, names):
    with open(path_of(vmid), "w") as f:
        f.write("".join(n + "\n" for n in names))


class Handler(BaseHTTPRequestHandler):
    def reply(self, code, data=None):
        body = json.dumps({"data": data}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def handle_call(self):
        with open(os.path.join(DIR, "log"), "a") as f:
            f.write("%s %s\n" % (self.command, self.path))
        length = int(self.headers.get("Content-Length") or 0)
        form = parse_qs(self.rfile.read(length).decode())
        if self.headers.get("Authorization") != TOKEN:
            return self.reply(401)
        path = unquote(self.path)
        if self.command == "GET" and path.startswith(TASKS) and path.endswith("/status"):
            return self.reply(200, {"status": "stopped", "exitstatus": "OK"})
        match = LXC.fullmatch(path)
        if not match:
            return self.reply(404)
        vmid, name = match.groups()
        names = load(vmid)
        if self.command == "GET" and name is None:
            # The real listing always has "current" for the running state.
            return self.reply(200, [{"name": n} for n in names + ["current"]])
        if self.command == "POST" and name is None:
            save(vmid, names + [form["snapname"][0]])
            return self.reply(200, UPID % vmid)
        if self.command == "DELETE" and name is not None:
            if name not in names:
                return self.reply(500)
            save(vmid, [n for n in names if n != name])
            return self.reply(200, UPID % vmid)
        return self.reply(404)

    do_GET = do_POST = do_DELETE = handle_call

    def log_message(self, *args):
        pass


server = HTTPServer(("127.0.0.1", 0), Handler)
with open(os.path.join(DIR, "port.tmp"), "w") as f:
    f.write(str(server.server_port))
os.rename(os.path.join(DIR, "port.tmp"), os.path.join(DIR, "port"))
server.serve_forever()
