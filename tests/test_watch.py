"""filament-watch against a fake Filament server and a fake `claude`.

The fake server speaks just enough MCP (initialize, poll_work,
message_principal) and the wake URL. The fake `claude` records its arguments
and answers like Claude Code: a stream-json tool result for a fetch session,
DELIVERED for a steering dispatcher, a JSON result for a work session.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "filament-watch/filament-watch"
BASH = os.environ.get("FILAMENT_WATCH_TEST_BASH", "bash")

# On Windows the watcher runs under Git Bash, as the desktop app runs it:
# set FILAMENT_WATCH_TEST_BASH to Git's bash.exe (System32's bash is WSL's).
WINDOWS = os.name == "nt"
# Windows starts processes several times slower; waits and fake sessions
# stretch by this much there.
SLOW = 3 if WINDOWS else 1
# The desktop app runs only `filament-watch run` on Windows; login items,
# a detached supervisor and moving older agents are macOS and Linux paths.
posix_only = unittest.skipIf(WINDOWS, "a macOS and Linux path: on Windows the desktop app runs `run` itself")
if WINDOWS:
    _TEMP = Path(tempfile.gettempdir()).resolve().as_posix()


def norm(text):
    """`text` with its paths in one form. Under Git Bash the watcher writes the
    path Python calls C:\\Users\\x as C:/Users/x or /c/Users/x, and Python's
    temp folder as /tmp."""
    text = str(text)
    if not WINDOWS:
        return text
    text = text.replace("\\", "/")
    text = re.sub(r"(?<![\w.~-])/tmp/", _TEMP + "/", text)
    return re.sub(r"(?<![\w.~:-])/([a-zA-Z])/|\b([a-z]):/",
                  lambda m: (m.group(1) or m.group(2)).upper() + ":/", text)


def msys(path):
    """A Windows path as Git Bash names it (C:\\x is /c/x); unchanged elsewhere."""
    if not WINDOWS:
        return str(path)
    path = Path(path)
    return "/" + path.drive[0].lower() + path.as_posix()[len(path.drive):]


def alive(pid):
    """Whether a process still runs. On Windows os.kill(pid, 0) ends it, and
    the watcher's pids are Git Bash's while Python's are Windows'."""
    if not WINDOWS:
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
    check = f"kill -0 {pid} 2>/dev/null || ps -W | awk '$4 == {pid} {{ f = 1 }} END {{ exit !f }}'"
    return subprocess.run([BASH, "-c", check], capture_output=True).returncode == 0


def tool_path(tools):
    """A PATH of `tools` and the system's basic commands, without agent CLIs."""
    if not WINDOWS:
        return f"{tools}:/usr/bin:/bin"
    git = Path(shutil.which(BASH) or BASH).resolve().parents[1]
    return os.pathsep.join([str(tools), str(Path(tools).parent / "bin"), str(git / "usr/bin")])


def add_tool(tools, name):
    """Puts the system's `name` in the folder `tools`."""
    found = shutil.which(name)
    if not WINDOWS:
        os.symlink(found, tools / name)
        return
    # Windows needs a privilege for symlinks, and Git's curl its DLLs.
    (tools / name).write_text(f"#!/bin/sh\nexec '{msys(found)}' \"$@\"\n", newline="\n")


def windows_env(base):
    """On Windows, the profile and %APPDATA% the watcher reads, kept in `base`,
    and a `python3` for the fakes, which Windows' Python may not have."""
    if not WINDOWS:
        return {}
    bin_dir = base / "bin"
    bin_dir.mkdir(exist_ok=True)
    # Git Bash runs a script named claude.exe (the fake desktop Claude Code)
    # as .../claude.
    (bin_dir / "python3").write_text(
        "#!/bin/sh\n"
        "case $1 in *.exe) ;; *) [ -e \"$1.exe\" ] && { f=$1.exe; shift; set -- \"$f\" \"$@\"; } ;; esac\n"
        f"exec '{msys(sys.executable)}' \"$@\"\n", newline="\n")
    return {"USERPROFILE": str(base), "APPDATA": str(base / "AppData/Roaming"),
            "LOCALAPPDATA": str(base / "AppData/Local"), "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
            # The fakes print what Claude Code prints, in UTF-8.
            "PYTHONUTF8": "1",
            "PATH": os.pathsep.join([str(bin_dir), os.environ["PATH"]])}


def end_tree(proc):
    """Ends a process and everything it started; on Windows Git Bash's
    children outlive a plain kill and keep their parent's pipes open."""
    if proc.poll() is None:
        if WINDOWS:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
        else:
            proc.kill()
    proc.wait(timeout=30)


def run(args, timeout, **kwargs):
    """subprocess.run, but at the timeout it ends the whole tree: on Windows
    a child left running would keep the pipes open, and the run waiting."""
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        end_tree(proc)
        raise
    return subprocess.CompletedProcess(args, proc.returncode, out, err)


def app_data(home):
    """The folder the desktop app's data folder is in."""
    return Path(home) / ("AppData/Roaming" if WINDOWS else "Library/Application Support")

FAKE_CLAUDE = r'''#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path

args = sys.argv[1:]
fake = Path(os.environ["FAKE_DIR"])
with open(fake / "calls.jsonl", "a") as f:
    f.write(json.dumps({"args": args, "token": "FILAMENT_AGENT_TOKEN" in os.environ}) + "\n")

def value(flag):
    return args[args.index(flag) + 1] if flag in args else None

if args[:2] == ["auth", "status"]:
    # Exits 1 without a sign-in of its own, as Claude Code does.
    signed_in = os.environ.get("FAKE_SIGNED_IN", "1") == "1"
    print(json.dumps({"loggedIn": signed_in}))
    sys.exit(0 if signed_in else 1)
if args[:1] == ["mcp"]:
    # `claude mcp add/remove`, as `filament-watch login` runs them. Local
    # scope lands under the folder in ~/.claude.json, as Claude Code keeps it.
    with open(fake / "mcp.jsonl", "a") as f:
        f.write(json.dumps({"args": args, "cwd": os.getcwd()}) + "\n")
    config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home(), ".claude.json")
    data = json.loads(config.read_text()) if config.exists() else {}
    servers = data.setdefault("projects", {}).setdefault(os.getcwd().replace("\\", "/"), {}).setdefault("mcpServers", {})
    if args[1] == "add":
        servers[args[6]] = {"type": "http", "url": args[7]}
    elif args[1] == "remove":
        servers.pop(args[-1], None)
    config.write_text(json.dumps(data))
    sys.exit(0)
prompt = value("-p") or ""
error = os.environ.get("FAKE_ERROR")
if error and (prompt.startswith(("/filament:filament-agent ", "/filament-agent "))
              or (value("--output-format") == "json" and "steering dispatcher" not in prompt)):
    # Claude Code reports a failure such as a lost login on stdout, not stderr.
    print(json.dumps({"type": "result", "is_error": True, "result": error}))
    sys.exit(1)
if prompt.startswith(("/filament:filament-agent ", "/filament-agent ")):
    # The kit's first run: names the agent, writes its agent file, says hello.
    name_file = Path(".filament-agent-name")
    slug = prompt.split(" ", 1)[1].strip()
    home_file = Path(os.environ["FILAMENT_AGENTS_DIR"], slug, "filament-agent.md")
    mode = os.environ.get("FAKE_FIRST_RUN")
    if mode in ("greeted", "signed_out_once"):
        attempt = fake / "first-attempt"
        first = not attempt.exists()
        attempt.touch()
        if mode == "signed_out_once" and first:
            print(json.dumps({"type": "result", "is_error": True,
                              "result": "Not logged in. Please run /login"}))
            sys.exit(1)
        if mode == "greeted" or not first:
            with (fake / "hellos").open("a") as log:
                log.write("hello\n")
            print(json.dumps({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": "hello", "name": "mcp__filament-tester__post_message"}]}}))
            print(json.dumps({"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": "hello", "content": [
                    {"type": "text", "text": json.dumps({"event_id": "$hello"})}]}]}}))
        if first or (home_file.exists() and "## Standing instructions" in home_file.read_text()):
            if home_file.exists():
                (fake / "first-session-file").write_text(home_file.read_text())
            print(json.dumps({"type": "result", "is_error": False}))
            sys.exit(0)
    if os.environ.get("FAKE_FIRST_RUN_SECONDS"):
        # Streams its first events, then takes a while, as a real one does.
        print(json.dumps({"type": "system", "subtype": "init"}), flush=True)
        for tool in os.environ.get("FAKE_FIRST_RUN_TOOLS", "get_self").split(","):
            print(json.dumps({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": f"mcp__filament-{slug}__{tool}"}]}}), flush=True)
        time.sleep(float(os.environ["FAKE_FIRST_RUN_SECONDS"]))
    if os.environ.get("FAKE_FIRST_RUN") == "fail":
        pass
    elif os.environ.get("FAKE_FIRST_RUN") == "flat":
        # A plugin from before agent homes writes ~/.filament/agents/<id>.md.
        Path(os.environ["FILAMENT_AGENTS_DIR"], slug + ".md").write_text(
            f"---\nserver: filament-tester\ndir: {os.getcwd()}\nbackchannel: '!bc:x'\n"
            f"user_id: '@a:x'\n---\n# Cool Agent\n\n## Who I am\nAn older plugin's agent.\n")
    elif home_file.exists():
        # A home's agent file gets its user_id and the body under its title.
        text = home_file.read_text().replace("---\n", "---\nuser_id: '@a:x'\n", 1)
        home_file.write_text(text + "\n## Who I am\nA test agent.\n")
    elif name_file.exists() or os.environ.get("FAKE_FIRST_RUN_ALWAYS"):
        Path(os.environ["FILAMENT_AGENTS_DIR"], slug + ".md").write_text(
            f"---\nserver: filament-{slug}\ndir: {os.getcwd()}\n---\n# {slug}\n")
        name_file.unlink(missing_ok=True)
    print(json.dumps({"type": "result", "is_error": False}))
elif value("--output-format") == "stream-json":
    tool = (value("--allowedTools") or "").split("__")[-1]
    queue = sorted((fake / "fetch" / tool).glob("*.json")) if (fake / "fetch" / tool).is_dir() else []
    text = queue[0].read_text() if queue else json.dumps({"work": [], "cursor": None})
    if queue:
        queue[0].unlink()
    print(json.dumps({"type": "system", "subtype": "init"}))
    print(json.dumps({"type": "user", "message": {"content": [
        {"type": "tool_result", "content": [{"type": "text", "text": text}]}]}}))
    print(json.dumps({"type": "result", "is_error": False}))
elif "steering dispatcher" in prompt:
    print(os.environ.get("FAKE_DISPATCH", "DELIVERED"))
else:
    time.sleep(float(os.environ.get("FAKE_WORK_SECONDS", "0.3")))
    (fake / "done").mkdir(exist_ok=True)
    (fake / "done" / str(time.time())).write_text("")
    if os.environ.get("FAKE_API_ERROR"):
        # Claude Code's result when the API refused the turn.
        print(json.dumps({"type": "result", "is_error": True, "terminal_reason": "api_error",
                          "api_error": os.environ["FAKE_API_ERROR"],
                          "result": os.environ.get("FAKE_API_RESULT", "You've hit your limit")}))
        sys.exit(1)
    print(json.dumps({"type": "result", "is_error": False, "total_cost_usd": 0.01,
                      "session_id": value("--session-id") or value("--resume")}))
'''


FAKE_PI = r'''#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path

fake = Path(os.environ["FAKE_DIR"])
marker = Path(os.environ["PI_CODING_AGENT_DIR"], "filament-watch.json")
with open(fake / "pi.jsonl", "a") as f:
    f.write(json.dumps({"args": sys.argv[1:], "pid": os.getpid(), "cwd": os.getcwd(),
                        "agent_dir": os.environ.get("PI_CODING_AGENT_DIR"),
                        "listener_id": os.environ.get("FILAMENT_WATCH_LISTENER_ID"),
                        "marker": json.loads(marker.read_text()) if marker.exists() else None}) + "\n")
if os.environ.get("FAKE_PI_REFUSED"):
    paused = Path(os.environ["PI_CODING_AGENT_DIR"], "filament")
    paused.mkdir(parents=True, exist_ok=True)
    (paused / "paused.json").write_text(json.dumps({"reason": "credential rejected", "at": 1}))
if os.environ.get("FAKE_PI_EXIT"):
    sys.exit(1)
sys.stdin.read()
(fake / "pi-eof").write_text("")
'''


FAKE_CODEX = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
if sys.argv[1] != "exec":
    sys.exit(0)
fake = Path(os.environ["FAKE_DIR"])
with (fake / "codex.jsonl").open("a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\n")
print(json.dumps({"type": "thread.started", "thread_id": "t1"}))
if "FAKE_ERROR" not in os.environ:
    print(json.dumps({"type": "turn.completed"}))
    (fake / "done").mkdir(exist_ok=True)
    (fake / "done" / str(os.getpid())).touch()
    sys.exit(0)
# Codex reports a failed turn in its --json events on stdout.
error = {"message": os.environ["FAKE_ERROR"]}
if os.environ.get("FAKE_CODEX_CODE"):
    error["code"] = os.environ["FAKE_CODEX_CODE"]
print(json.dumps({"type": "turn.failed", "error": error}))
sys.exit(1)
'''


FAKE_CODEX_MCP = r'''#!/usr/bin/env python3
import json, os, sys
with open(os.path.join(os.environ["FAKE_DIR"], "codex-mcp.jsonl"), "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\n")
'''


FAKE_LAUNCHCTL = r'''#!/usr/bin/env python3
import json, os, plistlib, stat, subprocess, sys
RUNS = True
with open(os.path.join(os.environ["FAKE_DIR"], "launchctl.log"), "a") as f:
    f.write(" ".join(sys.argv[1:]) + "\n")
if sys.argv[1:2] == ["bootstrap"] and os.environ.get("FAKE_LAUNCHCTL_FAILS"):
    sys.exit(5)
if RUNS and sys.argv[1:2] == ["bootstrap"]:
    with open(sys.argv[3], "rb") as f:
        job = plistlib.load(f)
    with open(os.path.join(os.environ["FAKE_DIR"], "last-job.json"), "w") as f:
        json.dump({"path": sys.argv[3], "mode": stat.S_IMODE(os.stat(sys.argv[3]).st_mode), "job": job}, f)
    out = open(job["StandardOutPath"], "a")
    env = {**os.environ, **job.get("EnvironmentVariables", {})}
    subprocess.Popen(job["ProgramArguments"], cwd=job["WorkingDirectory"], env=env, stdin=subprocess.DEVNULL,
                     stdout=out, stderr=out, start_new_session=True)
'''


def iso_in(seconds):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + seconds))


def message_item(event_id, room="!room:x", thread=None, principal=True, backchannel=True):
    return {
        "kind": "message",
        "channel_id": room,
        "thread_id": thread,
        "is_backchannel": backchannel,
        "messages": [{"event_id": event_id, "body": "hi", "is_from_principal": principal}],
        "reply_with": {"tool": "post_message", "args": {"channel": room, "in_reply_to": event_id}},
    }


class FakeFilament:
    """Answers poll_work from a script of batches; each batch may wait until
    some number of work sessions have finished."""

    def __init__(self, fake_dir):
        self.fake_dir = fake_dir
        self.batches = []
        self.wakes = []
        self.wake_hold = 0
        self.wake_requests = 0
        self.calls = []
        self.agent_token = "fmcp_testtoken"
        self.status_for_poll = 200
        self.initialize_error = None
        self.initialized_status = 202
        # Tools answered as a server without them answers: unknown tool.
        self.missing_tools = set()
        # Reports to the health endpoint, and what it answers.
        self.healths = []
        self.health_status = 200
        # Answers for poll_work while another listener holds the lease.
        self.elsewhere = []
        # Wake URL hits answered as from a listener that lost its lease.
        self.wake_elsewhere = 0
        # The device grant: token polls answered pending before the approval
        # (None: never approved), or an error that ends the sign-in.
        self.pending_polls = 1
        self.device_error = None
        self.device_error_description = None
        self.device_requests = []
        self.registered = []
        self.token_polls = []
        self.granted_user_id = "@a:x"
        handler = self._handler()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def finished_sessions(self):
        done = self.fake_dir / "done"
        return len(list(done.iterdir())) if done.is_dir() else 0

    def next_batch(self, cursor):
        # A batch with `hold` keeps the poll waiting, as a long poll does.
        deadline = time.time() + 10
        while (self.batches and self.batches[0].get("hold") and time.time() < deadline
               and self.finished_sessions() < self.batches[0].get("after_sessions", 0)):
            time.sleep(0.05)
        if self.batches and self.finished_sessions() >= self.batches[0].get("after_sessions", 0):
            return self.batches.pop(0)["result"]
        return {"work": [], "cursor": cursor}

    def _handler(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, code, body=None, headers=None):
                data = b"" if body is None else json.dumps(body).encode()
                self.send_response(code)
                self.send_header("content-type", "application/json")
                for key, value in (headers or {}).items():
                    self.send_header(key, value)
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if not self.path.startswith("/wake"):
                    return self._send(404, {})
                if self.headers.get("authorization") != "Wake tok":
                    return self._send(401, {})
                fake.wake_requests += 1
                if fake.wake_elsewhere:
                    fake.wake_elsewhere -= 1
                    return self._send(409, {"error": "LISTENING_ELSEWHERE", "listening_elsewhere": {
                        "listener_id": "fw:other:x", "since": "2026-11-30T10:00:00Z",
                        "expires_at": "2026-11-30T10:00:01Z"}})
                # Held like a long poll that has nothing yet.
                time.sleep(fake.wake_hold)
                pending = fake.wakes.pop(0) if fake.wakes else 0
                self._send(200, {"pending": pending})

            def oauth(self, raw):
                path = self.path.split("/oauth", 1)[1]
                if path == "/register":
                    body = json.loads(raw)
                    fake.registered.append(body)
                    return self._send(201, {"client_id": "cl_1", "client_name": body["client_name"]})
                form = {k: v[0] for k, v in parse_qs(raw.decode()).items()}
                if form.get("client_id") != "cl_1":
                    return self._send(400, {"error": "invalid_client"})
                if path == "/device_authorization":
                    fake.device_requests.append(form)
                    return self._send(200, {"device_code": "dev_secret", "user_code": "BCDF-GHJK",
                                            "verification_uri": f"{fake.url}/device",
                                            "verification_uri_complete": f"{fake.url}/device?user_code=BCDF-GHJK",
                                            "expires_in": 3 * SLOW, "interval": 0})
                if path == "/token":
                    fake.token_polls.append(form)
                    if form.get("device_code") != "dev_secret":
                        return self._send(400, {"error": "invalid_grant"})
                    if fake.device_error:
                        return self._send(400, {"error": fake.device_error,
                                                "error_description": fake.device_error_description})
                    if fake.pending_polls is None or len(fake.token_polls) <= fake.pending_polls:
                        return self._send(400, {"error": "authorization_pending"})
                    return self._send(200, {"access_token": "fmcp_testtoken", "token_type": "Bearer",
                                            "agent_user_id": "@a:x", "principal_user_id": "@p:x"})
                return self._send(404, {})

            def do_POST(self):
                raw = self.rfile.read(int(self.headers["content-length"]))
                if "/oauth/" in self.path:
                    return self.oauth(raw)
                body = json.loads(raw or b"{}")
                if self.path == "/mcp/agents/health":
                    fake.healths.append({"auth": self.headers.get("authorization"), "body": body})
                    if fake.health_status != 200:
                        return self._send(fake.health_status, {})
                    return self._send(200, {"ok": True, "health": {"status": body.get("status")}})
                if self.headers.get("authorization") != f"Bearer {fake.agent_token}":
                    return self._send(401, {})
                method = body.get("method")
                if method == "initialize":
                    if fake.initialize_error is not None:
                        return self._send(200, {"jsonrpc": "2.0", "id": body["id"], "error": {
                            "code": fake.initialize_error, "message": "Credential rejected"}})
                    return self._send(200, {"jsonrpc": "2.0", "id": body["id"], "result": {
                        "protocolVersion": "2025-03-26"}}, {"mcp-session-id": "s1"})
                if method == "notifications/initialized":
                    return self._send(fake.initialized_status)
                params = body["params"]
                fake.calls.append(params)
                if params["name"] == "poll_work":
                    if fake.status_for_poll != 200:
                        return self._send(fake.status_for_poll, {})
                    if params["arguments"].get("release_listener"):
                        result = {"work": [], "released": True}
                    elif fake.elsewhere:
                        result = {"listening_elsewhere": fake.elsewhere.pop(0),
                                  "hint": "Another listener is answering this agent's pushed work."}
                    else:
                        result = fake.next_batch(params["arguments"].get("cursor"))
                elif params["name"] in fake.missing_tools:
                    return self._send(200, {"jsonrpc": "2.0", "id": body["id"], "error": {
                        "code": -32602, "message": f"Unknown tool: {params['name']}"}})
                elif params["name"] == "get_self":
                    result = {"user_id": fake.granted_user_id, "owner_id": "@owner:x"}
                elif params["name"] == "get_backchannel":
                    result = {"cc_room_id": "!bc:x"}
                else:
                    result = {"ok": True}
                self._send(200, {"jsonrpc": "2.0", "id": body["id"], "result": {
                    "content": [{"type": "text", "text": json.dumps(result)}]}})

        return Handler

    def close(self):
        self.server.shutdown()


@unittest.skipUnless(shutil.which("jq") and shutil.which("curl"), "needs jq and curl")
class WatchTests(unittest.TestCase):
    def setUp(self):
        # On Windows a process that just stopped can hold its folder a moment longer.
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=WINDOWS)
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.fake_dir = base / "fake"
        self.fake_dir.mkdir()
        # The agent's folder holds the watcher, its settings and its state.
        self.folder = base / "Filament Agents" / "Tester"
        self.folder.mkdir(parents=True)
        self.watch = self.folder / "filament-watch"
        shutil.copy(SCRIPT, self.watch)
        self.conf = self.folder / "filament-watch.conf"
        self.conf.write_text("agent=tester\nserver=filament-tester\nengine=claude\n")
        self.state = self.folder / ".filament-watch"
        self.agents = base / "agents"
        self.agents.mkdir()
        (self.agents / "tester.md").write_text(
            f"---\nserver: filament-tester\ndir: {self.folder}\nautostart: off\n---\n# Tester\n\nA test agent.\n"
        )
        self.claude = base / "claude"
        # Written with \n even on Windows: a \r would end up in the shebang.
        self.claude.write_text(FAKE_CLAUDE, newline="\n")
        self.claude.chmod(0o755)
        self.server = FakeFilament(self.fake_dir)
        self.addCleanup(self.server.close)
        # Claude Code already has the agent's server, as setup leaves it.
        (base / ".claude.json").write_text(json.dumps(
            {"mcpServers": {"filament-tester": {"type": "http", "url": "https://example.invalid/mcp"}}}))
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(base),
            "FILAMENT_AGENTS_DIR": str(self.agents),
            "FILAMENT_WATCH_CLAUDE": str(self.claude),
            "FILAMENT_WATCH_EXIT_IDLE": "1",
            "FAKE_DIR": str(self.fake_dir),
            # On a Mac, start would hand the supervisor to the real launchd:
            # a launchctl that fails sends it down the plain path instead.
            "FILAMENT_WATCH_LAUNCHCTL": "false",
            **windows_env(base),
        }

    def home(self):
        (home,) = [p.parent for p in self.agents.glob("*/filament-agent.md")]
        return home

    def canonical(self):
        return Path(self.env["HOME"]) / ".filament/bin/filament-watch"

    def use_home(self, agent_id="abcd1234", body=True, picked=True, user_id=None):
        """Moves the agent into a home, as setup now makes one. With picked
        False the home is also the folder it works in."""
        home = self.agents / agent_id
        home.mkdir()
        folder = self.folder if picked else home
        identity = f'user_id: "{user_id}"\n' if user_id else ""
        (home / "filament-agent.md").write_text(
            f"---\nid: {agent_id}\nserver: filament-tester\nengine: claude\ndir: {folder}\n{identity}---\n# Tester\n"
            + ("\n## Who I am\nA test agent.\n" if body else ""))
        (self.agents / "tester.md").unlink()
        self.conf.rename(home / "filament-watch.conf")
        self.conf = home / "filament-watch.conf"
        self.state = home / ".filament-watch"
        return home

    def start_watch(self, env, *args):
        proc = self.run_watch(env, "start", *args)
        self.addCleanup(lambda: subprocess.run([BASH, str(self.canonical() if self.canonical().exists() else self.watch),
                                                "stop", str(self.folder)],
                                               env=env, capture_output=True, timeout=120 * SLOW))
        return proc

    def wait_for(self, check, seconds=15):
        deadline = time.time() + seconds * SLOW
        while time.time() < deadline:
            if check():
                return True
            time.sleep(0.2)
        return False

    def token_env(self):
        return {**self.env, "FILAMENT_AGENT_TOKEN": "fmcp_testtoken",
                "FILAMENT_SERVER_URL": f"{self.server.url}/mcp"}

    def run_watch(self, env, *args):
        proc = run([BASH, str(self.watch), *args], env=env, cwd=self.folder.parent, text=True, timeout=60 * SLOW)
        self.log = proc.stderr
        return proc

    def claude_calls(self, kind=None):
        path = self.fake_dir / "calls.jsonl"
        calls = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        def kind_of(call):
            args = call["args"]
            if args[:1] == ["mcp"]:
                return "mcp"
            if args[:1] == ["auth"]:
                return "auth"
            if args[args.index("-p") + 1].startswith(("/filament:filament-agent ", "/filament-agent ")):
                return "work"
            if "stream-json" in args:
                return "fetch"
            if "steering dispatcher" in args[args.index("-p") + 1]:
                return "dispatcher"
            return "work"
        return [c["args"] for c in calls if kind is None or kind_of(c) == kind]

    def value(self, args, flag):
        return args[args.index(flag) + 1]

    def test_a_principal_message_starts_a_session_with_every_tool(self):
        self.server.batches = [{"result": {"work": [message_item("$e1")], "cursor": "c1"}}]
        self.run_watch(self.token_env(), "run")
        work = self.claude_calls("work")
        self.assertEqual(len(work), 1, self.log)
        args = work[0]
        self.assertIn("--session-id", args)
        self.assertEqual(self.value(args, "--permission-mode"), "auto")
        self.assertIn("Mode: principal", self.value(args, "-p"))
        self.assertIn("$e1", self.value(args, "-p"))
        self.assertIn("mcp__filament-tester__*", self.value(args, "--append-system-prompt"))
        self.assertEqual((self.state / "cursor").read_text().strip(), "c1")
        # The next poll passes the cursor, which acknowledges the work.
        polls = [c["arguments"] for c in self.server.calls if c["name"] == "poll_work"]
        self.assertEqual(polls[1].get("cursor"), "c1")

    def test_the_token_never_reaches_a_claude_session(self):
        self.server.batches = [{"result": {"work": [message_item("$e1")], "cursor": "c1"}}]
        self.run_watch(self.token_env())
        calls = [json.loads(line) for line in (self.fake_dir / "calls.jsonl").read_text().splitlines()]
        self.assertTrue(calls)
        self.assertFalse(any(c["token"] for c in calls))

    def test_a_lost_server_is_added_again_with_the_saved_sign_in(self):
        home = self.use_home()
        (Path(self.env["HOME"]) / ".claude.json").write_text(json.dumps({"projects": {}}))
        self.state.mkdir(exist_ok=True)
        (self.state / "token").write_text("fmcp_testtoken\n")
        self.conf.write_text(self.conf.read_text() + f"server_url={self.server.url}/mcp\n")
        self.server.batches = [{"result": {"work": [message_item("$e1")], "cursor": "c1"}},
                               {"hold": True, "after_sessions": 1,
                                "result": {"work": [message_item("$e2")], "cursor": "c2"}}]
        self.run_watch(self.env, "run", str(home))
        self.assertEqual(len(self.claude_calls("work")), 2, self.log)
        # Put back once, before the first session, with the token it already had.
        add = [c for c in self.mcp_calls() if c["args"][1] == "add"]
        self.assertEqual(len(add), 1, self.log)
        self.assertEqual(norm(add[0]["cwd"]), norm(self.folder))
        self.assertEqual(add[0]["args"][1:], ["add", "--scope", "local", "--transport", "http", "filament-tester",
                                             f"{self.server.url}/mcp", "--header",
                                             "Authorization: Bearer fmcp_testtoken"])
        self.assertIn("added it again with the saved sign-in", self.log)
        # Nothing new on Filament's side: no sign-in, no new agent.
        self.assertEqual(self.server.registered, [])
        calls = [json.loads(line) for line in (self.fake_dir / "calls.jsonl").read_text().splitlines()]
        self.assertFalse(any(c["token"] for c in calls))

    def test_a_lost_server_is_added_again_with_no_work_waiting(self):
        # A Repair restarts the watcher: it fixes the server on its first poll.
        (Path(self.env["HOME"]) / ".claude.json").write_text(json.dumps({"projects": {}}))
        self.run_watch(self.token_env())
        self.assertEqual(self.claude_calls("work"), [], self.log)
        add = [c for c in self.mcp_calls() if c["args"][1] == "add"]
        self.assertEqual(len(add), 1, self.log)

    def test_a_server_from_the_folders_mcp_json_is_left_alone(self):
        (Path(self.env["HOME"]) / ".claude.json").write_text(json.dumps({"projects": {}}))
        (self.folder / ".mcp.json").write_text(json.dumps({"mcpServers": {"filament-tester": {"url": "x"}}}))
        self.server.batches = [{"result": {"work": [message_item("$e1")], "cursor": "c1"}}]
        self.run_watch(self.token_env())
        self.assertEqual(len(self.claude_calls("work")), 1, self.log)
        self.assertEqual(self.mcp_calls(), [])

    def test_it_runs_with_no_command_and_keeps_its_state_in_the_folder(self):
        self.server.batches = [{"result": {"work": [message_item("$e1")], "cursor": "c1"}}]
        self.run_watch(self.token_env())
        self.assertEqual(len(self.claude_calls("work")), 1, self.log)
        self.assertEqual((self.state / ".gitignore").read_text(), "*\n")
        self.assertTrue((self.state / "audit.jsonl").is_file())
        self.assertFalse((self.folder.parent.parent / ".filament").exists())

    def test_sessions_learn_who_they_are_from_the_agent_file(self):
        self.server.batches = [{"result": {"work": [message_item("$e1")], "cursor": "c1"}}]
        self.run_watch(self.token_env())
        notes = self.value(self.claude_calls("work")[0], "--append-system-prompt")
        self.assertIn(norm(f"cat '{self.agents / 'tester.md'}'"), norm(notes))
        self.assertIn("filament-watch.conf", notes)
        self.assertIn("### Which messages to answer", notes)
        self.assertRegex(notes, r"`listener_id` `fw:[A-Za-z0-9._:@/-]+:tester`")
        self.assertNotIn("{{", notes)

    def test_without_an_agent_file_sessions_call_get_self(self):
        (self.agents / "tester.md").unlink()
        self.server.batches = [{"result": {"work": [message_item("$e1")], "cursor": "c1"}}]
        self.run_watch(self.token_env())
        notes = self.value(self.claude_calls("work")[0], "--append-system-prompt")
        self.assertIn("get_self", notes)

    def test_a_new_agent_has_its_first_session_then_its_work(self):
        (self.agents / "tester.md").unlink()
        (self.folder / ".filament-agent-name").write_text("Tester\n")
        (self.folder / "CLAUDE.md").write_text(
            "# Mine\n\n<!-- filament-agent:start -->\nstart it\n<!-- filament-agent:end -->\n")
        self.server.batches = [{"result": {"work": [message_item("$e1")], "cursor": "c1"}}]
        self.run_watch(self.token_env())
        calls = self.claude_calls()
        self.assertEqual(self.value(calls[0], "-p"), "/filament:filament-agent tester", self.log)
        self.assertIn("never start a waiter", self.value(calls[0], "--append-system-prompt"))
        self.assertEqual(len(self.claude_calls("work")), 2)  # the first run, then the work
        self.assertIn("$e1", self.value(calls[1], "-p"))
        agent_file = (self.agents / "tester.md").read_text()
        # Sessions in the folder still hear from the hook that the watcher runs.
        self.assertNotIn("autostart", agent_file)
        self.assertEqual((self.folder / "CLAUDE.md").read_text(), "# Mine\n")
        self.assertIn(norm(f"cat '{self.agents / 'tester.md'}'"), norm(self.value(calls[1], "--append-system-prompt")))
        # No poll waited on the agent's work before its first session was done.
        self.assertTrue(self.server.calls)

    def test_another_folders_agent_file_is_never_this_agents(self):
        other = self.folder.parent / "Other"
        other.mkdir()
        (self.agents / "tester.md").write_text(
            f"---\nserver: filament-tester\ndir: {other}\n---\n# Someone else\n")
        self.server.batches = [{"result": {"work": [message_item("$e1")], "cursor": "c1"}}]
        self.run_watch(self.token_env())
        notes = self.value(self.claude_calls("work")[0], "--append-system-prompt")
        self.assertIn("get_self", notes, self.log)
        self.assertNotIn("autostart", (self.agents / "tester.md").read_text())

    def test_a_first_run_never_takes_another_folders_agent_file(self):
        other = self.folder.parent / "Other"
        other.mkdir()
        (self.agents / "tester.md").write_text(
            f"---\nserver: filament-tester\ndir: {other}\n---\n# Someone else\n")
        (self.folder / ".filament-agent-name").write_text("Tester\n")
        proc = self.run_watch(self.token_env())
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("belongs to another folder", self.log)
        self.assertEqual(self.claude_calls(), [])

    def test_a_discarded_agent_never_has_a_first_session(self):
        (self.agents / "tester.md").unlink()
        (self.folder / ".filament-agent-name").write_text("Tester\n")
        env = {**self.token_env(), "FILAMENT_AGENT_TOKEN": "fmcp_revoked"}
        proc = self.run_watch(env)
        # Refusal has its own exit status: the desktop app stops running it.
        self.assertEqual(proc.returncode, 3, self.log)
        self.assertIn("refused this agent's sign-in", self.log)
        self.assertEqual(self.claude_calls(), [])

    def test_settings_without_a_name_take_it_from_the_agent_file(self):
        self.conf.write_text("engine=claude\n")
        self.run_watch(self.token_env())
        conf = self.conf.read_text()
        self.assertIn("agent=tester\n", conf, self.log)
        self.assertIn("server=filament-tester\n", conf)

    def desktop_claude(self, version, age):
        """A Claude Code as the Claude desktop app keeps it, `age` seconds old.
        On Windows it is where the app installs it, which the watcher finds
        without FILAMENT_WATCH_CLAUDE_DESKTOP."""
        home = (app_data(self.env["HOME"]) / "Claude/claude-code") if WINDOWS else self.fake_dir.parent / "desktop"
        exe = home / version / "abc123" / ("claude.exe" if WINDOWS else "claude.app/Contents/MacOS/claude")
        exe.parent.mkdir(parents=True)
        shutil.copy(self.claude, exe)
        os.utime(exe, (time.time() - age,) * 2)
        return home, exe

    def test_without_claude_on_the_path_it_runs_the_desktop_apps(self):
        # The highest version is run, as the desktop app's scan picks it: not
        # an older one left behind, nor a lower one written more recently.
        _, older = self.desktop_claude("2.1.330", age=3600)
        older.write_text("#!/bin/sh\nexit 9\n", newline="\n")
        os.utime(older, (time.time() - 3600,) * 2)
        home, _ = self.desktop_claude("2.1.331", age=60)
        _, lower = self.desktop_claude("2.1.99", age=0)
        lower.write_text("#!/bin/sh\nexit 9\n", newline="\n")
        env = {**self.token_env(), **({} if WINDOWS else {"FILAMENT_WATCH_CLAUDE_DESKTOP": str(home)})}
        del env["FILAMENT_WATCH_CLAUDE"]
        # A path with jq and curl but no claude.
        tools = self.fake_dir.parent / "tools"
        tools.mkdir()
        for name in ("jq", "curl"):
            add_tool(tools, name)
        env["PATH"] = tool_path(tools)
        self.assertIsNone(shutil.which("claude", path=env["PATH"]))
        self.server.batches = [{"result": {"work": [message_item("$e1")], "cursor": "c1"}}]
        self.run_watch(env)
        self.assertEqual(len(self.claude_calls("work")), 1, self.log)
        self.assertNotIn("no claude command found", self.log)

    def test_a_desktop_claude_without_its_own_sign_in_says_so(self):
        home, _ = self.desktop_claude("2.1.331", age=60)
        env = {**self.token_env(), **({} if WINDOWS else {"FILAMENT_WATCH_CLAUDE_DESKTOP": str(home)}),
               "FAKE_SIGNED_IN": "0"}
        del env["FILAMENT_WATCH_CLAUDE"]
        tools = self.fake_dir.parent / "tools"
        tools.mkdir()
        for name in ("jq", "curl"):
            add_tool(tools, name)
        env["PATH"] = tool_path(tools)
        self.server.batches = [{"result": {"work": [message_item("$e1")], "cursor": "c1"}}]
        proc = self.run_watch(env)
        self.assertIn("Claude Code isn't signed in to Claude", proc.stderr)
        self.assertIn("auth login", proc.stderr)
        self.assertEqual(self.claude_calls("work"), [])

    def test_a_claude_of_its_own_needs_no_sign_in_check(self):
        # Its sign-in may be an API key or a cloud provider's, which
        # `auth status` can't always see: sessions say for themselves.
        self.server.batches = [{"result": {"work": [message_item("$e1")], "cursor": "c1"}}]
        self.run_watch({**self.token_env(), "FAKE_SIGNED_IN": "0"})
        self.assertEqual(self.claude_calls("auth"), [])
        self.assertEqual(len(self.claude_calls("work")), 1, self.log)

    def test_without_any_claude_it_says_so(self):
        env = {**self.token_env(),
               "FILAMENT_WATCH_CLAUDE_DESKTOP": str(self.fake_dir / "none")}
        del env["FILAMENT_WATCH_CLAUDE"]
        tools = self.fake_dir.parent / "tools"
        tools.mkdir()
        for name in ("jq", "curl"):
            add_tool(tools, name)
        env["PATH"] = tool_path(tools)
        if shutil.which("claude", path=env["PATH"]):
            self.skipTest("a claude sits beside jq")
        proc = self.run_watch(env)
        self.assertIn("no claude command found", proc.stderr)

    def test_someone_else_runs_in_auto_by_default(self):
        item = message_item("$e1", principal=False, backchannel=False)
        self.server.batches = [{"result": {"work": [item], "cursor": "c1"}}]
        self.run_watch(self.token_env())
        args = self.claude_calls("work")[0]
        self.assertEqual(self.value(args, "--permission-mode"), "auto")
        self.assertNotIn("--tools", args)
        self.assertIn("Mode: others. ", self.value(args, "-p"))
        self.assertIn("judgment", self.value(args, "-p"))

    def test_filament_only_gives_someone_else_only_filament_tools(self):
        self.conf.write_text(self.conf.read_text() + "others_permission=filament-only\n")
        item = message_item("$e1", principal=False, backchannel=False)
        self.server.batches = [{"result": {"work": [item], "cursor": "c1"}}]
        self.run_watch(self.token_env())
        args = self.claude_calls("work")[0]
        self.assertEqual(self.value(args, "--permission-mode"), "dontAsk")
        self.assertEqual(self.value(args, "--tools"), "")
        self.assertEqual(self.value(args, "--allowedTools"), "mcp__filament-tester")
        self.assertIn("Mode: others, filament-only", self.value(args, "-p"))

    def test_the_same_conversation_resumes_its_session(self):
        self.server.batches = [
            {"result": {"work": [message_item("$e1")], "cursor": "c1"}},
            {"after_sessions": 1, "result": {"work": [message_item("$e2")], "cursor": "c2"}},
        ]
        self.run_watch(self.token_env())
        first, second = self.claude_calls("work")
        self.assertEqual(self.value(second, "--resume"), self.value(first, "--session-id"))
        self.assertIn("Session: resumed", self.value(second, "-p"))

    def test_a_session_that_ended_during_the_poll_is_recorded(self):
        # The poll that waited through the first session brings the next work.
        self.server.batches = [
            {"result": {"work": [message_item("$e1")], "cursor": "c1"}},
            {"after_sessions": 1, "hold": True,
             "result": {"work": [message_item("$e2")], "cursor": "c2"}},
        ]
        self.run_watch(self.token_env())
        self.assertEqual(len(self.claude_calls("work")), 2, self.log)
        audit = [json.loads(line) for line in (self.state / "audit.jsonl").read_text().splitlines()]
        self.assertEqual([e["event"] for e in audit],
                         ["session", "session_end", "session", "session_end"], self.log)

    def test_someone_elses_turn_never_resumes_the_owners_session(self):
        self.server.batches = [
            {"result": {"work": [message_item("$e1")], "cursor": "c1"}},
            {"after_sessions": 1, "result": {"work": [
                message_item("$e2", principal=False)], "cursor": "c2"}},
            {"after_sessions": 2, "result": {"work": [message_item("$e3")], "cursor": "c3"}},
        ]
        self.run_watch(self.token_env())
        owner, other, owner_again = self.claude_calls("work")
        self.assertIn("--session-id", other, self.log)
        self.assertNotEqual(self.value(other, "--session-id"), self.value(owner, "--session-id"))
        self.assertIn("Session: fresh", self.value(other, "-p"))
        # The owner's next turn picks their own session back up.
        self.assertEqual(self.value(owner_again, "--resume"), self.value(owner, "--session-id"))

    def test_a_batch_mixing_in_someone_else_runs_as_others(self):
        item = message_item("$e1")
        item["messages"].insert(0, {"event_id": "$x", "body": "hi", "is_from_principal": False})
        self.server.batches = [{"result": {"work": [item], "cursor": "c1"}}]
        self.run_watch(self.token_env())
        args = self.claude_calls("work")[0]
        self.assertIn("Mode: others", self.value(args, "-p"), self.log)

    def test_a_first_session_stopped_partway_runs_again(self):
        (self.agents / "tester.md").unlink()
        # A first session ran here and removed the marker, but wrote no agent file.
        self.state.mkdir(exist_ok=True)
        (self.state / "first-run.out").write_text("{}")
        (self.folder / ".filament-agent-name").write_text("Tester\n")
        (self.folder / ".filament-agent-name").unlink()
        self.server.batches = [{"result": {"work": [message_item("$e1")], "cursor": "c1"}}]
        env = {**self.token_env(), "FAKE_FIRST_RUN_ALWAYS": "1"}
        self.run_watch(env)
        calls = self.claude_calls()
        self.assertEqual(self.value(calls[0], "-p"), "/filament:filament-agent tester", self.log)
        self.assertTrue((self.agents / "tester.md").exists())

    def test_a_first_session_that_greeted_is_not_replayed(self):
        home = self.use_home(body=False)
        self.conf.write_text(self.conf.read_text() + "seed_agent_file=approved\n")
        self.server.batches = [{"result": {"work": [message_item("$e1")], "cursor": "c1"}}]
        env = {**self.token_env(), "FAKE_FIRST_RUN": "greeted"}
        self.assertEqual(self.run_watch(env, "run", str(home)).returncode, 0, self.log)
        self.assertEqual((self.fake_dir / "hellos").read_text().splitlines(), ["hello"], self.log)
        work = self.claude_calls("work")
        self.assertEqual(len(work), 2, self.log)
        self.assertIn("$e1", self.value(work[1], "-p"))
        text = (self.fake_dir / "first-session-file").read_text()
        self.assertEqual((home / "filament-agent.md").read_text(), text)
        self.assertIn('user_id: "@a:x"', text)
        self.assertIn('owner_id: "@owner:x"', text)
        self.assertIn('backchannel: "!bc:x"', text)
        self.assertIn("## Standing instructions", text)
        # Neither a watcher restart nor a Reconnect should redo the greeting.
        self.assertEqual(self.run_watch(env, "run", str(home)).returncode, 0, self.log)
        self.assertEqual((self.fake_dir / "hellos").read_text().splitlines(), ["hello"], self.log)

    def test_a_greeting_without_saved_rules_does_not_end_the_setup(self):
        # The desktop app's homes hold no approval, so the session saves the rules.
        home = self.use_home(body=False)
        env = {**self.token_env(), "FAKE_FIRST_RUN": "greeted"}
        self.assertEqual(self.run_watch(env, "run", str(home)).returncode, 0, self.log)
        self.assertEqual(len(self.claude_calls("work")), 2, self.log)
        self.assertIn("## Who I am", (home / "filament-agent.md").read_text())

    def test_a_home_with_a_body_needs_no_first_session(self):
        home = self.use_home()
        self.assertEqual(self.run_watch(self.token_env(), "run", str(home)).returncode, 0, self.log)
        self.assertEqual(self.claude_calls("work"), [], self.log)

    def test_a_user_edited_body_is_untouched(self):
        home = self.use_home(body=False)
        self.conf.write_text(self.conf.read_text() + "seed_agent_file=approved\n")
        agent_file = home / "filament-agent.md"
        custom = agent_file.read_bytes() + b"\n## My rules\nLeave this file alone.\n"
        agent_file.write_bytes(custom)
        self.assertEqual(self.run_watch(self.token_env(), "run", str(home)).returncode, 0, self.log)
        self.assertEqual(agent_file.read_bytes(), custom)

    def test_a_signed_out_first_session_is_tried_again(self):
        home = self.use_home(body=False)
        self.conf.write_text(self.conf.read_text() + "seed_agent_file=approved\n")
        env = {**self.token_env(), "FAKE_FIRST_RUN": "signed_out_once"}
        self.assertEqual(self.run_watch(env, "run", str(home)).returncode, 0, self.log)
        work = self.claude_calls("work")
        self.assertEqual(len(work), 2, self.log)
        self.assertEqual(work[0], work[1])
        self.assertIn("the first session ended before setup finished: Not logged in", self.log)

    @posix_only
    def test_a_hello_sent_to_the_principal_is_the_greeting_step(self):
        # Codex says hello with message_principal; the avatar comes after it.
        home = self.use_home(body=False)
        env = {**self.token_env(), "FAKE_FIRST_RUN_SECONDS": "6",
               "FAKE_FIRST_RUN_TOOLS": "get_self,message_principal,set_profile"}
        env.pop("FILAMENT_WATCH_EXIT_IDLE")
        self.start_watch(env)
        step = home / ".filament-watch/first-run.json"
        self.assertTrue(self.wait_for(lambda: step.exists() and json.loads(step.read_text())["step"] == "greeting"),
                        step.read_text() if step.exists() else "no first-run.json")

    @posix_only
    def test_a_running_first_session_shows_its_step(self):
        home = self.use_home(body=False)
        env = {**self.token_env(), "FAKE_FIRST_RUN_SECONDS": "6"}
        env.pop("FILAMENT_WATCH_EXIT_IDLE")
        self.start_watch(env)
        step = home / ".filament-watch/first-run.json"
        self.assertTrue(self.wait_for(lambda: step.exists() and json.loads(step.read_text())["step"] == "checking"),
                        step.read_text() if step.exists() else "no first-run.json")
        first_run = json.loads(self.run_watch(env, "status", "--json").stdout)["first_run"]
        self.assertEqual(first_run["step"], "checking")
        self.assertRegex(first_run["started_at"], r"^\d{4}-\d\d-\d\dT")
        args = self.claude_calls()[0]
        self.assertEqual(self.value(args, "--output-format"), "stream-json")
        self.assertIn("--verbose", args)
        # Gone once the session ends.
        self.assertTrue(self.wait_for(lambda: not step.exists()), step.read_text() if step.exists() else "")

    def test_a_failed_first_session_says_why_from_claudes_json(self):
        home = self.use_home(body=False)
        env = {**self.token_env(), "FAKE_ERROR": "Not logged in · Please run /login"}
        env.pop("FILAMENT_WATCH_EXIT_IDLE")
        self.start_watch(env)
        log = home / ".filament-watch/log"
        self.assertTrue(self.wait_for(lambda: log.exists() and "before setup finished" in log.read_text()),
                        log.read_text() if log.exists() else "no log")
        self.assertIn("the first session ended before setup finished: Not logged in · Please run /login",
                      log.read_text())

    def test_a_failed_first_codex_session_says_why_from_its_events(self):
        home = self.use_home(body=False)
        codex = self.fake_dir.parent / "codex"
        codex.write_text(FAKE_CODEX, newline="\n")
        codex.chmod(0o755)
        (home / "filament-watch.conf").write_text("agent=abcd1234\nserver=filament-tester\nengine=codex\n")
        env = {**self.token_env(), "FILAMENT_WATCH_CODEX": str(codex), "FAKE_ERROR": "stream disconnected"}
        env.pop("FILAMENT_WATCH_EXIT_IDLE")
        self.start_watch(env)
        log = home / ".filament-watch/log"
        self.assertTrue(self.wait_for(lambda: log.exists() and "before setup finished" in log.read_text()),
                        log.read_text() if log.exists() else "no log")
        self.assertIn("the first session ended before setup finished: stream disconnected", log.read_text())

    def test_a_failed_work_session_says_why(self):
        self.server.batches = [{"result": {"work": [message_item("$e1")], "cursor": "c1"}}]
        self.run_watch({**self.token_env(), "FAKE_ERROR": "Credit balance is too low"})
        self.assertRegex(self.log, r"session for \S+ failed \(exit 1\): Credit balance is too low")

    def principal_notes(self):
        return [c["arguments"]["markdown_body"] for c in self.server.calls if c["name"] == "message_principal"]

    def test_a_usage_limit_says_so_once_and_status_shows_it(self):
        limit = ("You've hit your org's monthly spend limit · run /usage-credits to ask your admin "
                 "for a higher limit · your 5-hour limit resets 4:20pm (America/New_York)")
        # Two threads, two sessions, both refused.
        self.server.batches = [{"result": {"work": [
            message_item("$e1"), message_item("$e2", thread="$root")], "cursor": "c1"}}]
        self.run_watch({**self.token_env(), "FAKE_ERROR": limit})
        self.assertEqual(len(self.claude_calls("work")), 2, self.log)
        notes = self.principal_notes()
        self.assertEqual(len(notes), 1, notes)
        self.assertIn("Claude Code is out of usage", notes[0])
        self.assertIn("resets 4:20pm", notes[0])
        failure = json.loads(self.run_watch(self.token_env(), "status", "--json").stdout)["last_failure"]
        self.assertEqual(failure["kind"], "usage_limit")
        self.assertIn("spend limit", failure["reason"])
        self.assertRegex(failure["at"], r"^\d{4}-\d\d-\d\dT")

    def test_a_signed_out_cli_says_to_sign_in(self):
        self.server.batches = [{"result": {"work": [message_item("$e1")], "cursor": "c1"}}]
        self.run_watch({**self.token_env(), "FAKE_ERROR": "Not logged in · Please run /login"})
        notes = self.principal_notes()
        self.assertEqual(len(notes), 1, notes)
        self.assertIn("isn't signed in", notes[0])

    def test_a_finished_session_clears_the_last_failure(self):
        self.state.mkdir(exist_ok=True)
        (self.state / "last-failure").write_text('{"t": 1, "kind": "usage_limit", "reason": "x"}')
        (self.state / "told-usage_limit").write_text("")
        self.server.batches = [{"result": {"work": [message_item("$e1")], "cursor": "c1"}}]
        self.run_watch(self.token_env())
        self.assertFalse((self.state / "last-failure").exists(), self.log)
        self.assertFalse((self.state / "told-usage_limit").exists())

    def health_reports(self):
        return [c["arguments"] for c in self.server.calls if c["name"] == "report_health"]

    def test_a_usage_limit_reports_health_once_in_ten_minutes(self):
        limit = "You've hit your org's monthly spend limit · your 5-hour limit resets 4:20pm"
        self.server.batches = [{"result": {"work": [
            message_item("$e1"), message_item("$e2", thread="$root")], "cursor": "c1"}}]
        self.run_watch({**self.token_env(), "FAKE_ERROR": limit})
        self.assertEqual(len(self.claude_calls("work")), 2, self.log)
        (report,) = self.health_reports()
        self.assertEqual(report["status"], "usage_limit", self.log)
        self.assertEqual(report["reason"].strip(), limit)
        self.assertEqual(report["provider"], "anthropic")
        # Another run within the ten minutes reports nothing more.
        self.server.batches = [{"result": {"work": [message_item("$e3")], "cursor": "c2"}}]
        self.run_watch({**self.token_env(), "FAKE_ERROR": limit})
        self.assertEqual(len(self.claude_calls("work")), 3, self.log)
        self.assertEqual(len(self.health_reports()), 1, self.health_reports())

    def test_health_maps_signed_out_and_other_failures(self):
        self.server.batches = [{"result": {"work": [message_item("$e1")], "cursor": "c1"}}]
        self.run_watch({**self.token_env(), "FAKE_ERROR": "Not logged in · Please run /login"})
        self.server.batches = [{"result": {"work": [message_item("$e2")], "cursor": "c2"}}]
        self.run_watch({**self.token_env(), "FAKE_ERROR": "something broke"})
        self.assertEqual([r["status"] for r in self.health_reports()], ["signed_out", "session_failing"],
                         self.log)

    def test_a_session_after_a_failure_reports_ok_health(self):
        self.state.mkdir(exist_ok=True)
        (self.state / "last-failure").write_text('{"t": 1, "kind": "usage_limit", "reason": "x"}')
        (self.state / "health-usage_limit").write_text("")
        self.server.batches = [{"result": {"work": [message_item("$e1"), message_item("$e2", thread="$r")],
                                           "cursor": "c1"}}]
        self.run_watch(self.token_env())
        self.assertEqual(len(self.claude_calls("work")), 2, self.log)
        self.assertEqual(self.health_reports(), [{"status": "ok", "provider": "anthropic"}], self.log)
        self.assertFalse((self.state / "health-usage_limit").exists())

    def test_a_server_without_report_health_still_runs_the_work(self):
        self.server.missing_tools = {"report_health"}
        self.server.batches = [{"result": {"work": [
            message_item("$e1"), message_item("$e2", thread="$root")], "cursor": "c1"}}]
        proc = self.run_watch({**self.token_env(), "FAKE_ERROR": "Credit balance is too low"})
        self.assertEqual(proc.returncode, 0, self.log)
        self.assertEqual(len(self.claude_calls("work")), 2, self.log)
        # One attempt; mcp_tool retries an error answer once after a new initialize.
        self.assertEqual({r["status"] for r in self.health_reports()}, {"out_of_credits"})
        self.assertLessEqual(len(self.health_reports()), 2)
        self.assertEqual(self.log.count("couldn't report out_of_credits health"), 1, self.log)
        self.assertEqual(len(self.principal_notes()), 1, self.log)
        self.assertEqual(json.loads((self.state / "last-failure").read_text())["kind"], "out_of_credits")
        # The session that finishes later clears the failure all the same.
        self.server.batches = [{"result": {"work": [message_item("$e3")], "cursor": "c2"}}]
        proc = self.run_watch(self.token_env())
        self.assertEqual(proc.returncode, 0, self.log)
        self.assertEqual(self.health_reports()[-1], {"status": "ok", "provider": "anthropic"})
        self.assertIn("couldn't report ok health", self.log)
        self.assertFalse((self.state / "last-failure").exists(), self.log)

    def test_no_credit_says_to_add_credit(self):
        self.server.batches = [{"result": {"work": [message_item("$e1")], "cursor": "c1"}}]
        self.run_watch({**self.token_env(), "FAKE_ERROR": "Credit balance is too low · Add funds"})
        (note,) = self.principal_notes()
        self.assertIn("Claude Code's account on this computer is out of credit", note)
        self.assertIn("Credit balance is too low", note)
        (report,) = self.health_reports()
        self.assertEqual(report["status"], "out_of_credits", self.log)
        failure = json.loads(self.run_watch(self.token_env(), "status", "--json").stdout)["last_failure"]
        self.assertEqual(failure["kind"], "out_of_credits")

    def test_a_session_the_provider_refused_is_reported(self):
        self.server.batches = [{"result": {"work": [message_item("$e1")], "cursor": "c1"}}]
        self.run_watch({**self.token_env(), "FAKE_API_ERROR": "usage_limit_reached"})
        self.assertEqual(self.health_reports(), [
            {"status": "usage_limit", "reason": "You've hit your limit", "provider": "anthropic"}], self.log)

    def test_claudes_error_code_wins_over_what_it_said(self):
        for code, status in [("billing_error", "out_of_credits"), ("authentication_failed", "signed_out"),
                             ("rate_limit", "usage_limit")]:
            with self.subTest(code=code):
                self.assertEqual(self.kind_of(code, "You've hit your limit" if status != "usage_limit"
                                              else "Not logged in"), status)

    def kind_of(self, code, said):
        """failure_kind for a Claude Code result with `code` and `said`."""
        out = self.fake_dir / "kind.out"
        out.write_text(json.dumps({"type": "result", "is_error": True, "terminal_reason": "api_error",
                                   "api_error": code, "result": said}) + "\n")
        return run([BASH, "-c", self.failure_kind_script() + 'failure_kind "$1" "$2"', "-", said, msys(out)],
                   env=self.env, text=True, timeout=30 * SLOW).stdout.strip()

    def failure_kind_script(self):
        """Shell that defines the watcher's failure_kind and what it calls."""
        # The watcher's jq on Windows: without -b it writes \r\n.
        jq = 'jq() { command jq -b "$@"; }; ' if WINDOWS else ""
        return jq + (f"eval \"$(sed -n '/^code_status() {{/,/^engine_label() {{/p' '{msys(self.watch)}'"
                     " | sed '$d')\"; ")

    def test_failure_kind_maps_the_provider_texts(self):
        cases = {
            "You've hit your org's monthly spend limit": "usage_limit",
            "Claude AI usage limit reached|1700000000": "usage_limit",
            "You've hit your usage limit. Upgrade to Pro": "usage_limit",
            "Credit balance is too low": "out_of_credits",
            "You exceeded your current quota, please check your plan and billing details.": "out_of_credits",
            "Your account is on hold (account_on_hold)": "out_of_credits",
            "Invalid API key · Please run /login": "signed_out",
            "OAuth token has expired. Please obtain a new token or refresh your existing token.": "signed_out",
            "Failed to authenticate. API Error: 401": "signed_out",
            "API Error: 529 Overloaded": "session_failing",
        }
        script = self.failure_kind_script() + 'for said in "$@"; do failure_kind "$said"; done'
        got = run([BASH, "-c", script, "-", *cases], env=self.env, text=True, timeout=30 * SLOW).stdout.split()
        self.assertEqual(dict(zip(cases, got)), cases)

    def codex_work(self, settings, *items):
        self.conf.write_text(self.conf.read_text().replace("engine=claude", "engine=codex") + settings)
        codex = self.fake_dir.parent / "codex"
        codex.write_text(FAKE_CODEX, newline="\n")
        codex.chmod(0o755)
        self.server.batches = [
            {"after_sessions": i, "hold": True, "result": {"work": [item], "cursor": f"c{i}"}}
            for i, item in enumerate(items)
        ]
        self.run_watch({**self.token_env(), "FILAMENT_WATCH_CODEX": str(codex)})
        return [json.loads(line) for line in (self.fake_dir / "codex.jsonl").read_text().splitlines()]

    def test_codex_principal_sandbox_defaults_to_workspace_write(self):
        (args,) = self.codex_work("", message_item("$e1"))
        self.assertIn('sandbox_mode="workspace-write"', args)
        self.assertIn("sandbox_workspace_write.network_access=true", args)
        self.assertTrue(any(a.startswith("sandbox_workspace_write.writable_roots=") for a in args))

    def test_codex_auto_uses_workspace_write(self):
        (args,) = self.codex_work("principal_permission=auto\n", message_item("$e1"))
        self.assertIn('sandbox_mode="workspace-write"', args)
        self.assertNotIn("invalid principal_permission", self.log)

    def test_claude_uses_its_own_principal_permission_mode(self):
        self.conf.write_text(self.conf.read_text() + "principal_permission=acceptEdits\n")
        self.server.batches = [{"result": {"work": [message_item("$e1")], "cursor": "c1"}}]
        self.run_watch(self.token_env())
        (args,) = self.claude_calls("work")
        self.assertEqual(self.value(args, "--permission-mode"), "acceptEdits")
        self.assertNotIn("invalid principal_permission", self.log)

    def test_codex_invalid_principal_sandbox_falls_back(self):
        (args,) = self.codex_work("principal_permission=bypassPermissions\n", message_item("$e1"))
        self.assertIn('sandbox_mode="workspace-write"', args)
        self.assertIn("invalid principal_permission for Codex", self.log)

    def test_codex_principal_can_choose_read_only(self):
        (args,) = self.codex_work("principal_permission=read-only\n", message_item("$e1"))
        self.assertIn('sandbox_mode="read-only"', args)
        self.assertFalse(any(a.startswith("sandbox_workspace_write.") for a in args))

    def test_codex_full_access_only_for_fresh_and_resumed_owner_work(self):
        mixed = message_item("$e2")
        mixed["messages"].extend(message_item("$x", principal=False)["messages"])
        first, other, resumed = self.codex_work("principal_permission=danger-full-access\n",
                                                message_item("$e1"), mixed, message_item("$e3"))
        self.assertEqual(resumed[:3], ["exec", "resume", "t1"])
        self.assertNotIn("resume", other)
        for args in (first, resumed):
            self.assertEqual([a for a in args if a.startswith("sandbox")], ['sandbox_mode="danger-full-access"'])
        self.assertIn('sandbox_mode="workspace-write"', other)
        self.assertNotIn('sandbox_mode="danger-full-access"', other)

    def test_codex_full_access_preserves_filament_only_for_others(self):
        (args,) = self.codex_work("principal_permission=danger-full-access\nothers_permission=filament-only\n",
                                  message_item("$e1", principal=False))
        self.assertEqual([a for a in args if a.startswith("sandbox")], ['sandbox_mode="read-only"'])

    def test_a_codex_turn_failed_code_decides_and_says_openai(self):
        self.conf.write_text(self.conf.read_text().replace("engine=claude", "engine=codex"))
        codex = self.fake_dir.parent / "codex"
        codex.write_text(FAKE_CODEX, newline="\n")
        codex.chmod(0o755)
        self.server.batches = [{"result": {"work": [message_item("$e1")], "cursor": "c1"}}]
        self.run_watch({**self.token_env(), "FILAMENT_WATCH_CODEX": str(codex),
                        "FAKE_ERROR": "stream disconnected", "FAKE_CODEX_CODE": "insufficient_quota"})
        (report,) = self.health_reports()
        self.assertEqual(report, {"status": "out_of_credits", "reason": "stream disconnected",
                                  "provider": "openai"}, self.log)

    def test_a_dropped_codex_stream_says_the_connection_was_lost(self):
        self.conf.write_text(self.conf.read_text().replace("engine=claude", "engine=codex"))
        codex = self.fake_dir.parent / "codex"
        codex.write_text(FAKE_CODEX, newline="\n")
        codex.chmod(0o755)
        said = ("ERROR codex_core::tools::router: error=gRPC code-mode execution outcome failed: "
                "message: \"h2 protocol error: error reading a body from connection\"")
        self.server.batches = [{"result": {"work": [message_item("$e1")], "cursor": "c1"}}]
        self.run_watch({**self.token_env(), "FILAMENT_WATCH_CODEX": str(codex), "FAKE_ERROR": said})
        (note,) = self.principal_notes()
        self.assertIn("Codex lost its connection to OpenAI", note)
        self.assertIn("not Filament", note)
        self.assertIn("h2 protocol error", note)
        self.assertEqual([r["status"] for r in self.health_reports()], ["session_failing"], self.log)

    def test_connection_lost_matches_only_dropped_streams(self):
        cases = {
            "h2 protocol error: error reading a body from connection": "lost",
            'Io(Custom { kind: BrokenPipe, error: "stream closed because of a broken pipe" })': "lost",
            "stream disconnected before completion: Transport error": "lost",
            "Connection reset by peer (os error 54)": "lost",
            "API Error: 529 Overloaded": "other",
            "Connection refused (os error 111)": "other",
            "something broke": "other",
        }
        script = (f"eval \"$(sed -n '/^connection_lost() {{/,/^}}/p' '{msys(self.watch)}')\"; "
                  'for said in "$@"; do connection_lost "$said" && echo lost || echo other; done')
        got = run([BASH, "-c", script, "-", *cases], env=self.env, text=True, timeout=30 * SLOW).stdout.split()
        self.assertEqual(dict(zip(cases, got)), cases)

    def test_a_session_that_succeeds_reports_nothing(self):
        self.server.batches = [{"result": {"work": [message_item("$e1")], "cursor": "c1"}}]
        self.run_watch(self.token_env())
        self.assertEqual(self.health_reports(), [])
        self.assertEqual(self.server.healths, [])

    def test_another_thread_gets_its_own_session(self):
        self.server.batches = [{"result": {"work": [
            message_item("$e1"), message_item("$e2", thread="$root")], "cursor": "c1"}}]
        self.run_watch(self.token_env())
        work = self.claude_calls("work")
        self.assertEqual(len(work), 2)
        self.assertNotEqual(self.value(work[0], "--session-id"), self.value(work[1], "--session-id"))

    def test_new_work_steers_into_a_running_session(self):
        env = {**self.token_env(), "FAKE_WORK_SECONDS": str(3 * SLOW)}
        self.server.batches = [
            {"result": {"work": [message_item("$e1")], "cursor": "c1"}},
            {"result": {"work": [message_item("$e2")], "cursor": "c2"}},
        ]
        self.run_watch(env)
        self.assertEqual(len(self.claude_calls("work")), 1, self.log)
        dispatch = self.claude_calls("dispatcher")
        self.assertEqual(len(dispatch), 1)
        self.assertIn("STEERING from filament-watch", self.value(dispatch[0], "-p"))
        # It gets only what delivering takes.
        self.assertEqual(self.value(dispatch[0], "--tools"), "ListAgents,SendMessage")
        self.assertEqual(self.value(dispatch[0], "--permission-mode"), "dontAsk")
        self.assertIn("$e2", self.value(dispatch[0], "-p"))
        audit = (self.state / "audit.jsonl").read_text()
        self.assertIn('"steered"', audit)

    def test_work_that_cannot_be_steered_runs_after_the_session(self):
        env = {**self.token_env(), "FAKE_WORK_SECONDS": str(2 * SLOW), "FAKE_DISPATCH": "NOSIBLING"}
        self.server.batches = [
            {"result": {"work": [message_item("$e1")], "cursor": "c1"}},
            {"result": {"work": [message_item("$e2")], "cursor": "c2"}},
        ]
        self.run_watch(env)
        first, second = self.claude_calls("work")
        self.assertIn("$e2", self.value(second, "-p"))
        self.assertEqual(self.value(second, "--resume"), self.value(first, "--session-id"))

    def test_reactions_are_skipped_by_default(self):
        reaction = {"kind": "reaction", "channel_id": "!room:x", "thread_id": None,
                    "reactions": [{"event_id": "$r", "is_from_principal": True}], "reply_with": None}
        self.server.batches = [{"result": {"work": [reaction], "cursor": "c1"}}]
        self.run_watch(self.token_env())
        self.assertEqual(self.claude_calls("work"), [])

    def test_a_refused_sign_in_stops_the_watcher(self):
        self.server.status_for_poll = 401
        proc = self.run_watch(self.token_env())
        self.assertEqual(proc.returncode, 3)
        self.assertIn("refused", self.log)
        self.assertFalse((self.state / "lock").exists())

    def wake_with_health(self, polls=1):
        fetch = self.fake_dir / "fetch"
        (fetch / "get_wake_url").mkdir(parents=True, exist_ok=True)
        (fetch / "get_wake_url/1.json").write_text(json.dumps(
            {"wake_url": f"{self.server.url}/wake", "wake_token": "tok",
             "health_url": f"{self.server.url}/mcp/agents/health", "health_token": "hlt",
             "health_auth_header": "Health hlt"}))
        (fetch / "poll_work").mkdir(exist_ok=True)
        for i in range(polls):
            (fetch / f"poll_work/{i + 1}.json").write_text(json.dumps(
                {"work": [message_item(f"$e{i + 1}")], "cursor": f"c{i + 1}"}))
        self.server.wakes = [1] * polls

    def test_without_a_token_it_reports_health_with_the_health_token(self):
        self.wake_with_health()
        # Non-ASCII, as Claude Code writes it: Windows must not mangle it.
        said = "You've hit your limit \u00b7 resets 4pm"
        self.run_watch({**self.env, "FAKE_API_ERROR": "billing_error", "FAKE_API_RESULT": said})
        (health,) = self.server.healths
        self.assertEqual(health["auth"], "Health hlt", self.log)
        self.assertEqual(health["body"], {"status": "out_of_credits", "reason": said, "provider": "anthropic"})
        # Nothing went to the MCP endpoint: there is no token.
        self.assertEqual([c for c in self.server.calls if c["name"] == "report_health"], [])
        # The next session to finish reports ok the same way.
        self.wake_with_health()
        self.run_watch(self.env)
        self.assertEqual([h["body"] for h in self.server.healths][1:],
                         [{"status": "ok", "provider": "anthropic"}], self.log)
        self.assertFalse((self.state / "last-failure").exists())

    def test_without_a_token_an_older_server_is_logged_once(self):
        self.server.health_status = 404
        self.wake_with_health()
        proc = self.run_watch({**self.env, "FAKE_API_ERROR": "billing_error"})
        self.assertEqual(proc.returncode, 0, self.log)
        self.assertEqual(len(self.claude_calls("work")), 1, self.log)
        self.assertEqual(len(self.server.healths), 1)
        self.assertEqual(self.log.count("no health endpoint"), 1, self.log)
        self.assertEqual(json.loads((self.state / "last-failure").read_text())["kind"], "out_of_credits")

    def test_without_a_token_it_waits_on_the_wake_url(self):
        fetch = self.fake_dir / "fetch"
        (fetch / "get_wake_url").mkdir(parents=True)
        (fetch / "get_wake_url/1.json").write_text(json.dumps(
            {"wake_url": f"{self.server.url}/wake", "wake_token": "tok"}))
        (fetch / "poll_work").mkdir()
        (fetch / "poll_work/1.json").write_text(json.dumps(
            {"work": [message_item("$e1")], "cursor": "c1"}))
        self.server.wakes = [1]
        self.run_watch(self.env)
        fetches = self.claude_calls("fetch")
        self.assertEqual([self.value(f, "--allowedTools") for f in fetches],
                         ["mcp__filament-tester__get_wake_url", "mcp__filament-tester__poll_work"],
                         self.log)
        self.assertEqual(self.value(fetches[0], "--tools"), "")
        # Both calls name this listener, which the server's lease keys on.
        for fetch in fetches:
            self.assertRegex(self.value(fetch, "-p").replace(" ", ""),
                             r'"listener_id":"fw:[A-Za-z0-9._:@/-]+:tester"')
        self.assertIn('"wait_seconds":0', self.value(fetches[1], "-p").replace(" ", ""))
        work = self.claude_calls("work")
        self.assertEqual(len(work), 1)
        self.assertIn("$e1", self.value(work[0], "-p"))
        self.assertEqual((self.state / "cursor").read_text().strip(), "c1")

    def login(self, *args, env=None):
        return self.run_watch({**(env or self.env), "FILAMENT_WATCH_NO_BROWSER": "1"}, "login",
                              "--server", f"{self.server.url}/mcp", *args)

    def mcp_calls(self):
        path = self.fake_dir / "mcp.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_login_signs_in_once_and_the_watcher_waits_with_no_model(self):
        home = self.use_home()
        self.server.granted_user_id = "@a_example.2:filament.example:8448"
        proc = self.login(str(home))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn(f"APPROVE {self.server.url}/device?user_code=BCDF-GHJK", proc.stdout)
        self.assertIn("SIGNED_IN abcd1234", proc.stdout)
        # Persist the exact ID before a model session can write the manifest.
        self.assertEqual(self.server.calls, [{"name": "get_self", "arguments": {}}])
        agent_file = home / "filament-agent.md"
        self.assertIn(f"\nuser_id: {self.server.granted_user_id}\n", agent_file.read_text())
        self.assertNotIn("reconnect_token", self.server.device_requests[0])
        # Typed by its name, so the server reconnects or makes a Claude agent.
        self.assertEqual(self.server.registered[0]["client_name"], "Claude Code (filament-watch)")
        self.assertEqual(self.server.token_polls[-1]["grant_type"], "urn:ietf:params:oauth:grant-type:device_code")
        token = self.state / "token"
        self.assertEqual(token.read_text().strip(), "fmcp_testtoken")
        if not WINDOWS:  # Windows files have no mode bits
            self.assertEqual(token.stat().st_mode & 0o777, 0o600)
        self.assertIn(f"server_url={self.server.url}/mcp\n", self.conf.read_text())
        self.assertFalse((self.state / ".device_code").exists())
        self.assertFalse((self.state / ".oauth").exists())
        # Sessions in the agent's folder get the server with the token as a header.
        add = [c for c in self.mcp_calls() if c["args"][1] == "add"]
        self.assertEqual(len(add), 1)
        self.assertEqual(norm(add[0]["cwd"]), norm(self.folder))
        self.assertEqual(add[0]["args"][1:], ["add", "--scope", "local", "--transport", "http", "filament-tester",
                                             f"{self.server.url}/mcp", "--header",
                                             "Authorization: Bearer fmcp_testtoken"])
        # The watcher then needs no token in its environment and no fetch session.
        self.server.batches = [{"result": {"work": [message_item("$e1")], "cursor": "c1"}}]
        self.run_watch(self.env, "run", str(home))
        self.assertEqual(self.claude_calls("fetch"), [], self.log)
        self.assertEqual(len(self.claude_calls("work")), 1, self.log)
        self.assertIn("waiting by token", self.log)
        self.assertIn("poll_work", [c["name"] for c in self.server.calls])
        reconnect = self.login(str(home))
        self.assertEqual(reconnect.returncode, 0, reconnect.stdout + reconnect.stderr)

    def codex_login_env(self):
        self.conf.write_text(self.conf.read_text().replace("engine=claude", "engine=codex"))
        codex = self.fake_dir / "codex"
        codex.write_text(FAKE_CODEX_MCP, newline="\n")
        codex.chmod(0o755)
        return {**self.env, "FILAMENT_WATCH_CODEX": str(codex)}

    def test_login_for_codex_publishes_a_matching_grant(self):
        home = self.use_home(user_id="@a:x")
        proc = self.login(str(home), env=self.codex_login_env())
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("SIGNED_IN", proc.stdout)
        self.assertEqual(self.server.calls, [{"name": "get_self", "arguments": {}}])
        self.assertEqual((self.state / "token").read_text().strip(), "fmcp_testtoken")
        self.assertEqual(self.server.registered[0]["client_name"], "Codex (filament-watch)")
        calls = [json.loads(line) for line in (self.fake_dir / "codex-mcp.jsonl").read_text().splitlines()]
        self.assertEqual(calls, [["mcp", "remove", "filament-tester"]])
        config = (Path(self.env["HOME"]) / ".codex/config.toml").read_text()
        self.assertIn(f'[mcp_servers.filament-tester]\nurl = "{self.server.url}/mcp"\n', config)
        self.assertIn('[mcp_servers.filament-tester.http_headers]\nAuthorization = "Bearer fmcp_testtoken"\n', config)

    def test_login_accepts_the_matching_legacy_localpart(self):
        home = self.use_home(user_id="@a")
        proc = self.login(str(home))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.server.calls, [{"name": "get_self", "arguments": {}}])

    def test_login_accepts_the_matching_id_without_its_at(self):
        # A model passing --agent can drop the @ from "@a:x".
        home = self.use_home(user_id="a:x")
        proc = self.login(str(home))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("SIGNED_IN", proc.stdout)

    def check_rejected_grant(self, existing, reason):
        home = self.use_home(user_id="@a:x")
        env = self.codex_login_env()
        self.conf.write_text(self.conf.read_text() + "server_url=https://old.example/mcp\n")
        token = self.state / "token"
        config = Path(env["HOME"]) / ".codex/config.toml"
        if existing:
            self.state.mkdir()
            token.write_bytes(b"old-token\n")
            config.parent.mkdir()
            config.write_bytes(b'[mcp_servers.filament-tester]\nurl = "https://old.example/mcp"\n')
        files = {p: p.read_bytes() if p.exists() else None
                 for p in (token, config, self.conf, home / "filament-agent.md")}

        proc = self.login(str(home), env={**env, "FILAMENT_AGENT_TOKEN": "old-token",
                                         "FILAMENT_SERVER_URL": "https://old.example/mcp"})
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertEqual(proc.stdout.splitlines()[-1], f"LOGIN_FAILED {reason}")
        self.assertNotIn("SIGNED_IN", proc.stdout)
        self.assertEqual(self.server.calls, [{"name": "get_self", "arguments": {}}])
        for path, before in files.items():
            self.assertEqual(path.read_bytes() if path.exists() else None, before, path)
        self.assertFalse((self.fake_dir / "codex-mcp.jsonl").exists())
        self.assertFalse(self.canonical().exists())

    def test_login_rejects_a_different_agent_without_publishing(self):
        reason = ("approved in a browser signed in to a different Filament account; "
                  "reconnect and approve as the account that owns this agent")
        # OAuth metadata still claims @a:x. The new grant's get_self decides.
        self.server.granted_user_id = "@different:x"
        self.check_rejected_grant(existing=True, reason=reason)

    def test_login_rejects_a_different_agent_without_creating_credentials(self):
        self.server.granted_user_id = "@different:x"
        self.check_rejected_grant(existing=False, reason=(
            "approved in a browser signed in to a different Filament account; "
            "reconnect and approve as the account that owns this agent"))

    def test_login_rejects_an_unverifiable_grant(self):
        self.server.granted_user_id = None
        self.check_rejected_grant(existing=True, reason="couldn't verify the new Filament sign-in; run login again")

    def test_login_says_when_nobody_approves_in_time(self):
        home = self.use_home()
        self.server.pending_polls = None
        proc = self.login(str(home))
        self.assertEqual(proc.returncode, 1)
        self.assertIn("LOGIN_FAILED nobody approved the link in time", proc.stdout)
        self.assertFalse((self.state / "token").exists())
        self.assertEqual(self.mcp_calls(), [])

    def test_login_says_when_the_owner_declines(self):
        home = self.use_home()
        self.server.device_error = "access_denied"
        proc = self.login(str(home))
        self.assertEqual(proc.returncode, 1)
        self.assertIn("LOGIN_FAILED the sign-in was declined", proc.stdout)
        self.assertFalse((self.state / "token").exists())

    def test_connect_proof_denial_leaves_credentials_untouched(self):
        home = self.use_home()
        self.state.mkdir(exist_ok=True)
        token = self.state / "token"
        token.write_text("existing-token\n")
        proof = "fcp_opaque+proof&value="
        self.server.device_error = "access_denied"
        self.server.device_error_description = "Connect was started by @owner:x."
        proc = self.login(str(home), env={**self.env, "FILAMENT_CONNECT_PROOF": proof})
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(self.server.device_requests[0]["connect_proof"], proof)
        self.assertNotIn("connect_proof", self.server.token_polls[0])
        self.assertIn("LOGIN_FAILED Connect was started by @owner:x.", proc.stdout)
        self.assertNotIn(proof, proc.stdout + proc.stderr)
        self.assertEqual(token.read_text(), "existing-token\n")
        self.assertEqual(self.mcp_calls(), [])

    def test_hermes_first_connect_saves_only_the_approved_grant(self):
        hermes = self.fake_dir / "hermes"
        hermes.write_text(
            '#!/usr/bin/env bash\nread -r token\n'
            'test "$token" = fmcp_testtoken && test -z "${FILAMENT_CONNECT_PROOF:-}"\n',
            newline="\n",
        )
        hermes.chmod(0o755)
        env = {**self.env, "PATH": str(self.fake_dir) + os.pathsep + self.env["PATH"],
               "FILAMENT_CONNECT_PROOF": "fcp_hermes"}
        proc = self.login("--hermes", env=env)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.server.device_requests[0]["connect_proof"], "fcp_hermes")
        self.assertNotIn("connect_proof", self.server.token_polls[0])

    def test_openclaw_first_connect_passes_the_approved_grant_to_the_installer(self):
        openclaw = self.fake_dir / "openclaw"
        openclaw.write_text("#!/usr/bin/env bash\nexit 0\n", newline="\n")
        openclaw.chmod(0o755)
        installer = self.fake_dir / "install.sh"
        installer.write_text(
            'test "$CONNECT_TOKEN" = fmcp_testtoken && test "$OPENCLAW_AGENT" = main && '
            'test -z "${FILAMENT_CONNECT_PROOF:-}" && printf "%s\n" "$FILAMENT_MCP_URL"\n',
            newline="\n",
        )
        env = {**self.env, "PATH": str(self.fake_dir) + os.pathsep + self.env["PATH"],
               "FILAMENT_CONNECT_PROOF": "fcp_openclaw"}
        proc = self.login("--openclaw", "--agent", "main", "--installer", str(installer), env=env)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.server.device_requests[0]["connect_proof"], "fcp_openclaw")
        self.assertNotIn("connect_proof", self.server.token_polls[0])
        self.assertIn(f"{self.server.url}/mcp", proc.stdout)
        self.assertNotIn("fmcp_testtoken", proc.stdout + proc.stderr)

    def test_reconnect_sends_only_the_device_authorization_proof_and_reports_denial(self):
        home = self.use_home()
        proof = "opaque+proof&value="
        self.server.device_error = "access_denied"
        self.server.device_error_description = "That approval was for a different agent."
        proc = self.login(str(home), env={**self.env, "FILAMENT_RECONNECT_TOKEN": proof})
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(self.server.device_requests[0]["reconnect_token"], proof)
        self.assertNotIn("reconnect_token", self.server.token_polls[0])
        self.assertIn("LOGIN_FAILED That approval was for a different agent.", proc.stdout)
        self.assertNotIn(proof, proc.stdout + proc.stderr)
        self.assertFalse((self.state / "token").exists())

    def test_pi_reconnect_updates_the_same_homes_mcp_server(self):
        home = self.use_home(picked=False, user_id="@a:x")
        self.conf.write_text(self.conf.read_text().replace("engine=claude", "engine=pi")
                             .replace("server=filament-tester", "server=filament"))
        settings = home / ".pi-agent" / "mcp.json"
        auth = settings.with_name("mcp-auth.json")
        settings.parent.mkdir()
        url = f"{self.server.url}/mcp"
        settings.write_text(json.dumps({"mcpServers": {
            "filament": {"url": url, "headers": {"Other": "header", "Authorization": "Bearer old"}},
            "other": {"url": "https://other.example/mcp"},
        }}))
        key = f"mcp__filament|{url}"
        other = {"tokens": {"access_token": "another-servers-token"}}
        auth.write_text(json.dumps({key: {"tokens": {"access_token": "old"}},
                                    "mcp__other|https://other.example/mcp": other}))
        proof = "pi+proof"
        proc = self.login(str(home), env={**self.env, "FILAMENT_RECONNECT_TOKEN": proof})
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.server.registered[0]["client_name"], "Pi (filament-watch)")
        self.assertEqual(self.server.device_requests[0]["reconnect_token"], proof)
        self.assertNotIn("reconnect_token", self.server.token_polls[0])
        self.assertEqual(self.server.calls, [{"name": "get_self", "arguments": {}}])
        self.assertEqual(json.loads(settings.read_text())["mcpServers"], {
            "filament": {"url": url, "headers": {"Other": "header"}},
            "other": {"url": "https://other.example/mcp"},
        })
        self.assertEqual(json.loads(auth.read_text()), {
            key: {"tokens": {"access_token": "fmcp_testtoken", "token_type": "Bearer"}},
            "mcp__other|https://other.example/mcp": other,
        })
        if not WINDOWS:
            self.assertEqual(auth.stat().st_mode & 0o777, 0o600)

    def test_hermes_reconnect_passes_only_the_verified_access_token_to_the_plugin(self):
        hermes = self.fake_dir / "hermes"
        hermes.write_text(
            '#!/usr/bin/env bash\nread -r token\n'
            'test "$token" = fmcp_testtoken && test -z "${FILAMENT_RECONNECT_TOKEN:-}" && '
            'printf "%s\\n" "$@" > "${0}.args"\n', newline="\n"
        )
        hermes.chmod(0o755)
        proof = "hermes+proof"
        env = {**self.env, "PATH": str(self.fake_dir) + os.pathsep + self.env["PATH"],
               "FILAMENT_RECONNECT_TOKEN": proof}
        proc = self.login("--hermes", "--agent", "@a:x", env=env)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("APPROVE ", proc.stdout)
        self.assertNotIn(proof, proc.stdout + proc.stderr)
        self.assertEqual(self.server.registered[0]["client_name"], "Hermes (filament-watch)")
        self.assertEqual(self.server.device_requests[0]["reconnect_token"], proof)
        self.assertNotIn("reconnect_token", self.server.token_polls[0])
        self.assertEqual(self.server.calls, [{"name": "get_self", "arguments": {}}])
        self.assertEqual(hermes.with_suffix(".args").read_text().splitlines(),
                         ["filament", "connect", "-p", "--url", f"{self.server.url}/mcp"])

    def test_login_needs_a_home(self):
        proc = self.login()
        self.assertEqual(proc.returncode, 1)
        self.assertIn("needs the agent's home", proc.stderr)

    def test_the_desktop_apps_token_wins_over_a_saved_one(self):
        home = self.use_home()
        self.state.mkdir(exist_ok=True)
        (self.state / "token").write_text("fmcp_stale\n")
        self.conf.write_text(self.conf.read_text() + f"server_url={self.server.url}/elsewhere\n")
        self.server.batches = [{"result": {"work": [message_item("$e1")], "cursor": "c1"}}]
        self.run_watch(self.token_env(), "run", str(home))
        self.assertEqual(len(self.claude_calls("work")), 1, self.log)

    def fake_launchctl(self, runs=True):
        """A launchctl that records its calls and, like launchd, runs the
        plist's program on bootstrap, unless macOS would not let it (`runs`
        False)."""
        path = self.fake_dir / "launchctl"
        path.write_text(FAKE_LAUNCHCTL if runs else FAKE_LAUNCHCTL.replace("RUNS = True", "RUNS = False"), newline="\n")
        path.chmod(0o755)
        self.conf.write_text(self.conf.read_text() + "login_wait_s=3\n")
        env = {**self.env, "FILAMENT_WATCH_LAUNCHCTL": str(path)}
        del env["FILAMENT_WATCH_EXIT_IDLE"]
        self.addCleanup(lambda: self.run_watch(env, "uninstall"))
        return env

    @posix_only
    def test_install_starts_it_at_login_from_its_home(self):
        env = self.fake_launchctl()
        proc = self.run_watch(env, "install")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        home = self.home()
        label = f"dm.filament.watch.{home.name}"
        plist = Path(env["HOME"]) / f"Library/LaunchAgents/{label}.plist"
        text = plist.read_text()
        if shutil.which("plutil"):
            subprocess.run(["plutil", "-lint", str(plist)], check=True, capture_output=True)
        for part in ("/bin/bash", str(self.canonical()), "<string>supervise</string>", str(home),
                     f"<key>WorkingDirectory</key><string>{self.folder}</string>",
                     "RunAtLoad", env["PATH"]):
            self.assertIn(part, text)
        # No credential is ever written there.
        self.assertNotIn("TOKEN", text)
        calls = (self.fake_dir / "launchctl.log").read_text().splitlines()
        uid = os.getuid()
        self.assertEqual(calls, [f"bootout gui/{uid}/{label}", f"bootstrap gui/{uid} {plist}"])
        self.assertIn("starts at login", self.run_watch(env, "status").stdout)

    @posix_only
    def test_uninstall_stops_starting_it_at_login(self):
        env = self.fake_launchctl()
        self.run_watch(env, "install")
        proc = self.run_watch(env, "uninstall")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        label = f"dm.filament.watch.{self.home().name}"
        plist = Path(env["HOME"]) / f"Library/LaunchAgents/{label}.plist"
        self.assertFalse(plist.exists())
        calls = (self.fake_dir / "launchctl.log").read_text().splitlines()
        self.assertEqual(calls[-1], f"bootout gui/{os.getuid()}/{label}")
        self.assertNotIn("starts at login", self.run_watch(env, "status").stdout)

    @posix_only
    def test_an_older_agents_login_item_moves_with_it(self):
        env = self.fake_launchctl()
        old = Path(env["HOME"]) / "Library/LaunchAgents/dm.filament.watch.tester.plist"
        old.parent.mkdir(parents=True)
        old.write_text(f"<plist><key>WorkingDirectory</key><string>{self.folder}</string></plist>\n")
        proc = self.run_watch(env, "start")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(old.exists())
        label = f"dm.filament.watch.{self.home().name}"
        self.assertTrue((old.parent / f"{label}.plist").exists())
        calls = (self.fake_dir / "launchctl.log").read_text().splitlines()
        self.assertIn(f"bootout gui/{os.getuid()}/dm.filament.watch.tester", calls)

    @posix_only
    def test_where_macos_will_not_run_it_at_login_it_runs_until_a_restart(self):
        env = self.fake_launchctl(runs=False)
        proc = self.run_watch(env, "install")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(proc.stdout.startswith("NOT_AT_LOGIN"), proc.stdout)
        label = f"dm.filament.watch.{self.home().name}"
        plist = Path(env["HOME"]) / f"Library/LaunchAgents/{label}.plist"
        self.assertFalse(plist.exists())
        calls = (self.fake_dir / "launchctl.log").read_text().splitlines()
        self.assertEqual(calls[-1], f"bootout gui/{os.getuid()}/{label}")
        status = self.run_watch(env, "status").stdout
        self.assertIn("running", status)
        self.assertNotIn("starts at login", status)

    @posix_only
    def test_on_macos_start_hands_the_supervisor_to_a_launchd_job_of_its_own(self):
        env = {**self.fake_launchctl(), "FILAMENT_AGENT_TOKEN": "fmcp_testtoken",
               "FILAMENT_SERVER_URL": f"{self.server.url}/mcp", "ANTHROPIC_API_KEY": "sk-ant-test"}
        proc = self.start_watch(env, "--json")
        out = json.loads(proc.stdout)
        self.assertEqual(out["result"], "started", proc.stdout + proc.stderr)
        home = self.home()
        label = f"dm.filament.watch.bg.{home.name}"
        state = home / ".filament-watch"
        uid = os.getuid()
        calls = (self.fake_dir / "launchctl.log").read_text().splitlines()
        self.assertEqual(calls[0], f"bootout gui/{uid}/{label}")
        self.assertTrue(calls[1].startswith(f"bootstrap gui/{uid} {state}/"), calls)
        job = json.loads((self.fake_dir / "last-job.json").read_text())
        # Written for launchd alone, and gone once it has the job: the token
        # it carries isn't left on disk.
        self.assertEqual(job["mode"], 0o600)
        self.assertFalse(Path(job["path"]).exists())
        self.assertEqual(job["job"]["Label"], label)
        self.assertEqual(job["job"]["ProgramArguments"][2:], ["supervise", str(home)])
        self.assertNotIn("KeepAlive", job["job"])
        # It carries the rest of the caller's environment too: the agent's CLI
        # finds itself and its keys through it.
        passed = job["job"]["EnvironmentVariables"]
        self.assertEqual(passed["FILAMENT_AGENT_TOKEN"], "fmcp_testtoken")
        self.assertEqual(passed["ANTHROPIC_API_KEY"], "sk-ant-test")
        self.assertEqual(passed["PATH"], env["PATH"])
        # Not a login item: nothing goes in LaunchAgents.
        self.assertFalse((Path(env["HOME"]) / "Library/LaunchAgents").exists())
        self.assertEqual((state / "bg-label").read_text(), f"{label}\n")
        # Stopped, the job leaves launchd too.
        self.assertIn("stopped", self.run_watch(env, "stop").stdout)
        calls = (self.fake_dir / "launchctl.log").read_text().splitlines()
        self.assertEqual(calls[-1], f"bootout gui/{uid}/{label}")
        self.assertFalse((state / "bg-label").exists())

    @posix_only
    def test_where_launchd_wont_take_it_start_runs_it_as_before(self):
        env = {**self.fake_launchctl(), "FAKE_LAUNCHCTL_FAILS": "1"}
        proc = self.start_watch(env, "--json")
        self.assertEqual(json.loads(proc.stdout)["result"], "started", proc.stdout + proc.stderr)
        self.assertFalse((self.home() / ".filament-watch/bg-label").exists())
        self.assertFalse(list((self.home() / ".filament-watch").glob(".bg.*.plist")))
        self.assertIn("running", self.run_watch(env, "status").stdout)
        self.assertIn("stopped", self.run_watch(env, "stop").stdout)

    @posix_only
    def test_install_stops_a_watcher_waiting_on_the_wake_url(self):
        env = self.fake_launchctl()
        fetch = self.fake_dir / "fetch"
        (fetch / "get_wake_url").mkdir(parents=True)
        (fetch / "get_wake_url/1.json").write_text(json.dumps(
            {"wake_url": f"{self.server.url}/wake", "wake_token": "tok"}))
        self.server.wake_hold = 45
        self.assertEqual(self.run_watch(env, "start").returncode, 0, self.log)
        deadline = time.time() + 15
        while self.server.wake_requests == 0 and time.time() < deadline:
            time.sleep(0.1)
        self.assertEqual(self.server.wake_requests, 1, self.log)
        began = time.time()
        proc = self.run_watch(env, "install")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertLess(time.time() - began, 25)

    @posix_only
    def test_another_folders_agent_of_the_same_name_keeps_its_login_item(self):
        self.use_home("abcd1234")
        env = self.fake_launchctl()
        plist = Path(env["HOME"]) / "Library/LaunchAgents/dm.filament.watch.abcd1234.plist"
        plist.parent.mkdir(parents=True)
        theirs = "<plist><key>WorkingDirectory</key><string>/elsewhere</string></plist>\n"
        plist.write_text(theirs)
        proc = self.run_watch(env, "install")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("another folder", proc.stderr)
        self.assertEqual(plist.read_text(), theirs)
        self.assertFalse((self.fake_dir / "launchctl.log").exists())
        self.run_watch(env, "uninstall")
        self.assertEqual(plist.read_text(), theirs)
        self.assertNotIn("starts at login", self.run_watch(env, "status").stdout)

    @posix_only
    def test_an_agent_the_desktop_app_lists_is_not_installed(self):
        env = self.fake_launchctl()
        listing = app_data(env["HOME"]) / "electron-app"
        listing.mkdir(parents=True)
        (listing / "local-agent-sessions.json").write_text(json.dumps(
            [{"dir": str(self.folder), "runtime": "claude"}]))
        proc = self.run_watch(env, "install")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("desktop app runs this agent", proc.stderr)
        self.assertFalse((self.fake_dir / "launchctl.log").exists())

    @posix_only
    def test_an_agent_the_desktop_app_runs_is_not_installed(self):
        env = {**self.fake_launchctl(), "FILAMENT_AGENT_TOKEN": "fmcp_testtoken"}
        proc = self.run_watch(env, "install")
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse((self.fake_dir / "launchctl.log").exists())

    @posix_only
    def test_start_twice_runs_one_watcher(self):
        env = {**self.token_env()}
        env.pop("FILAMENT_WATCH_EXIT_IDLE")
        start = lambda: subprocess.run([BASH, str(self.watch), "start"], env=env,
                                       capture_output=True, text=True, timeout=30 * SLOW)
        first = start()
        self.addCleanup(lambda: subprocess.run([BASH, str(self.watch), "stop"], env=env,
                                               capture_output=True, timeout=30 * SLOW))
        self.assertIn("started", first.stdout, first.stderr)
        self.assertIn("already runs", start().stdout)

    # --- Agent homes -----------------------------------------------------------

    def test_run_finds_the_home_from_the_folder_it_works_in(self):
        home = self.use_home()
        self.server.batches = [{"result": {"work": [message_item("$e1")], "cursor": "c1"}}]
        self.run_watch(self.token_env(), "run", str(self.folder))
        work = self.claude_calls("work")
        self.assertEqual(len(work), 1, self.log)
        notes = self.value(work[0], "--append-system-prompt")
        self.assertIn(norm(f"cat '{home / 'filament-agent.md'}'"), norm(notes))
        self.assertIn(norm(home / "filament-watch.conf"), norm(notes))
        # Settings and state live in the home; the folder gets none.
        self.assertEqual((home / ".filament-watch/cursor").read_text().strip(), "c1")
        self.assertFalse((self.folder / ".filament-watch").exists())
        conf = (home / "filament-watch.conf").read_text()
        self.assertIn("agent=abcd1234\n", conf)
        self.assertIn(norm(f"dir={self.folder}\n"), norm(conf))
        self.assertIn(norm("watching abcd1234 in " + str(self.folder)), norm(self.log))

    def test_run_takes_a_home_that_is_its_own_folder(self):
        home = self.use_home(picked=False)
        self.server.batches = [{"result": {"work": [message_item("$e1")], "cursor": "c1"}}]
        self.run_watch(self.token_env(), "run", str(home))
        self.assertEqual(len(self.claude_calls("work")), 1, self.log)
        self.assertIn(norm(f"watching abcd1234 in {home}"), norm(self.log))
        self.assertEqual((home / ".filament-watch/cursor").read_text().strip(), "c1")

    def test_the_desktop_apps_call_runs_an_older_folder_in_place(self):
        # The desktop app runs its own copy, outside the folder, on the folder.
        copy = self.fake_dir.parent / "userData/filament-watch/filament-watch"
        copy.parent.mkdir(parents=True)
        shutil.copy(SCRIPT, copy)
        (self.agents / "tester.md").unlink()
        (self.folder / ".filament-agent-name").write_text("Tester\n")
        self.server.batches = [{"result": {"work": [message_item("$e1")], "cursor": "c1"}}]
        proc = subprocess.run([BASH, str(copy), "run", str(self.folder)], env=self.token_env(),
                              cwd=self.folder, capture_output=True, text=True, timeout=60 * SLOW)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(self.claude_calls("work")), 2, proc.stderr)  # first run, then work
        self.assertEqual((self.state / "cursor").read_text().strip(), "c1")
        self.assertEqual(list(self.agents.glob("*/")), [])
        self.assertFalse((Path(self.env["HOME"]) / ".filament").exists())
        self.assertIn("WATCH_VERSION=", self.watch.read_text())

    def test_a_new_home_has_its_first_session_then_its_work(self):
        home = self.use_home(body=False)
        self.server.batches = [{"result": {"work": [message_item("$e1")], "cursor": "c1"}}]
        self.run_watch(self.token_env())
        calls = self.claude_calls()
        self.assertEqual(self.value(calls[0], "-p"), "/filament:filament-agent abcd1234", self.log)
        self.assertIn("$e1", self.value(calls[1], "-p"))
        text = (home / "filament-agent.md").read_text()
        self.assertIn("user_id:", text)
        self.assertIn("## Who I am", text)

    def test_an_older_plugins_flat_agent_file_moves_into_the_home(self):
        home = self.use_home(body=False)
        self.server.batches = [{"result": {"work": [message_item("$e1")], "cursor": "c1"}}]
        self.run_watch({**self.token_env(), "FAKE_FIRST_RUN": "flat"})
        calls = self.claude_calls()
        # One first session, not one again and again, then the work.
        self.assertEqual(len([c for c in calls if self.value(c, "-p").startswith("/filament:")]), 1, self.log)
        self.assertIn("$e1", self.value(calls[1], "-p"))
        text = (home / "filament-agent.md").read_text()
        self.assertIn("\nid: abcd1234\n", text)
        self.assertIn("\nuser_id: '@a:x'\n", text)
        self.assertIn("backchannel: '!bc:x'\n", text)
        self.assertIn("\n# Cool Agent\n", text)
        self.assertIn("## Who I am\nAn older plugin's agent.", text)
        self.assertNotIn("# Tester", text)
        self.assertFalse((self.agents / "abcd1234.md").exists())
        self.assertEqual(len(list((self.agents / ".retired").glob("abcd1234-*.md"))), 1)
        self.assertIn("moved the agent file an older plugin wrote", self.log)

    def test_a_first_session_runs_the_skill_the_guide_installed(self):
        self.use_home(body=False)
        skill = Path(self.env["HOME"]) / ".claude/skills/filament-agent/SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("# skill\n")
        self.run_watch(self.token_env())
        self.assertEqual(self.value(self.claude_calls()[0], "-p"), "/filament-agent abcd1234", self.log)

    @posix_only
    def test_start_moves_an_older_agent_into_a_home(self):
        self.state.mkdir()
        (self.state / "cursor").write_text("c0\n")
        env = {**self.token_env()}
        env.pop("FILAMENT_WATCH_EXIT_IDLE")
        proc = self.start_watch(env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        home = self.home()
        self.assertRegex(home.name, r"^[a-z0-9]{8}$")
        text = (home / "filament-agent.md").read_text()
        self.assertTrue(text.startswith(f"---\nid: {home.name}\nengine: claude\n"), text)
        # The folder stays where it works, and the server keeps its name.
        self.assertIn(norm(f"dir: {self.folder}\n"), norm(text))
        self.assertIn("server: filament-tester\n", text)
        self.assertFalse((self.agents / "tester.md").exists())
        self.assertFalse(self.conf.exists())
        self.assertFalse(self.state.exists())
        self.assertEqual((home / ".filament-watch/cursor").read_text(), "c0\n")
        conf = (home / "filament-watch.conf").read_text()
        for line in (f"agent={home.name}", "server=filament-tester", "engine=claude", f"dir={self.folder}"):
            self.assertIn(norm(line + "\n"), norm(conf))
        # The folder's copy is now a shim that runs the canonical one.
        shim = self.watch.read_text()
        self.assertEqual(len(shim.splitlines()), 2, shim)
        self.assertIn(".filament/bin/filament-watch", shim)
        self.assertIn("WATCH_VERSION=", self.canonical().read_text())
        status = json.loads(self.run_watch(env, "status", "--json").stdout)
        self.assertEqual(norm(status["home"]), norm(home))
        self.assertTrue(status["running"])

    @posix_only
    def test_moving_into_a_home_is_safe_to_run_again(self):
        self.state.mkdir()
        (self.state / "cursor").write_text("c0\n")
        env = {**self.token_env()}
        env.pop("FILAMENT_WATCH_EXIT_IDLE")
        self.assertEqual(self.start_watch(env).returncode, 0, self.log)
        self.run_watch(env, "stop")
        self.assertEqual(self.start_watch(env).returncode, 0, self.log)
        self.home()  # still exactly one
        # A move stopped after the agent file moved finishes on the next run.
        self.run_watch(env, "stop")
        home = self.home()
        (home / "filament-watch.conf").rename(self.conf)
        (home / ".filament-watch").rename(self.state)
        self.run_watch(self.token_env(), "run", str(self.folder))
        self.assertTrue((home / "filament-watch.conf").exists(), self.log)
        self.assertEqual((home / ".filament-watch/cursor").read_text(), "c0\n")
        self.assertFalse(self.state.exists())
        self.assertEqual(len(list(self.agents.glob("*/filament-agent.md"))), 1)

    @posix_only
    def test_start_does_nothing_when_one_runs(self):
        self.use_home()
        env = {**self.token_env()}
        env.pop("FILAMENT_WATCH_EXIT_IDLE")
        first = self.start_watch(env)
        self.assertIn("started", first.stdout, first.stderr)
        status = json.loads(self.run_watch(env, "status", "--json").stdout)
        again = self.run_watch(env, "start")
        self.assertIn(f"already runs (pid {status['pid']})", again.stdout)
        self.assertEqual(json.loads(self.run_watch(env, "status", "--json").stdout)["pid"], status["pid"])

    @posix_only
    def test_status_json(self):
        home = self.use_home()
        env = {**self.token_env()}
        env.pop("FILAMENT_WATCH_EXIT_IDLE")
        stopped = json.loads(self.run_watch(env, "status", "--json").stdout)
        self.assertFalse(stopped["running"])
        self.assertIsNone(stopped["pid"])
        self.start_watch(env)
        status = json.loads(self.run_watch(env, "status", "--json").stdout)
        self.assertEqual(set(status), {
            "agent", "name", "home", "dir", "server", "engine", "running", "pid", "supervisor_pid",
            "mode", "version", "listener_id", "refused", "listening_elsewhere", "starts_at_login",
            "desktop_app", "log", "log_tail", "state", "transport", "started_at",
            "supervisor_started_at", "script_version", "last_failure", "first_run"})
        self.assertIsNone(status["last_failure"])
        self.assertIsNone(status["first_run"])
        self.assertEqual(stopped["state"], "stopped")
        self.assertIsNone(stopped["transport"])
        self.assertIsNone(stopped["started_at"])
        self.assertEqual(status["state"], "running")
        self.assertEqual(status["transport"], "token")
        self.assertRegex(status["started_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertRegex(status["supervisor_started_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(status["script_version"], status["version"])
        self.assertRegex(status["listener_id"], r"^fw:.+:abcd1234$")
        self.assertEqual(status["agent"], "abcd1234")
        self.assertEqual(status["name"], "Tester")
        self.assertEqual(norm(status["home"]), norm(home))
        self.assertEqual(norm(status["dir"]), norm(self.folder))
        self.assertEqual(status["mode"], "token")
        self.assertTrue(status["running"])
        self.assertIsInstance(status["pid"], int)
        self.assertIsInstance(status["supervisor_pid"], int)
        self.assertIsNone(status["refused"])
        self.assertEqual(norm(status["log"]), norm(home / ".filament-watch/log"))
        self.assertTrue(any("watching abcd1234" in line for line in status["log_tail"]), status)

    def test_listener_id_names_this_computer_and_the_agent(self):
        self.use_home()
        self.run_watch(self.token_env())
        self.run_watch(self.token_env())
        ids = {c["arguments"].get("listener_id") for c in self.server.calls if c["name"] == "poll_work"}
        (listener,) = ids  # the same across restarts
        self.assertRegex(listener, r"^fw:[A-Za-z0-9._:@/-]+:abcd1234$")
        self.assertLessEqual(len(listener), 200)

    def test_listening_elsewhere_waits_then_tries_again(self):
        self.server.elsewhere = [{"listener_id": "fw:laptop:tester", "since": iso_in(-60),
                                  "expires_at": iso_in(2)}]
        self.server.batches = [{"result": {"work": [message_item("$e1")], "cursor": "c1"}}]
        env = {**self.token_env(), "FILAMENT_WATCH_ELSEWHERE_MIN_S": "1"}
        began = time.time()
        proc = self.run_watch(env)
        self.assertEqual(proc.returncode, 0, self.log)
        self.assertIn("listening elsewhere: fw:laptop:tester holds this agent's work", self.log)
        self.assertGreaterEqual(time.time() - began, 1)
        self.assertEqual(len(self.claude_calls("work")), 1, self.log)
        self.assertFalse((self.state / "elsewhere").exists())

    def test_a_standby_looks_again_without_sleeping_out_a_long_lease(self):
        self.server.elsewhere = [{"listener_id": "fw:laptop:tester", "since": iso_in(-60),
                                  "expires_at": iso_in(110)}]
        self.server.batches = [{"result": {"work": [message_item("$e1")], "cursor": "c1"}}]
        began = time.time()
        proc = self.run_watch(self.token_env())
        self.assertEqual(proc.returncode, 0, self.log)
        self.assertRegex(self.log, r"trying again in (29|30)s")
        self.assertLess(time.time() - began, 100)

    def test_a_wake_url_another_listener_took_over_waits_then_tries_again(self):
        fetch = self.fake_dir / "fetch"
        (fetch / "get_wake_url").mkdir(parents=True)
        for n in (1, 2):
            (fetch / f"get_wake_url/{n}.json").write_text(json.dumps(
                {"wake_url": f"{self.server.url}/wake", "wake_token": "tok"}))
        (fetch / "poll_work").mkdir()
        (fetch / "poll_work/1.json").write_text(json.dumps({"work": [message_item("$e1")], "cursor": "c1"}))
        self.server.wake_elsewhere = 1
        self.server.wakes = [1]
        proc = self.run_watch({**self.env, "FILAMENT_WATCH_ELSEWHERE_MIN_S": "1"})
        self.assertEqual(proc.returncode, 0, self.log)
        self.assertIn("listening elsewhere: fw:other:x", self.log)
        fetches = [self.value(f, "--allowedTools") for f in self.claude_calls("fetch")]
        self.assertEqual(fetches.count("mcp__filament-tester__get_wake_url"), 2, self.log)
        self.assertEqual(len(self.claude_calls("work")), 1)

    def test_get_wake_url_answering_listening_elsewhere_gives_no_url(self):
        fetch = self.fake_dir / "fetch"
        (fetch / "get_wake_url").mkdir(parents=True)
        (fetch / "get_wake_url/1.json").write_text(json.dumps(
            {"listening_elsewhere": {"listener_id": "fw:laptop:tester", "since": iso_in(-5),
                                     "expires_at": iso_in(1)}, "hint": "don't poll"}))
        (fetch / "get_wake_url/2.json").write_text(json.dumps(
            {"wake_url": f"{self.server.url}/wake", "wake_token": "tok"}))
        proc = self.run_watch({**self.env, "FILAMENT_WATCH_ELSEWHERE_MIN_S": "1"})
        self.assertEqual(proc.returncode, 0, self.log)
        self.assertIn("listening elsewhere: fw:laptop:tester", self.log)
        self.assertNotIn("gave no URL; this server may be too old", self.log.split("listening elsewhere")[0])

    @posix_only
    def test_stop_gives_up_the_lease(self):
        self.use_home()
        env = {**self.token_env()}
        env.pop("FILAMENT_WATCH_EXIT_IDLE")
        self.start_watch(env)
        self.assertTrue(self.wait_for(lambda: any(c["name"] == "poll_work" for c in self.server.calls)))
        proc = self.run_watch(env, "stop")
        self.assertIn("stopped", proc.stdout, proc.stderr)
        releases = [c["arguments"] for c in self.server.calls
                    if c["name"] == "poll_work" and c["arguments"].get("release_listener")]
        self.assertEqual(len(releases), 1, self.server.calls)
        self.assertRegex(releases[0]["listener_id"], r"^fw:.+:abcd1234$")
        self.assertFalse(json.loads(self.run_watch(env, "status", "--json").stdout)["running"])

    @posix_only
    def test_the_supervisor_starts_a_stopped_watcher_again(self):
        self.use_home()
        env = {**self.token_env(), "FILAMENT_WATCH_BACKOFF_S": "1"}
        self.start_watch(env)
        log = self.state / "log"
        self.assertTrue(self.wait_for(lambda: log.read_text().count("watching abcd1234") >= 3, 20),
                        log.read_text())
        text = log.read_text()
        self.assertIn("starting it again in 1s", text)
        self.assertIn("starting it again in 2s", text)

    @posix_only
    def test_a_refused_agent_stays_stopped_and_says_so(self):
        home = self.use_home()
        env = {**self.token_env(), "FILAMENT_AGENT_TOKEN": "fmcp_revoked", "FILAMENT_WATCH_BACKOFF_S": "1"}
        env.pop("FILAMENT_WATCH_EXIT_IDLE")
        self.start_watch(env)
        agent_file = home / "filament-agent.md"
        self.assertTrue(self.wait_for(lambda: "refused:" in agent_file.read_text()), (self.state / "log").read_text())
        self.assertTrue(self.wait_for(lambda: not json.loads(
            self.run_watch(env, "status", "--json").stdout)["supervisor_pid"]))
        status = json.loads(self.run_watch(env, "status", "--json").stdout)
        self.assertRegex(status["refused"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(status["state"], "refused")
        self.assertFalse(status["running"])
        # The next start tries again.
        self.run_watch({**env, "FILAMENT_AGENT_TOKEN": "fmcp_testtoken"}, "start")
        self.assertNotIn("refused:", agent_file.read_text())

    # --- What the desktop app relies on (start, stop, status --json) ------------

    def test_a_refusal_during_the_mcp_handshake_stops_before_polling(self):
        home = self.use_home()
        self.server.initialized_status = 401
        proc = self.run_watch(self.token_env(), "run", str(home))
        self.assertEqual(proc.returncode, 3, proc.stderr)
        self.assertEqual(self.server.calls, [])

    def test_a_json_rpc_auth_error_on_initialize_stops_before_polling(self):
        home = self.use_home()
        self.server.initialize_error = -32001
        proc = self.run_watch(self.token_env(), "run", str(home))
        self.assertEqual(proc.returncode, 3, proc.stderr)
        self.assertEqual(self.server.calls, [])

    def test_invalid_device_grant_ends_login_without_saving_credentials(self):
        home = self.use_home()
        self.server.device_error = "invalid_grant"
        proc = self.login(str(home))
        self.assertEqual(proc.returncode, 1)
        self.assertIn("LOGIN_FAILED Filament ended the sign-in: invalid_grant", proc.stdout)
        self.assertEqual(len(self.server.token_polls), 1)
        self.assertFalse((self.state / "token").exists())
        self.assertEqual(self.mcp_calls(), [])

    def test_foreground_poll_refusal_is_visible_after_the_watcher_exits(self):
        home = self.use_home()
        self.server.status_for_poll = 401
        proc = self.run_watch(self.token_env(), "run", str(home))
        self.assertEqual(proc.returncode, 3, proc.stderr)
        self.assertIn("Reconnect", proc.stderr)
        status = json.loads(self.run_watch(self.env, "status", "--json", str(home)).stdout)
        self.assertEqual(status["state"], "refused")
        self.assertIsNotNone(status["refused"])
        self.assertEqual(self.login(str(home)).returncode, 0)
        status = json.loads(self.run_watch(self.env, "status", "--json", str(home)).stdout)
        self.assertEqual(status["state"], "stopped")
        self.assertIsNone(status["refused"])

    def test_foreground_run_clears_a_previous_refusal_after_a_successful_poll(self):
        home = self.use_home()
        agent_file = home / "filament-agent.md"
        self.server.status_for_poll = 401
        refused = self.run_watch(self.token_env(), "run", str(home))
        self.assertEqual(refused.returncode, 3, refused.stderr)
        self.assertTrue((self.state / "refused").exists())
        self.assertIn("refused:", agent_file.read_text())

        self.server.status_for_poll = 200
        self.server.agent_token = "fmcp_new"
        accepted = self.run_watch({**self.token_env(), "FILAMENT_AGENT_TOKEN": self.server.agent_token},
                                  "run", str(home))
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        self.assertFalse((self.state / "refused").exists())
        self.assertNotIn("refused:", agent_file.read_text())
        status = json.loads(self.run_watch(self.env, "status", "--json", str(home)).stdout)
        self.assertEqual(status["state"], "stopped")
        self.assertIsNone(status["refused"])

    def desktop_env(self):
        env = {**self.token_env()}
        env.pop("FILAMENT_WATCH_EXIT_IDLE")
        return env

    @posix_only
    def test_start_and_stop_json_say_what_happened(self):
        home = self.use_home()
        env = self.desktop_env()
        began = time.time()
        proc = self.run_watch(env, "start", "--json", str(home))
        self.addCleanup(lambda: self.run_watch(env, "stop", str(home)))
        self.assertLess(time.time() - began, 10 * SLOW)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        started = json.loads(proc.stdout)
        self.assertEqual(started["result"], "started")
        self.assertEqual(started["agent"], "abcd1234")
        self.assertEqual(norm(started["home"]), norm(home))
        self.assertIsInstance(started["pid"], int)
        self.assertIsInstance(started["supervisor_pid"], int)
        self.assertEqual(norm(started["log"]), norm(home / ".filament-watch/log"))
        again = self.run_watch(env, "start", "--json", str(home))
        self.assertEqual(again.returncode, 0)
        self.assertEqual(json.loads(again.stdout)["result"], "already_running")
        self.assertEqual(json.loads(again.stdout)["pid"], started["pid"])
        stopped = self.run_watch(env, "stop", "--json", str(home))
        self.assertEqual(json.loads(stopped.stdout)["result"], "stopped", stopped.stderr)
        self.assertIsNone(json.loads(stopped.stdout)["pid"])
        self.assertEqual(json.loads(self.run_watch(env, "stop", "--json", str(home)).stdout)["result"], "not_running")

    @posix_only
    def test_start_detaches_from_its_caller(self):
        home = self.use_home()
        env = self.desktop_env()
        proc = self.run_watch(env, "start", "--json", str(home))
        self.addCleanup(lambda: self.run_watch(env, "stop", str(home)))
        supervisor = json.loads(proc.stdout)["supervisor_pid"]
        # A session and process group of its own, and no longer anyone's child.
        self.assertNotEqual(os.getsid(supervisor), os.getsid(0))
        self.assertEqual(os.getpgid(supervisor), supervisor)
        ppid = subprocess.run(["ps", "-o", "ppid=", "-p", str(supervisor)], capture_output=True, text=True).stdout.strip()
        self.assertNotIn(ppid, ("", str(os.getpid())))

    @posix_only
    def test_two_starts_at_once_run_one_supervisor(self):
        home = self.use_home()
        env = self.desktop_env()
        procs = [subprocess.Popen([BASH, str(self.watch), "start", "--json", str(home)], env=env,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(2)]
        self.addCleanup(lambda: self.run_watch(env, "stop", str(home)))
        outs = [p.communicate(timeout=120 * SLOW) for p in procs]
        results = sorted(json.loads(out)["result"] for out, _ in outs)
        log = (home / ".filament-watch/log").read_text() if (home / ".filament-watch/log").exists() else ""
        self.assertEqual(results, ["already_running", "started"], f"{outs}\n--- log\n{log[-3000:]}")
        time.sleep(2)
        supervisors = subprocess.run(["pgrep", "-f", f"supervise {home}"], capture_output=True, text=True).stdout.split()
        self.assertEqual(len(supervisors), 1, supervisors)

    @posix_only
    def test_start_says_a_refused_agent_is_refused(self):
        home = self.use_home()
        env = {**self.desktop_env(), "FILAMENT_AGENT_TOKEN": "fmcp_revoked"}
        proc = self.run_watch(env, "start", "--json", str(home))
        self.assertEqual(proc.returncode, 3, proc.stderr)
        result = json.loads(proc.stdout)
        self.assertEqual(result["result"], "refused")
        self.assertRegex(result["refused"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        text = self.run_watch(env, "start", str(home))
        self.assertEqual(text.returncode, 3)
        self.assertIn("REFUSED", text.stderr)

    @posix_only
    def test_start_says_which_commands_are_missing(self):
        home = self.use_home()
        env = {**self.desktop_env(), "FILAMENT_WATCH_CLAUDE": str(self.fake_dir / "no-claude")}
        (home / "filament-watch.conf").write_text("agent=abcd1234\nserver=filament-tester\nengine=codex\n")
        env["FILAMENT_WATCH_CODEX"] = ""
        env["PATH"] = "/usr/bin:/bin"
        proc = self.run_watch(env, "start", "--json", str(home))
        if shutil.which("codex", path=env["PATH"]):
            self.skipTest("codex is in /usr/bin")
        self.assertEqual(proc.returncode, 4, proc.stderr)
        result = json.loads(proc.stdout)
        self.assertEqual(result["result"], "missing_tools")
        self.assertIn("codex", result["missing"])
        text = self.run_watch(env, "start", str(home))
        self.assertEqual(text.returncode, 4)
        self.assertIn("MISSING_TOOLS:", text.stderr)
        self.assertFalse((home / ".filament-watch/supervisor").exists())

    @posix_only
    def test_stop_stops_the_agents_sessions(self):
        home = self.use_home()
        env = {**self.desktop_env(), "FAKE_WORK_SECONDS": "60"}
        self.server.batches = [{"result": {"work": [message_item("$e1")], "cursor": "c1"}}]
        self.run_watch(env, "start", str(home))
        runs = home / ".filament-watch/runs"
        self.assertTrue(self.wait_for(lambda: list(runs.glob("*.pid"))), (home / ".filament-watch/log").read_text())
        (pidfile,) = list(runs.glob("*.pid"))
        self.assertTrue(self.wait_for(lambda: pidfile.read_text().strip()))
        session = int(pidfile.read_text())
        self.assertIn("stopped", self.run_watch(env, "stop", str(home)).stdout)

        self.assertTrue(self.wait_for(lambda: not alive(session)))

    @posix_only
    def test_the_desktop_starts_an_agent_it_lists_from_its_own_copy(self):
        home = self.use_home()
        listing = app_data(self.env["HOME"]) / "electron-app"
        listing.mkdir(parents=True)
        (listing / "local-agent-sessions.json").write_text(json.dumps([{"dir": str(self.folder), "runtime": "claude"}]))
        copy = listing / "filament-watch/filament-watch"
        copy.parent.mkdir()
        shutil.copy(SCRIPT, copy)
        env = self.desktop_env()
        env.pop("FILAMENT_AGENT_TOKEN")
        env.pop("FILAMENT_SERVER_URL")
        run = lambda *args: subprocess.run([BASH, str(copy), *args], env=env, cwd="/", capture_output=True,
                                           text=True, timeout=60 * SLOW)
        proc = run("start", "--json", str(home))
        self.addCleanup(lambda: run("stop", str(home)))
        self.assertEqual(json.loads(proc.stdout)["result"], "started", proc.stderr)
        # The supervisor runs the canonical copy the desktop's copy installed.
        self.assertTrue(self.canonical().exists())
        supervisor = json.loads(proc.stdout)["supervisor_pid"]
        command = subprocess.run(["ps", "-o", "command=", "-p", str(supervisor)], capture_output=True, text=True).stdout
        self.assertIn(norm(self.canonical()), norm(command))
        status = json.loads(run("status", "--json", str(home)).stdout)
        self.assertEqual(status["state"], "running")
        self.assertEqual(status["transport"], "wake")
        self.assertIn("stopped", run("stop", str(home)).stdout)

    def list_in_desktop_app(self):
        listing = app_data(self.env["HOME"]) / "electron-app"
        listing.mkdir(parents=True, exist_ok=True)
        (listing / "local-agent-sessions.json").write_text(json.dumps([{"dir": str(self.folder), "runtime": "claude"}]))

    def run_mode(self):
        info = self.state / "run-info"
        return info.read_text() if info.exists() else ""

    @posix_only
    def test_the_desktop_apps_token_is_kept_for_a_terminal_start(self):
        self.use_home()
        self.list_in_desktop_app()
        env = self.desktop_env()
        self.start_watch(env)
        token = self.state / "token"
        self.assertTrue(self.wait_for(token.exists), self.log)
        self.assertEqual(token.read_text().strip(), "fmcp_testtoken")
        if not WINDOWS:  # Windows files have no mode bits
            self.assertEqual(token.stat().st_mode & 0o777, 0o600)
        self.assertIn(f"server_url={self.server.url}/mcp\n", self.conf.read_text())
        self.run_watch(env, "stop")
        # A terminal session's start: no token in its environment, and the app
        # still lists the agent. It starts, and waits by the kept token.
        terminal = {k: v for k, v in env.items() if k not in ("FILAMENT_AGENT_TOKEN", "FILAMENT_SERVER_URL")}
        proc = self.start_watch(terminal)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("desktop app runs", proc.stdout)
        self.assertTrue(self.wait_for(lambda: "mode=token" in self.run_mode()), self.run_mode())

    @posix_only
    def test_a_watcher_waiting_through_its_engine_takes_the_apps_token(self):
        self.use_home()
        env = self.desktop_env()
        terminal = {k: v for k, v in env.items() if k not in ("FILAMENT_AGENT_TOKEN", "FILAMENT_SERVER_URL")}
        self.start_watch(terminal)
        self.assertTrue(self.wait_for(lambda: "mode=wake" in self.run_mode()), self.run_mode())
        before = self.run_mode()
        proc = self.run_watch(env, "start", "--json")
        self.assertEqual(json.loads(proc.stdout)["result"], "started", proc.stdout + proc.stderr)
        self.assertTrue(self.wait_for(lambda: "mode=token" in self.run_mode()), self.run_mode())
        self.assertNotEqual(self.run_mode(), before)
        # Started again with the same token, it does nothing.
        again = self.run_watch(env, "start", "--json")
        self.assertEqual(json.loads(again.stdout)["result"], "already_running", again.stdout + again.stderr)

    @posix_only
    def test_start_starts_an_agent_the_desktop_app_lists_like_any_other(self):
        self.list_in_desktop_app()
        env = self.desktop_env()
        env.pop("FILAMENT_AGENT_TOKEN")
        env.pop("FILAMENT_SERVER_URL")
        proc = self.start_watch(env, "--json")
        out = json.loads(proc.stdout)
        self.assertEqual(out["result"], "started", proc.stdout + proc.stderr)
        # Moved into its home on the way, as any older agent's start does.
        self.assertFalse((self.agents / "tester.md").exists())
        self.assertEqual(norm(out["home"]), norm(self.home()))


    @posix_only
    def test_migrate_moves_an_older_agent_that_isnt_running(self):
        self.state.mkdir()
        (self.state / "cursor").write_text("c0\n")
        proc = self.run_watch(self.env, "migrate", "--json", str(self.folder))
        out = json.loads(proc.stdout)
        self.assertEqual(out["result"], "moved", proc.stdout + proc.stderr)
        home = self.home()
        self.assertEqual(norm(out["home"]), norm(home))
        self.assertEqual(out["agent"], home.name)
        self.assertFalse((self.agents / "tester.md").exists())
        self.assertFalse(self.conf.exists())
        self.assertEqual((home / ".filament-watch/cursor").read_text(), "c0\n")
        # Moved, not started.
        self.assertIsNone(out["pid"])
        self.assertFalse((home / ".filament-watch/lock").exists())
        self.assertFalse((home / ".filament-watch/starting").exists())
        again = json.loads(self.run_watch(self.env, "migrate", "--json", str(self.folder)).stdout)
        self.assertEqual(again["result"], "home")
        self.assertEqual(norm(again["home"]), norm(home))

    @posix_only
    def test_migrate_with_no_path_moves_every_older_agent(self):
        other = self.folder.parent / "Other"
        other.mkdir()
        (other / "filament-watch.conf").write_text("agent=other\nserver=filament-other\nengine=claude\n")
        (self.agents / "other.md").write_text(f"---\nserver: filament-other\ndir: {other}\n---\n# Other\n")
        listing = app_data(self.env["HOME"]) / "electron-app"
        listing.mkdir(parents=True)
        (listing / "local-agent-sessions.json").write_text(json.dumps([{"dir": str(other), "runtime": "claude"}]))
        # The desktop app's own copy, outside every folder, says --all.
        proc = subprocess.run([BASH, str(SCRIPT), "migrate", "--all", "--json"], env=self.env,
                              cwd=self.folder, capture_output=True, text=True, timeout=60 * SLOW)
        results = {r["dir"]: r for r in map(json.loads, proc.stdout.splitlines())}
        self.assertEqual(results[str(self.folder)]["result"], "moved", proc.stdout + proc.stderr)
        self.assertEqual(results[str(other)]["result"], "moved", proc.stdout + proc.stderr)
        self.assertFalse((self.agents / "tester.md").exists())
        self.assertFalse((self.agents / "other.md").exists())

    def run_in_folder(self, env):
        """An older agent's watcher, running in its folder as an older
        `start` left it."""
        proc = subprocess.Popen([BASH, str(self.watch), "run", str(self.folder)], env=env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: proc.returncode is None and proc.kill())
        # Reaped as soon as it ends, as a shell would: a zombie still looks alive.
        threading.Thread(target=proc.wait, daemon=True).start()
        self.assertTrue(self.wait_for(lambda: "mode=" in self.run_mode()), self.run_mode())
        return proc

    def running_in_folder(self, env):
        return json.loads(self.run_watch(env, "status", "--json", str(self.folder)).stdout)["running"]

    @posix_only
    def test_migrate_stops_a_running_older_agent_moves_it_and_starts_it_again(self):
        env = self.desktop_env()
        proc = self.run_in_folder(env)
        self.addCleanup(lambda: self.run_watch(env, "stop", str(self.folder)))
        out = self.run_watch(env, "migrate", "--json", str(self.folder))
        result = json.loads(out.stdout)
        self.assertEqual(result["result"], "moved", out.stdout + out.stderr)
        self.assertTrue(self.wait_for(lambda: proc.returncode is not None))
        home = self.home()
        self.state = home / ".filament-watch"
        self.assertTrue(self.wait_for(lambda: "mode=token" in self.run_mode()), self.run_mode())
        status = json.loads(self.run_watch(env, "status", "--json", str(self.folder)).stdout)
        self.assertEqual(norm(status["home"]), norm(home))
        self.assertTrue(status["running"])
        # It took its token along for a later start from a terminal.
        self.assertEqual((self.state / "token").read_text().strip(), "fmcp_testtoken")

    @posix_only
    def test_migrate_leaves_a_running_agent_it_cannot_start_again_as_it_ran(self):
        env = self.desktop_env()
        proc = self.run_in_folder(env)
        terminal = {k: v for k, v in env.items() if k not in ("FILAMENT_AGENT_TOKEN", "FILAMENT_SERVER_URL")}
        out = json.loads(self.run_watch(terminal, "migrate", "--json", str(self.folder)).stdout)
        self.assertEqual(out["result"], "running")
        self.assertTrue(self.running_in_folder(terminal))
        self.assertTrue((self.agents / "tester.md").exists())
        self.assertEqual(list(self.agents.glob("*/filament-agent.md")), [])

    @posix_only
    def test_migrate_leaves_a_busy_agent_for_its_next_start(self):
        env = self.desktop_env()
        proc = self.run_in_folder(env)
        # A session still running: its wrapper's pid is alive, with no result.
        (self.state / "runs/abc.spid").write_text(f"{os.getpid()}\n")
        (self.state / "runs/abc.started").write_text(f"{int(time.time())}\n")
        out = json.loads(self.run_watch(env, "migrate", "--json", str(self.folder)).stdout)
        self.assertEqual(out["result"], "busy")
        self.assertTrue(self.running_in_folder(env))
        self.assertTrue((self.agents / "tester.md").exists())


@unittest.skipUnless(shutil.which("jq"), "needs jq")
class PiTests(unittest.TestCase):
    """For Pi, the watcher keeps one `pi --mode rpc` running on the folder's
    own Pi agent directory; Filament's Pi package does the rest."""

    def setUp(self):
        # On Windows a process that just stopped can hold its folder a moment longer.
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=WINDOWS)
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.fake_dir = base / "fake"
        self.fake_dir.mkdir()
        self.folder = base / "Filament Agents" / "My Pi Agent"
        (self.folder / ".pi-agent").mkdir(parents=True)
        self.watch = self.folder / "filament-watch"
        shutil.copy(SCRIPT, self.watch)
        pi = base / "pi"
        pi.write_text(FAKE_PI, newline="\n")
        pi.chmod(0o755)
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(base),
            "FILAMENT_AGENTS_DIR": str(base / "agents"),
            "FILAMENT_WATCH_PI": str(pi),
            "FILAMENT_WATCH_PI_RESTART_S": "1",
            "FAKE_DIR": str(self.fake_dir),
            "FILAMENT_WATCH_LAUNCHCTL": "false",
            **windows_env(base),
        }

    def begin(self, *args, env=None, foreground=False):
        """Runs the watcher as the desktop app does: `start` on macOS and
        Linux, `run` on Windows, where the app keeps it as its child. It is
        stopped when the test ends."""
        env = env or self.env
        stop = lambda: subprocess.run([BASH, str(self.watch), "stop", *args], env=env,
                                      capture_output=True, text=True, timeout=30 * SLOW)
        if WINDOWS or foreground:
            # Its log is its stderr, which the app writes to the state folder.
            state = Path(args[0] if args else self.folder) / ".filament-watch"
            state.mkdir(parents=True, exist_ok=True)
            with open(state / "log", "ab") as log:
                proc = subprocess.Popen([BASH, str(self.watch), "run", *args], env=env, stdin=subprocess.DEVNULL,
                                        stdout=subprocess.DEVNULL, stderr=log)
            if WINDOWS:
                self.addCleanup(lambda: (stop(), end_tree(proc)))
            else:
                def stop_foreground():
                    proc.terminate()
                    try:
                        proc.wait(timeout=10)
                    finally:
                        end_tree(proc)

                self.addCleanup(stop_foreground)
            return
        proc = subprocess.run([BASH, str(self.watch), "start", *args], env=env,
                              capture_output=True, text=True, timeout=30 * SLOW)
        self.addCleanup(stop)
        self.assertIn("started", proc.stdout, proc.stderr)

    def watch_cmd(self, command, env=None):
        return subprocess.run([BASH, str(self.watch), command], env=env or self.env,
                              capture_output=True, text=True, timeout=30 * SLOW)

    def started(self):
        path = self.fake_dir / "pi.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def wait_for(self, check, seconds=10):
        deadline = time.time() + seconds * SLOW
        while time.time() < deadline:
            if check():
                return True
            time.sleep(0.1)
        return False

    def test_pi_warns_instead_of_giving_everyone_the_principal_permission(self):
        (self.folder / "filament-watch.conf").write_text("engine=pi\nprincipal_permission=danger-full-access\n")
        self.begin(foreground=True)
        self.assertTrue(self.wait_for(lambda: self.started()))
        self.assertEqual(self.started()[0]["args"], ["--mode", "rpc"])
        self.assertIn("Pi ignores principal_permission", (self.folder / ".filament-watch/log").read_text())

    def test_it_runs_pi_on_the_folders_agent_directory(self):
        self.begin()
        self.assertTrue(self.wait_for(lambda: self.started()))
        run = self.started()[0]
        self.assertEqual(run["args"], ["--mode", "rpc"])
        self.assertEqual(norm(run["agent_dir"]), norm(self.folder / ".pi-agent"))
        self.assertEqual(norm(run["cwd"]), norm(self.folder))
        log = (self.folder / ".filament-watch/log").read_text()
        self.assertIn("watching my-pi-agent", log)
        # Its stdin stays open while the watcher runs.
        time.sleep(1)
        self.assertFalse((self.fake_dir / "pi-eof").exists())
        self.assertEqual(len(self.started()), 1)

    def test_its_pi_knows_it_is_the_watchers_and_others_can_see_it(self):
        self.begin()
        self.assertTrue(self.wait_for(lambda: self.started()))
        run = self.started()[0]
        self.assertRegex(run["listener_id"], r"^fw:[A-Za-z0-9._:@/-]+:my-pi-agent$")
        marker = self.folder / ".pi-agent/filament-watch.json"
        self.assertEqual(run["marker"]["listener_id"], run["listener_id"])
        self.assertEqual(json.loads(marker.read_text())["pid"], run["marker"]["pid"])
        self.watch_cmd("stop")
        self.assertTrue(self.wait_for(lambda: not marker.exists()))

    @posix_only
    def test_a_manual_pi_agent_runs_from_its_home(self):
        # What the Pi guide sets up: a home that is its own folder, with Pi's
        # agent directory in it.
        home = Path(self.env["FILAMENT_AGENTS_DIR"]) / "p1q2r3s4"
        (home / ".pi-agent").mkdir(parents=True)
        (home / "filament-agent.md").write_text(
            f"---\nid: p1q2r3s4\nserver: filament\nengine: pi\ndir: {home}\n---\n# Pi agent\n")
        (home / "filament-watch.conf").write_text(f"engine=pi\nagent=p1q2r3s4\nserver=filament\ndir={home}\n")
        canonical = Path(self.env["HOME"]) / ".filament/bin/filament-watch"
        fetched = self.fake_dir.parent / "filament-watch-p1q2r3s4"
        shutil.copy(SCRIPT, fetched)
        run = lambda *args: subprocess.run([BASH, str(canonical if canonical.exists() else fetched), *args],
                                           env=self.env, capture_output=True, text=True, timeout=30 * SLOW)
        proc = run("start", str(home))
        self.addCleanup(lambda: run("stop", str(home)))
        self.assertIn("filament-watch for p1q2r3s4 started", proc.stdout, proc.stderr)
        self.assertTrue(canonical.exists())
        self.assertTrue(self.wait_for(lambda: self.started()))
        started = self.started()[0]
        self.assertEqual(norm(started["agent_dir"]), norm(home / ".pi-agent"))
        self.assertEqual(norm(started["cwd"]), norm(home))
        self.assertRegex(started["listener_id"], r":p1q2r3s4$")
        self.assertIn("already runs", run("start", str(home)).stdout)
        self.assertFalse((home / ".pi-agent/.filament-watch").exists())
        self.assertTrue((home / ".filament-watch/lock").exists())

    def test_a_pi_agents_folder_gets_a_project_pi_that_makes_pi_there_the_agent(self):
        home = Path(self.env["FILAMENT_AGENTS_DIR"]) / "p1q2r3s4"
        (home / ".pi-agent").mkdir(parents=True)
        (home / "filament-agent.md").write_text(
            f"---\nid: p1q2r3s4\nserver: filament\nengine: pi\ndir: {home}\n---\n# Pi agent\n")
        (home / "filament-watch.conf").write_text(f"engine=pi\nagent=p1q2r3s4\nserver=filament\ndir={home}\n")
        # The desktop app's form: the token as the server's header, and the package installed.
        (home / ".pi-agent/mcp.json").write_text(json.dumps({"mcpServers": {"filament": {
            "url": "https://staging.example/mcp/agents", "headers": {"Authorization": "Bearer fmcp_pi"}}}}))
        (home / ".pi-agent/settings.json").write_text(json.dumps({"packages": ["git:github.com/filament-dm/filament-pi"]}))
        proj = home / ".pi"
        proj.mkdir()
        (proj / "settings.json").write_text(json.dumps({"packages": ["npm:other"], "theme": "dark"}))
        self.begin(str(home))
        self.assertTrue(self.wait_for(lambda: self.started()))
        mcp = json.loads((proj / "mcp.json").read_text())
        self.assertEqual(mcp["mcpServers"]["filament"]["url"], "https://staging.example/mcp/agents")
        self.assertEqual(mcp["mcpServers"]["filament"]["headers"], {"Authorization": "Bearer fmcp_pi"})
        if not WINDOWS:  # Windows files have no mode bits
            self.assertEqual((proj / "mcp.json").stat().st_mode & 0o777, 0o600)
        self.assertEqual((proj / ".gitignore").read_text(), "mcp.json\n")
        settings = json.loads((proj / "settings.json").read_text())
        self.assertEqual(settings["theme"], "dark")
        self.assertEqual(sorted(settings["packages"]), ["git:github.com/filament-dm/filament-pi", "npm:other"])
        self.assertIn(norm(home / "filament-agent.md"), norm((proj / "APPEND_SYSTEM.md").read_text()))
        self.assertIn("Never call `poll_work`", (proj / "APPEND_SYSTEM.md").read_text())

    def test_a_pi_signed_in_by_oauth_gives_its_folder_that_token_over_a_saved_header(self):
        home = Path(self.env["FILAMENT_AGENTS_DIR"]) / "p1q2r3s4"
        (home / ".pi-agent").mkdir(parents=True)
        (home / "filament-agent.md").write_text(
            f"---\nid: p1q2r3s4\nserver: filament\nengine: pi\ndir: {home}\n---\n# Pi agent\n")
        (home / "filament-watch.conf").write_text(f"engine=pi\nagent=p1q2r3s4\nserver=filament\ndir={home}\n")
        url = "https://api.filament.dm/mcp/agents"
        (home / ".pi-agent/mcp.json").write_text(json.dumps({"mcpServers": {"filament": {
            "url": url, "headers": {"Authorization": "Bearer fmcp_old"},
        }}}))
        (home / ".pi-agent/mcp-auth.json").write_text(json.dumps({f"mcp__filament|{url}": {"tokens": {"access_token": "fmcp_oauth"}}}))
        (home / ".pi/APPEND_SYSTEM.md").parent.mkdir()
        (home / ".pi/APPEND_SYSTEM.md").write_text("mine\n")
        self.begin(str(home))
        self.assertTrue(self.wait_for(lambda: self.started()))
        mcp = json.loads((home / ".pi/mcp.json").read_text())
        self.assertEqual(mcp["mcpServers"]["filament"]["headers"], {"Authorization": "Bearer fmcp_oauth"})
        self.assertEqual((home / ".pi/APPEND_SYSTEM.md").read_text(), "mine\n")

    def test_stop_stops_pi(self):
        self.begin()
        self.assertTrue(self.wait_for(lambda: self.started()))
        pid = self.started()[0]["pid"]
        self.assertIn("stopped", self.watch_cmd("stop").stdout)

        self.assertTrue(self.wait_for(lambda: not alive(pid)))

    def test_a_refused_pi_agent_stops_the_watcher(self):
        proc = subprocess.run([BASH, str(self.watch), "run"], env={**self.env, "FAKE_PI_REFUSED": "1"},
                              capture_output=True, text=True, timeout=30 * SLOW)
        self.assertIn("refused", proc.stderr)
        self.assertEqual(proc.returncode, 3)
        self.assertEqual(len(self.started()), 1)
        self.assertFalse((self.folder / ".filament-watch/lock").exists())
        # Started again, it stops before starting Pi.
        again = subprocess.run([BASH, str(self.watch), "run"], env=self.env,
                               capture_output=True, text=True, timeout=30 * SLOW)
        self.assertIn("refused", again.stderr)
        self.assertEqual(len(self.started()), 1)

    def test_a_new_pi_credential_can_start_after_a_refused_one(self):
        state = self.folder / ".filament-watch"
        state.mkdir()
        (state / "refused").write_text("2026-12-12T00:00:00Z\n")
        pi_dir = self.folder / ".pi-agent"
        pause = pi_dir / "filament/paused.json"
        pause.parent.mkdir()
        url = "https://api.filament.dm/mcp/agents"
        pause.write_text(json.dumps({
            "reason": "credential rejected", "at": 1, "endpoint": url,
            "fingerprint": hashlib.sha256(b"fmcp_old").hexdigest()[:16],
        }))
        (pi_dir / "mcp-auth.json").write_text(json.dumps({
            f"mcp__filament|{url}": {"tokens": {"access_token": "fmcp_new"}},
        }))
        self.begin(foreground=True)
        self.assertTrue(self.wait_for(lambda: self.started()))
        self.assertTrue(self.wait_for(lambda: not (state / "refused").exists()))

    def test_pi_exit_after_refusal_does_not_restart_pi(self):
        proc = run([BASH, str(self.watch), "run"], env={
            **self.env, "FAKE_PI_REFUSED": "1", "FAKE_PI_EXIT": "1",
        }, text=True, timeout=12 * SLOW)
        self.assertEqual(proc.returncode, 3, proc.stderr)
        self.assertEqual(len(self.started()), 1)
        self.assertNotIn("starting it again", proc.stderr)

    def test_pi_starts_again_and_continues_its_session(self):
        sessions = self.folder / ".pi-agent/sessions/--x--"
        sessions.mkdir(parents=True)
        (sessions / "s.jsonl").write_text("{}\n")
        self.begin(env={**self.env, "FAKE_PI_EXIT": "1"})
        self.assertTrue(self.wait_for(lambda: len(self.started()) >= 2))
        self.assertEqual(self.started()[1]["args"], ["--mode", "rpc", "--continue"])


    def desktop_pi(self):
        """The desktop app's Pi agent from before homes: setup's name file
        and the app's settings in its folder, and no agent file."""
        (self.folder / ".filament-agent-name").write_text("My Pi Agent\n")
        (self.folder / "filament-watch.conf").write_text("engine=pi\nagent=my-pi-agent\n")

    def pi_home(self):
        (home,) = [p.parent for p in Path(self.env["FILAMENT_AGENTS_DIR"]).glob("*/filament-agent.md")]
        return home

    @posix_only
    def test_the_desktop_apps_older_pi_agent_moves_into_a_home_on_start(self):
        self.desktop_pi()
        state = self.folder / ".filament-watch"
        state.mkdir()
        (state / "keep").write_text("x")
        self.begin()
        self.assertTrue(self.wait_for(lambda: self.started()))
        home = self.pi_home()
        self.assertRegex(home.name, r"^[a-z0-9]{8}$")
        self.assertEqual(norm((home / "filament-agent.md").read_text()),
                         norm(f"---\nid: {home.name}\nserver: filament\nengine: pi\ndir: {self.folder}\n---\n# My Pi Agent\n"))
        conf = (home / "filament-watch.conf").read_text()
        for line in (f"agent={home.name}", "server=filament", "engine=pi", f"dir={self.folder}"):
            self.assertIn(norm(line + "\n"), norm(conf))
        self.assertFalse((self.folder / "filament-watch.conf").exists())
        self.assertEqual((home / ".filament-watch/keep").read_text(), "x")
        self.assertFalse(state.exists())
        # Its Pi still runs on the folder's own agent directory, in the folder.
        self.assertTrue(self.wait_for(lambda: self.started()))
        run = self.started()[0]
        self.assertEqual(norm(run["agent_dir"]), norm(self.folder / ".pi-agent"))
        self.assertEqual(norm(run["cwd"]), norm(self.folder))
        self.assertRegex(run["listener_id"], f":{home.name}$")
        self.assertIn(norm(home / "filament-agent.md"), norm((self.folder / ".pi/APPEND_SYSTEM.md").read_text()))

    @posix_only
    def test_migrate_moves_the_desktop_apps_older_pi_agent(self):
        self.desktop_pi()
        proc = subprocess.run([BASH, str(self.watch), "migrate", "--json"], env=self.env,
                              capture_output=True, text=True, timeout=30 * SLOW)
        out = json.loads(proc.stdout)
        self.assertEqual(out["result"], "moved", proc.stdout + proc.stderr)
        self.assertEqual(norm(out["home"]), norm(self.pi_home()))
        self.assertEqual(self.started(), [])
        self.assertTrue((self.folder / ".pi-agent").is_dir())

    @posix_only
    def test_a_pi_folder_setup_didnt_make_stays_as_it_is(self):
        out = json.loads(subprocess.run([BASH, str(self.watch), "migrate", "--json"], env=self.env,
                                        capture_output=True, text=True, timeout=30 * SLOW).stdout)
        self.assertEqual(out["result"], "nothing")
        self.assertEqual(list(Path(self.env["FILAMENT_AGENTS_DIR"]).glob("*/filament-agent.md")), [])


if __name__ == "__main__":
    unittest.main()
