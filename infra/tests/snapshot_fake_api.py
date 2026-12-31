#!/usr/bin/env python3
"""The part of the Proxmox API that roles/proxmox_snapshot calls, for
snapshot_e2e.sh. Usage: snapshot_fake_api.py DIR

DIR/snapshots holds one snapshot name per line and is read on every call,
so the test sets it up and reads it back. DIR/log gets one line per call,
DIR/port the port once the server listens.
"""
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, unquote

DIR = sys.argv[1]
LXC = "/api2/json/nodes/stubnode/lxc/100/snapshot"
TASKS = "/api2/json/nodes/stubnode/tasks/"
TOKEN = "PVEAPIToken=test@pam!stub=stub-secret"
UPID = "UPID:stubnode:00000001:00000001:00000001:vzsnapshot:100:test@pam!stub:"


def load():
    with open(os.path.join(DIR, "snapshots")) as f:
        return f.read().split()


def save(names):
    with open(os.path.join(DIR, "snapshots"), "w") as f:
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
        names = load()
        if self.command == "GET" and self.path == LXC:
            # The real listing always has "current" for the running state.
            return self.reply(200, [{"name": n} for n in names + ["current"]])
        if self.command == "POST" and self.path == LXC:
            save(names + [form["snapname"][0]])
            return self.reply(200, UPID)
        if self.command == "DELETE" and self.path.startswith(LXC + "/"):
            name = self.path[len(LXC) + 1:]
            if name not in names:
                return self.reply(500)
            save([n for n in names if n != name])
            return self.reply(200, UPID)
        if self.command == "GET" and unquote(self.path) == TASKS + UPID + "/status":
            return self.reply(200, {"status": "stopped", "exitstatus": "OK"})
        return self.reply(404)

    do_GET = do_POST = do_DELETE = handle_call

    def log_message(self, *args):
        pass


server = HTTPServer(("127.0.0.1", 0), Handler)
with open(os.path.join(DIR, "port.tmp"), "w") as f:
    f.write(str(server.server_port))
os.rename(os.path.join(DIR, "port.tmp"), os.path.join(DIR, "port"))
server.serve_forever()
