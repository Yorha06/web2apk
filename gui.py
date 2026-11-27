#!/usr/bin/env python3
"""Website-to-APK GUI — native Windows build backend based on Python and Gradle.

Run on Windows: start-gui.bat
The browser then opens automatically at http://127.0.0.1:8765
"""
import base64
import json
import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

ROOT = os.path.dirname(os.path.abspath(__file__))
OUTPUT = os.path.join(ROOT, "output")
os.makedirs(OUTPUT, exist_ok=True)
PROJECTS = os.path.join(OUTPUT, "projects")
TOKEN = secrets.token_urlsafe(24)
ID_RE = re.compile(r"^[a-z][a-z0-9_]*$")

BOOLS = [
    "requireDoubleBackToExit", "allowSubdomains", "enableExternalLinks",
    "openExternalLinksInBrowser", "confirmOpenInBrowser", "allowOpenMobileApp",
    "confirmOpenExternalApp", "pullToRefresh", "edgeToEdge", "forceDarkTheme",
    "forceLandscapeMode", "geolocationEnabled", "cameraEnabled", "microphoneEnabled",
    "customDnsEnabled", "JSEnabled", "JSCanOpenWindowsAutomatically", "DomStorageEnabled",
    "MediaPlaybackRequiresUserGesture", "allowMixedContent", "allowSslErrors",
    "blockLocalhostRequests", "adBlockEnabled", "trustUserCA", "showDetailsOnErrorScreen", "DebugWebView",
]
TEXTS = ["versionName", "userAgent", "deeplink", "internalHosts", "customDns", "cookies", "basicAuth"]
MULTILINE = ["customBlockedUrls", "customHideHtml"]
MAX_BLOCK_RULE_CHARS = 200_000


class Job:
    def __init__(self):
        self.lock = threading.Lock()
        self.proc = None
        self.log = ""
        self.running = False
        self.ok = None
        self.apk = None
        self.title = ""

    def append(self, s):
        with self.lock:
            self.log += s


job = Job()


IS_WIN = os.name == "nt"


def strip_ansi(s):
    return re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", s)


def run_steps(title, steps, apk_id=None):
    """Run the native Python backend; does not call shell/Bash/WSL."""
    def worker():
        ok = True
        for argv in steps:
            job.append(f"\n[BUILD] {' '.join(argv)}\n")
            try:
                if argv[0] == "keygen":
                    job.append("[INFO] The keystore is created automatically by the backend during the build.\n")
                    continue
                command = [sys.executable, os.path.join(ROOT, "native_build.py")]
                if argv[0] == "build": command.append(os.path.join(ROOT, argv[1]))
                elif argv[0] == "clean": command.append("clean")
                else: raise RuntimeError(f"Unknown command: {argv[0]}")
                p = subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
                job.proc = p
                for line in p.stdout:
                    job.append(line)
                p.wait()
                if p.returncode != 0:
                    ok = False
                    break
            except Exception as e:
                job.append(f"\n[GUI] Error: {e}\n")
                ok = False
                break
        apk = apk_id + ".apk" if ok and apk_id and os.path.isfile(os.path.join(OUTPUT, apk_id + ".apk")) else None
        with job.lock:
            job.ok, job.apk, job.running, job.proc = ok, apk, False, None
        job.append("\n✔ DONE\n" if ok else "\n✘ FAILED / CANCELLED\n")
    with job.lock:
        if job.running: return False
        job.running, job.ok, job.apk, job.log, job.title = True, None, None, "", title
    threading.Thread(target=worker, daemon=True).start()
    return True

def clean_line(v, field):
    v = str(v if v is not None else "")
    if "\n" in v or "\r" in v:
        raise ValueError(f"'{field}' must not contain line breaks")
    return v.strip()


def write_project(form):
    pid = clean_line(form.get("id"), "id")
    if not ID_RE.match(pid):
        raise ValueError("App ID: lowercase letters, digits and underscores only; it must start with a letter")
    name = clean_line(form.get("name"), "name")
    url = clean_line(form.get("mainURL"), "mainURL")
    if not name:
        raise ValueError("App name is required")
    if not re.match(r"^https?://\S+$", url):
        raise ValueError("URL must start with http:// or https://")
    from urllib.parse import urlsplit
    parsed_url = urlsplit(url)
    if not parsed_url.hostname: raise ValueError("URL does not have a valid hostname")
    try:
        vcode = int(form.get("versionCode") or 1)
        if vcode < 1: raise ValueError("versionCode must be at least 1")
    except ValueError:
        raise ValueError("versionCode must be a number") from None
    cache = form.get("cacheMode", "default")
    if cache not in ("default", "no_cache", "aggressive"):
        raise ValueError("Invalid cacheMode")

    pdir = os.path.join(PROJECTS, pid)
    os.makedirs(pdir, exist_ok=True)
    quote = lambda value: json.dumps(str(value), ensure_ascii=False)
    lines = [f"id = {pid}", f'name = {quote(name)}', f'mainURL = {quote(url)}',
             f"versionCode = {vcode}", f"cacheMode = {cache}"]

    # icon
    icon_b64 = form.get("iconData")
    icon_path = os.path.join(pdir, "icon.png")
    if icon_b64:
        raw = base64.b64decode(icon_b64.split(",", 1)[-1], validate=True)
        if not raw.startswith(b"\x89PNG"):
            raise ValueError("The icon must be a PNG image")
        with open(icon_path, "wb") as f:
            f.write(raw)
    elif form.get("removeIcon") and os.path.isfile(icon_path):
        os.remove(icon_path)
    if os.path.isfile(icon_path):
        lines.append("icon = icon.png")

    for k in TEXTS:
        v = clean_line(form.get(k), k)
        if k == "customDns" and v and not re.fullmatch(r"(?:https|tls)://[^\s\"'\\]+|[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?", v):
            raise ValueError("DNS server must be a preset (system/cloudflare/google/quad9/adguard), a hostname such as dns.google, an https:// DoH address, or tls://host (DoT)")
        if v:
            lines.append(f'{k} = {quote(v)}')
    # URL rules are newline-delimited; HTML snippets are intentionally multiline.
    for k in MULTILINE:
        v = str(form.get(k) or "")
        if len(v) > MAX_BLOCK_RULE_CHARS:
            raise ValueError(f"'{k}' is too long (maximum {MAX_BLOCK_RULE_CHARS} characters)")
        if "\x00" in v:
            raise ValueError(f"'{k}' contains an invalid NUL character")
        lines.append(f'{k} = {quote(v)}')
    for line_no, raw_rule in enumerate(str(form.get("customBlockedUrls") or "").splitlines(), 1):
        rule = raw_rule.strip()
        if not rule or rule.startswith("!"):
            continue
        # uBlock-style filters (||host^, @@..., ##selector, /regex/, $options) are checked by the
        # native engine; "# comment" lines are comments; only the plain rules are validated here.
        if rule.startswith(("##", "#@#", "#?#")) or "##" in rule or "#@#" in rule or "#?#" in rule:
            continue
        if rule.startswith("#"):
            continue
        if rule.startswith(("|", "@@")) or (len(rule) > 2 and rule.startswith("/") and rule.endswith("/")) or "^" in rule or "$" in rule:
            continue
        if any(ch.isspace() for ch in rule):
            raise ValueError(f"URL rule on line {line_no} must not contain spaces")
        scheme_like = re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", rule)
        host_with_port = re.match(r"^[A-Za-z0-9.-]+:\d+(?:/|$)", rule)
        if scheme_like and not rule.lower().startswith(("http://", "https://")) and not host_with_port:
            raise ValueError(f"URL rule on line {line_no}: only http/https URLs are supported")
        candidate = ("https:" + rule) if rule.startswith("//") else (rule if "://" in rule else "https://" + rule)
        parsed_rule = urlsplit(candidate)
        if parsed_rule.scheme.lower() not in ("http", "https") or not parsed_rule.hostname:
            raise ValueError(f"URL rule on line {line_no} is invalid: {raw_rule}")
        if parsed_rule.username or parsed_rule.password:
            raise ValueError(f"URL rule on line {line_no} must not contain a username/password")
    for k in BOOLS:
        lines.append(f"{k} = {'true' if form.get(k) else 'false'}")

    # userscripts
    sdir = os.path.join(pdir, "scripts")
    shutil.rmtree(sdir, ignore_errors=True)
    scripts = form.get("scripts") or []
    if scripts:
        os.makedirs(sdir)
        for s in scripts:
            n = os.path.basename(str(s.get("name", "script.js")))
            if not n.endswith(".js"):
                n += ".js"
            with open(os.path.join(sdir, n), "w", encoding="utf-8") as f:
                f.write(s.get("content", ""))
        lines.append("scripts = scripts/*.js")

    with open(os.path.join(pdir, "webapk.conf"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    saved = {k: v for k, v in form.items() if k != "iconData"}
    saved["hasIcon"] = os.path.isfile(icon_path)
    with open(os.path.join(pdir, "project.json"), "w", encoding="utf-8") as f:
        json.dump(saved, f, ensure_ascii=False, indent=1)
    return pid


def doctor():
    try:
        java_path = shutil.which("java")
        if os.environ.get("JAVA_HOME"):
            candidate = os.path.join(os.environ["JAVA_HOME"], "bin", "java.exe")
            if os.path.isfile(candidate): java_path = candidate
        auto_java = os.path.join(OUTPUT, "toolchain", "jdk", "bin", "java.exe")
        if not java_path and os.path.isfile(auto_java): java_path = auto_java
        java = False
        if java_path:
            probe = subprocess.run([java_path, "-version"], capture_output=True, text=True, timeout=5)
            match = re.search(r'version "?(\d+)', probe.stderr + probe.stdout)
            java = bool(match and int(match.group(1)) >= 17)
        sdk_paths = [os.environ.get("ANDROID_HOME"), os.environ.get("ANDROID_SDK_ROOT"), os.path.join(OUTPUT, "toolchain", "android-sdk")]
        sdk = any(p and os.path.isdir(os.path.join(p, "platforms", "android-36")) and os.path.isdir(os.path.join(p, "build-tools", "35.0.0")) for p in sdk_paths)
        return {"java": java, "sdk": sdk, "keystore": os.path.isfile(os.path.join(OUTPUT, "build-workspace", "my-release-key.jks")), "adb": shutil.which("adb") is not None}
    except Exception as exc:
        return {"java": False, "sdk": False, "keystore": False, "adb": False, "error": str(exc)}

def _rm_readonly(func, path, _exc):
    """rmtree helper: Windows refuses to delete read-only files, so clear the flag and retry."""
    os.chmod(path, stat.S_IWRITE)
    func(path)


def delete_project(pid):
    """Delete a saved project folder (and its built APK). Raises FileNotFoundError if missing."""
    if not ID_RE.match(pid):
        raise ValueError("Invalid project ID")
    base = os.path.realpath(PROJECTS)
    pdir = os.path.realpath(os.path.join(PROJECTS, pid))
    # Never touch anything outside output/projects/<id>.
    if os.path.dirname(pdir) != base:
        raise ValueError("Invalid project path")
    if not os.path.isdir(pdir):
        raise FileNotFoundError("Project not found")
    shutil.rmtree(pdir, onerror=_rm_readonly)
    apk = os.path.join(OUTPUT, pid + ".apk")
    if os.path.isfile(apk):
        os.remove(apk)


def list_projects():
    out = []
    if os.path.isdir(PROJECTS):
        for d in sorted(os.listdir(PROJECTS)):
            pj = os.path.join(PROJECTS, d, "project.json")
            if os.path.isfile(pj):
                try:
                    with open(pj, encoding="utf-8") as f:
                        j = json.load(f)
                    out.append({"id": d, "name": j.get("name", d),
                                "apk": os.path.isfile(os.path.join(OUTPUT, d + ".apk"))})
                except (OSError, ValueError):
                    pass
    return out


class H(BaseHTTPRequestHandler):
    server_version = "w2a-gui"

    def log_message(self, *a):
        pass

    def _ok_host(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost")

    def _send(self, code, body, ctype="application/json", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False)
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if "text" in ctype or "json" in ctype else ""))
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _authed(self, q=None):
        t = self.headers.get("X-Token") or (q or {}).get("t", [""])[0]
        return self._ok_host() and secrets.compare_digest(t, TOKEN)

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if not self._ok_host():
            return self._send(403, {"error": "host"})
        if u.path == "/":
            return self._send(200, PAGE.replace("__TOKEN__", TOKEN), "text/html")
        if not self._authed(q):
            return self._send(403, {"error": "token"})
        if u.path == "/api/status":
            return self._send(200, {"doctor": doctor(), "projects": list_projects(),
                                    "running": job.running})
        if u.path == "/api/project":
            pid = q.get("id", [""])[0]
            if not ID_RE.match(pid):
                return self._send(400, {"error": "id"})
            try:
                with open(os.path.join(PROJECTS, pid, "project.json"), encoding="utf-8") as f:
                    return self._send(200, json.load(f))
            except OSError:
                return self._send(404, {"error": "not found"})
        if u.path == "/api/log":
            start = int(q.get("from", ["0"])[0] or 0)
            with job.lock:
                return self._send(200, {"text": job.log[start:], "next": len(job.log),
                                        "running": job.running, "ok": job.ok,
                                        "apk": job.apk, "title": job.title})
        if u.path.startswith("/download/"):
            name = os.path.basename(u.path)
            if not name.endswith(".apk") or not ID_RE.match(name[:-4]):
                return self._send(400, {"error": "name"})
            p = os.path.join(OUTPUT, name)
            if not os.path.isfile(p):
                return self._send(404, {"error": "not built yet"})
            with open(p, "rb") as f:
                data = f.read()
            return self._send(200, data, "application/vnd.android.package-archive",
                              {"Content-Disposition": f'attachment; filename="{name}"'})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._authed():
            return self._send(403, {"error": "token"})
        n = int(self.headers.get("Content-Length") or 0)
        if n > 30_000_000:
            return self._send(413, {"error": "too large"})
        try:
            data = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return self._send(400, {"error": "invalid JSON"})
        path = urlparse(self.path).path
        if path == "/api/project/save":
            if job.running:
                return self._send(409, {"error": "Settings cannot be changed while a build is running"})
            try:
                pid = write_project(data)
            except Exception as e:
                return self._send(400, {"error": str(e) or e.__class__.__name__})
            return self._send(200, {"saved": True, "id": pid})
        if path == "/api/project/delete":
            if job.running:
                return self._send(409, {"error": "Projects cannot be deleted while a build is running"})
            pid = str(data.get("id") or "")
            try:
                delete_project(pid)
            except FileNotFoundError as e:
                return self._send(404, {"error": str(e)})
            except Exception as e:
                return self._send(400, {"error": str(e) or e.__class__.__name__})
            return self._send(200, {"deleted": True, "id": pid})
        if path == "/api/build":
            if job.running:
                return self._send(409, {"error": "A process is still running"})
            try:
                pid = write_project(data)
            except Exception as e:
                return self._send(400, {"error": str(e) or e.__class__.__name__})
            steps = [["build", os.path.join(PROJECTS, pid, "webapk.conf")]]
            run_steps(f"Build {pid}", steps, pid)
            return self._send(200, {"started": True})
        if path == "/api/clean":
            if not run_steps("Clean", [["clean"]]):
                return self._send(409, {"error": "A process is still running"})
            return self._send(200, {"started": True})
        if path == "/api/cancel":
            p = job.proc
            if p and p.poll() is None:
                try:
                    if IS_WIN:
                        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
                    else:
                        os.killpg(os.getpgid(p.pid), signal.SIGTERM)
                except OSError:
                    pass
            return self._send(200, {"ok": True})
        self._send(404, {"error": "not found"})


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Website to APK</title>
<link rel="icon" type="image/svg+xml" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='%232563eb'%3E%3Crect width='24' height='24' rx='6' fill='%232563eb'/%3E%3Cpath d='M4 8h16v12H4z' fill='white'/%3E%3C/svg%3E"><link rel="shortcut icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='%232563eb'%3E%3Crect width='24' height='24' rx='6' fill='%232563eb'/%3E%3Cpath d='M4 8h16v12H4z' fill='white'/%3E%3C/svg%3E">
<style>
:root{
  --bg:#f2f4f8;--card:#ffffff;--tx:#1f2937;--mu:#6b7280;--bd:#e5e7eb;--ac:#2563eb;--ac2:#1d4ed8;
  --ok:#16a34a;--er:#dc2626;--er2:#b91c1c;--lg:#0f172a;--shadow:0 1px 3px rgba(0,0,0,.08),0 1px 2px rgba(0,0,0,.06);
  --radius:14px;--sidebar:360px;--header:64px;
}
@media(prefers-color-scheme:dark){
  :root{--bg:#0b0f14;--card:#131a23;--tx:#e5e7eb;--mu:#9ca3af;--bd:#27303d;--ac:#3b82f6;--ac2:#60a5fa;--lg:#020617;--shadow:0 1px 3px rgba(0,0,0,.45),0 1px 2px rgba(0,0,0,.35)}
}
*{box-sizing:border-box}
html,body{
  margin:0;height:100%;overflow:hidden;
  background:var(--bg);color:var(--tx);
  font:15px/1.55 system-ui,-apple-system,Segoe UI,Roboto,Ubuntu,"Helvetica Neue",sans-serif;
}
/* ---- neat, thin scrollbars everywhere (no ugly default bars) ---- */
html{scrollbar-width:thin;scrollbar-color:var(--ac) var(--bd)}
::-webkit-scrollbar{width:10px;height:10px}
::-webkit-scrollbar-track{background:transparent}
::-webkit-scrollbar-thumb{
  background:var(--ac);border-radius:999px;border:3px solid transparent;background-clip:content-box
}
::-webkit-scrollbar-thumb:hover{background:var(--ac2)}
::-webkit-scrollbar-corner{background:transparent}
body::-webkit-scrollbar{display:none}

/* ---- header ---- */
header{
  position:sticky;top:0;z-index:20;height:var(--header);
  display:flex;align-items:center;gap:14px;padding:0 22px;
  border-bottom:1px solid var(--bd);background:var(--card);
  backdrop-filter:saturate(180%) blur(6px);-webkit-backdrop-filter:blur(6px);
}
header .logo{font-size:28px;line-height:1}
header h1{font-size:17px;margin:0;line-height:1.25}
header small{color:var(--mu);font-size:12.5px}
header .status{margin-left:auto;font-size:12px;color:var(--mu);white-space:nowrap}

/* ---- layout: full browser width, form left (60%) / sidebar right (40%) ---- */
main{
  display:flex;gap:16px;
  padding:20px;height:calc(100vh - var(--header));overflow:hidden;
}
.form-wrap{
  flex:0 0 calc(60% - 8px);min-height:0;overflow-y:auto;
  display:flex;flex-direction:column;gap:16px;
}
aside{
  flex:0 0 calc(40% - 8px);min-height:0;overflow-y:auto;
  display:flex;flex-direction:column;gap:16px;
}
@media(max-width:1060px){
  body{overflow-y:auto}
  main{flex-direction:column;gap:16px;padding:16px;height:auto;min-height:calc(100vh - var(--header));overflow:visible}
  .form-wrap{flex:none;width:100%;overflow:visible}
  aside{flex:none;width:100%;overflow:visible}
}

/* ---- cards ---- */
.card{
  background:var(--card);border:1px solid var(--bd);border-radius:var(--radius);
  padding:18px;box-shadow:var(--shadow);display:flex;flex-direction:column;
}
.card h2{
  font-size:13px;margin:0 0 14px;text-transform:uppercase;letter-spacing:.06em;color:var(--mu);
}
.card-h{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:14px}
.card-h h2{margin:0;display:flex;align-items:center;gap:8px}
.count{font-size:11px;font-weight:700;background:var(--bg);color:var(--mu);
  border:1px solid var(--bd);border-radius:999px;padding:0 8px}

/* ---- form controls ---- */
label{display:block;font-size:12.5px;font-weight:600;margin:9px 0 4px;color:var(--tx)}
input[type=text],input[type=number],input[type=url],select,textarea{
  width:100%;padding:9px 11px;border:1px solid var(--bd);border-radius:10px;
  background:var(--bg);color:var(--tx);font:inherit;
}
input[type=file]{
  width:100%;padding:9px 11px;border:1px solid var(--bd);border-radius:10px;
  background:var(--bg);color:var(--tx);font:inherit;cursor:pointer;
  appearance:none;-webkit-appearance:none;
}
input[type=file]::-webkit-file-upload-button{
  border:0;border-radius:8px;padding:8px 14px;margin-right:10px;
  background:var(--ac);color:#fff;font:inherit;font-weight:600;
  cursor:pointer;box-shadow:0 1px 3px rgba(0,0,0,.15);
}
input[type=file]::-webkit-file-upload-button:hover{
  background:var(--ac2);
}
input[type=file]::-moz-file-upload-button{
  border:0;border-radius:8px;padding:8px 14px;margin-right:10px;
  background:var(--ac);color:#fff;font:inherit;font-weight:600;
  cursor:pointer;box-shadow:0 1px 3px rgba(0,0,0,.15);
}
input[type=file]::-moz-file-upload-button:hover{
  background:var(--ac2);
}
textarea{min-height:120px;resize:vertical;font:12.5px/1.55 ui-monospace,SFMono-Regular,Consolas,monospace;tab-size:2}
input:focus,select:focus,textarea:focus,input[type=file]:focus{
  border-color:var(--ac);outline:3px solid rgba(37,99,235,.25);
}
.row{display:grid;grid-template-columns:1fr 1fr;gap:12px}
@media(max-width:560px){.row{grid-template-columns:1fr}}
.hint{font-size:12px;color:var(--mu);margin-top:5px;line-height:1.5}
.hint code{font-size:12px;padding:1px 5px;border-radius:4px;background:rgba(0,0,0,.04);color:inherit}
@media(prefers-color-scheme:dark){.hint code{background:rgba(255,255,255,.06)}}
.sw{display:flex;gap:10px;align-items:flex-start;padding:8px 0;border-top:1px solid var(--bd)}
.sw:first-of-type{border-top:0}
.sw input{margin-top:4px;width:17px;height:17px;flex:none;accent-color:var(--ac)}
.sw b{font-weight:600;font-size:14px}
.sw span{display:block;font-size:12px;color:var(--mu)}
details{border:1px solid var(--bd);border-radius:var(--radius);background:var(--bg);margin:14px 0 0}
summary{cursor:pointer;font-weight:600;padding:10px 12px;list-style:none;color:var(--tx)}
details[open] summary{border-bottom:1px solid var(--bd);border-radius:var(--radius) var(--radius) 0 0}

/* ---- buttons ---- */
button{font:inherit;border:0;border-radius:10px;padding:10px 16px;cursor:pointer;font-weight:600}
button:disabled{opacity:.55;cursor:not-allowed}
.pri{background:var(--ac);color:#fff;width:100%;font-size:16px;padding:13px}
.pri:hover:not(:disabled){background:var(--ac2)}
.sec{background:var(--bg);color:var(--tx);border:1px solid var(--bd)}
.sec:hover:not(:disabled){border-color:var(--ac)}
.btn-sm{padding:5px 11px;font-size:13px}
.btn-danger{background:var(--er);color:#fff;padding:6px 12px;font-size:13px}
.btn-danger:hover:not(:disabled){background:var(--er2)}
.btn-ghost{background:var(--card);border:1px solid var(--bd);color:var(--tx);padding:6px 12px;font-size:13px}

/* ---- icon picker ---- */
.drop{
  border:2px dashed var(--bd);border-radius:12px;padding:16px;text-align:center;color:var(--mu);
  cursor:pointer;display:flex;gap:12px;align-items:center;justify-content:center;background:rgba(0,0,0,.02)
}
.drop.over{border-color:var(--ac);color:var(--ac);background:rgba(37,99,235,.06)}
.drop img{width:56px;height:56px;border-radius:12px;object-fit:cover;background:var(--bg)}
.gal{display:flex;flex-wrap:wrap;gap:8px;margin:4px 0 10px}
.gal button{padding:0;width:52px;height:52px;border:2px solid transparent;border-radius:14px;background:none;cursor:pointer;line-height:0;transition:transform .12s}
.gal button:hover{transform:scale(1.06)}
.gal button.sel{border-color:var(--ac);box-shadow:0 0 0 2px var(--bg),0 0 0 4px var(--ac)}
.gal img{width:100%;height:100%;border-radius:12px}

/* ---- system check ---- */
.chk{display:flex;justify-content:space-between;padding:5px 0;font-size:14px}
.pill{font-size:11.5px;padding:1px 9px;border-radius:999px;font-weight:700}
.y{background:#dcfce7;color:#166534}.n{background:#fee2e2;color:#991b1b}.m{background:#fef3c7;color:#92400e}

/* ---- project list ---- */
.plist{display:flex;flex-direction:column;gap:6px;overflow-y:auto;padding:2px}
.proj{
  display:flex;align-items:center;gap:8px;padding:6px 8px 6px 12px;
  border:1px solid var(--bd);border-radius:11px;background:var(--bg);min-height:52px
}
.proj:hover{border-color:var(--ac)}
.proj.active{border-color:var(--ac);box-shadow:inset 3px 0 0 var(--ac);background:rgba(37,99,235,.04)}
.proj-main{flex:1;min-width:0;text-align:left;background:none;border:0;padding:4px 0;color:inherit;font-weight:400}
.proj-main b{display:block;font-size:14px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.proj-main small{display:block;font-size:12px;color:var(--mu);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.apk-link{
  font-size:12px;font-weight:600;color:var(--ac);text-decoration:none;padding:4px 9px;
  border-radius:7px;border:1px solid var(--bd);background:var(--card);white-space:nowrap
}
.apk-link:hover{border-color:var(--ac)}
.icon-btn{
  flex:none;width:32px;height:32px;padding:0;display:grid;place-items:center;
  background:none;color:var(--mu);border:1px solid transparent;border-radius:8px
}
.icon-btn:hover:not(:disabled){color:var(--er);border-color:var(--er);background:rgba(220,38,38,.08)}
.proj.confirm{border-color:var(--er);flex-wrap:wrap;padding:9px 11px}
.confirm-tx{flex:1 1 100%;font-size:13px;font-weight:600;color:var(--er);overflow-wrap:anywhere}
.acts{display:flex;gap:6px}
.empty{padding:14px 10px;text-align:center;color:var(--mu);font-size:13px;border:1px dashed var(--bd);border-radius:11px}

/* ---- build ---- */
#res{display:none;margin-top:12px;padding:14px;border-radius:11px;border:1px solid var(--ok);background:rgba(22,163,74,.06)}
#res a{
  display:inline-block;background:var(--ok);color:#fff;text-decoration:none;padding:9px 16px;
  border-radius:8px;font-weight:600;margin-top:8px
}
#err{color:var(--er);font-size:13px;margin-top:8px;white-space:pre-wrap}
pre#log{
  background:var(--lg);color:#d1d5db;border-radius:11px;padding:12px;height:210px;overflow:auto;
  font:12px/1.45 ui-monospace,Menlo,Consolas,monospace;white-space:pre-wrap;margin:10px 0 0
}
.save-state{font-size:12px;color:var(--mu);margin-top:8px;min-height:18px}
.save-state.ok{color:var(--ok)}.save-state.bad{color:var(--er)}
.bar{height:4px;border-radius:4px;background:var(--bd);overflow:hidden;margin-top:10px;display:none}
.bar i{display:block;height:100%;width:35%;background:var(--ac);animation:mv 1.1s infinite ease-in-out}
@keyframes mv{0%{margin-left:-35%}100%{margin-left:100%}}
</style></head><body>
<header>
 <div class="logo">📱</div>
 <div><h1>Website to APK</h1><small>Turn any website into an Android app</small></div>
 <span class="status" id="ui-state">Loading interface…</span>
</header>
<main>
<div class="form-wrap">
 <div class="card"><h2>1 · Basics</h2>
  <label>Website address (URL)</label><input type="text" id="mainURL" placeholder="https://example.com" autocomplete="off">
  <div class="row"><div><label>App name</label><input type="text" id="name" placeholder="My App"></div>
  <div><label>App ID</label><input type="text" id="id" placeholder="myapp"><div class="hint">Package: com.<b id="pk">…</b>.webtoapk</div></div></div>
  <label>App icon (optional)</label>
  <div class="hint" style="margin:0 0 6px">Pick a built-in icon:</div>
  <div class="gal" id="icongal"></div>
  <div class="hint" style="margin:0 0 6px">or upload your own PNG:</div>
  <div class="drop" id="drop"><img id="prev" hidden><span id="droptx">Click or drag a PNG file here</span></div>
  <input type="file" id="iconf" accept="image/png" hidden>
  <div class="hint"><a href="#" id="rmicon" hidden>Remove icon</a></div>
 </div>

 <div class="card"><h2>2 · Behavior</h2>
  <div id="g-nav"></div>
 </div>

 <div class="card"><h2>3 · Per-project blocking</h2>
  <label>Blocking filters (uBlock Origin syntax)</label>
  <textarea id="customBlockedUrls" spellcheck="false" placeholder="||chaseherbalpasty.com^&#10;example.com##.ad-banner&#10;@@||example.com/ok.js"></textarea>
  <div class="hint">One filter per line, same syntax as uBlock Origin. <b>Network:</b> <code>||example.com^</code> (domain + subdomains), <code>||example.com/ads/</code>, <code>@@||example.com/ok.js</code> (exception), <code>||cdn.com^$third-party</code>, <code>$script</code> <code>$image</code> <code>$subdocument</code> <code>$domain=a.com|~b.com</code>. <b>Cosmetic (hide elements):</b> <code>##.ad</code>, <code>example.com##div[data-ad]</code>, <code>#@#.ad</code> (exception), <code>##div:has-text(Sponsored)</code>, <code>##.x:upward(2)</code>. Legacy rules (<code>example.com</code> or URL + path) still work. <code>! comment</code> lines are ignored. Elements are only hidden by the filters you write; nothing is guessed.</div>
  <label style="margin-top:14px">HTML of elements to remove</label>
  <textarea id="customHideHtml" spellcheck="false" rows="9" placeholder="Paste the elements' outerHTML here, including multi-line HTML copied from Inspect Element."></textarea>
  <div class="hint">Paste one or more <code>outerHTML</code> blocks from Inspect Element (several elements at once is fine). <b>Re-applied automatically whenever the page URL changes</b> (page navigation, SPA/pushState, hashchange, back/forward) and on every DOM change: selectors are re-resolved on the page (id → <code>tag.class</code> → <code>.class</code> → <code>data-*</code>/<code>role</code> attributes), the first matching candidate is used, then every match is removed. You can also enter one CSS selector per line. The app turns them into <code>##selector:remove()</code> filters that <b>permanently remove</b> dynamic elements from the DOM even if the page redirects to a subdomain/mirror, and it also blocks the <code>script src</code>/<code>iframe src</code> URLs inside them at the request level.</div>
  <button class="sec" id="saveProject" style="width:100%;margin-top:12px">💾 Save project settings</button>
  <div id="save-state" class="save-state">Settings are saved automatically for valid projects.</div>
 </div>

 <div class="card"><h2>4 · Display &amp; permissions</h2>
  <div id="g-ui"></div>
 </div>

 <div class="card"><details><summary>⚙️ Advanced settings</summary>
  <div class="row"><div><label>Version name (versionName)</label><input type="text" id="versionName" value="1.0"></div>
  <div><label>Version code (increase with each release)</label><input type="number" id="versionCode" value="1" min="1"></div></div>
  <div class="row"><div><label>Cache mode</label><select id="cacheMode"><option value="default">default</option><option value="no_cache">no_cache (always online)</option><option value="aggressive">aggressive (offline-first)</option></select></div>
  <div><label>Deep link (domains)</label><input type="text" id="deeplink" placeholder="example.com www.example.com"></div></div>
  <label>Extra internal hosts (stay inside the app)</label><input type="text" id="internalHosts" placeholder="youtu.be accounts.google.com">
  <div class="hint">Links to these domains open inside the app instead of being handed to the browser or another app.</div>
  <div id="dnsBox" style="margin-top:12px">
  <label>Custom DNS server</label>
  <select id="dnsPreset">
   <option value="system">Phone default DNS (follows Private DNS / phone DNS)</option>
   <option value="cloudflare">Cloudflare (1.1.1.1)</option>
   <option value="google">Google (8.8.8.8)</option>
   <option value="quad9">Quad9 (9.9.9.9)</option>
   <option value="adguard">AdGuard (94.140.14.14)</option>
   <option value="__custom">Type manually…</option>
  </select>
  <input type="text" id="customDns" value="cloudflare" placeholder="dns.google / https://1.1.1.1/dns-query / tls://dns.google" style="margin-top:6px;display:none">
  </div>
  <label>Custom User-Agent</label><input type="text" id="userAgent">
  <div class="row"><div><label>Cookies</label><input type="text" id="cookies" placeholder="k1=v1; k2=v2"></div>
  <div><label>Basic Auth</label><input type="text" id="basicAuth" placeholder="user:password"></div></div>
  <label>Userscripts (.js, multiple allowed)</label><input type="file" id="scriptf" accept=".js" multiple>
  <div class="hint" id="scriptlist"></div>
  <div style="margin-top:12px" id="g-adv"></div>
 </details></div>
</div>

<aside>
 <div class="card">
  <div class="card-h"><h2>Projects <span class="count" id="pcount">0</span></h2><button class="sec btn-sm" id="newp" type="button">+ New</button></div>
  <div id="projs"><div class="empty">No saved projects yet.</div></div>
 </div>
 <div class="card"><h2>Build APK</h2>
  <button class="pri" id="go">🚀 Build APK</button>
  <button class="sec" id="cancel" style="width:100%;margin-top:8px;display:none">Cancel</button>
  <div id="err"></div>
  <div class="bar" id="bar"><i></i></div>
  <div id="res"><b>✅ APK ready!</b><br><span id="resinfo" class="hint"></span><br><a id="dl" href="#">⬇ Download APK</a></div>
  <pre id="log">The build log will appear here.</pre>
  <div class="hint">Native Windows backend. Have JDK 17+ and the Android SDK (platform android-36, build-tools 35.0.0) ready. No WSL, Bash or make.sh required.</div>
 </div>
 <div class="card"><h2>System readiness</h2><div id="doc"></div>
  <div class="hint">Items marked “auto” are downloaded during the first build.</div>
  <button class="sec" id="clean" style="margin-top:8px">🧹 Clean build files</button></div>
</aside>
</main>
<script>
const T="__TOKEN__";
const $=id=>document.getElementById(id);
const esc=s=>String(s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
function showError(message){const e=$("err");if(e)e.textContent=String(message);const st=$("ui-state");if(st)st.textContent="Error — see the message in the build panel";console.error(message)}
window.addEventListener("error",e=>{showError("JavaScript error: "+(e.message||"unknown")+" (line "+(e.lineno||"?")+")");});
window.addEventListener("unhandledrejection",e=>{showError("Operation failed: "+(e.reason?.message||e.reason||"unknown"));});
const NAV=[["requireDoubleBackToExit","Press Back twice to exit","",1],["allowSubdomains","Allow subdomains","example.com ↔ sub.example.com stay inside the app",1],
["enableExternalLinks","Allow external links","",1],["openExternalLinksInBrowser","Open external links in the browser","If off, they open inside the WebView",1],
["confirmOpenInBrowser","Ask before opening the browser","",1],["allowOpenMobileApp","Allow opening other apps (intent://, etc.)","",0],
["confirmOpenExternalApp","Ask before opening other apps","",1],["pullToRefresh","Pull to refresh","",0]];
const UI=[["edgeToEdge","Edge-to-edge display","Content is drawn behind the status/navigation bars",0],["forceDarkTheme","Force dark theme","",0],["forceLandscapeMode","Lock landscape mode","",0],
["geolocationEnabled","Location permission (GPS)","",0],["cameraEnabled","Camera permission","",0],["microphoneEnabled","Microphone permission","",0]];
const ADV=[["customDnsEnabled","Use custom DNS","",0],["JSEnabled","JavaScript enabled","",1],["JSCanOpenWindowsAutomatically","JS may open new windows automatically","",1],["DomStorageEnabled","DOM Storage","",1],
["MediaPlaybackRequiresUserGesture","Media requires a user tap","",1],["allowMixedContent","Allow mixed http/https content","",0],["allowSslErrors","Offer to continue on SSL errors","",0],
["blockLocalhostRequests","Block requests to localhost","",1],["adBlockEnabled","Block ads & trackers (uBlock Origin 1.77.2)","Full uBlock Origin 1.77.2 filter engine (EasyList, EasyPrivacy, uBO Filters, Scriptlets, Redirects & Cosmetic)",1],["trustUserCA","Trust user-installed CA certificates","",0],["showDetailsOnErrorScreen","Show details on the error screen","",0],["DebugWebView","Debug WebView (chrome://inspect)","",0]];
const ALL=[...NAV,...UI,...ADV];
function mk(box,list){$(box).innerHTML=list.map(([k,t,d,v])=>`<label class="sw"><input type="checkbox" id="${k}" ${v?"checked":""}><div><b>${t}</b>${d?`<span>${d}</span>`:""}</div></label>`).join("")}
mk("g-nav",NAV);mk("g-ui",UI);mk("g-adv",ADV);init_dns();
const TXT=["mainURL","name","id","versionName","versionCode","cacheMode","deeplink","internalHosts","customDns","userAgent","cookies","basicAuth","customBlockedUrls","customHideHtml"];
let iconData=null,removeIcon=false,scripts=[],idTouched=false,offset=0,poll=null,autoSaveTimer=null,saveChain=Promise.resolve();
let activeProjectId="",projects=[],confirmId="",confirmTimer=null,isBusy=false,suppressSave=false;
const ACTIVE_KEY="w2a-active-project-v1";
async function api(p,body){
 const r=await fetch(p,{method:body?"POST":"GET",headers:{"X-Token":T,"Content-Type":"application/json"},body:body?JSON.stringify(body):undefined});
 let data;try{data=await r.json()}catch(e){throw new Error("The server sent a non-JSON response (HTTP "+r.status+")")}
 if(!r.ok)throw new Error(data.error||("HTTP "+r.status));return data
}
const slug=s=>s.toLowerCase().normalize("NFD").replace(/[̀-ͯ]/g,"").replace(/[^a-z0-9]+/g,"").replace(/^[0-9]+/,"");
$("name").oninput=()=>{if(!idTouched){$("id").value=slug($("name").value);pk()}};
$("id").oninput=()=>{idTouched=true;pk()};
function pk(){$("pk").textContent=$("id").value||"…"}
$("mainURL").onblur=()=>{let v=$("mainURL").value.trim();if(v&&!/^https?:\/\//.test(v))$("mainURL").value="https://"+v;
 if(!$("name").value&&$("mainURL").value){try{const h=new URL($("mainURL").value).hostname.replace(/^www\./,"");$("name").value=h.split(".")[0].replace(/^./,c=>c.toUpperCase());$("name").oninput()}catch(e){}}queueProjectSave()};
// icon
const drop=$("drop");drop.onclick=()=>$("iconf").click();
function setIcon(f){if(!f)return;if(f.type!=="image/png"){$("err").textContent="The icon must be a PNG";return}
 const r=new FileReader();r.onload=()=>{iconData=r.result;removeIcon=false;markGal(-1);showIcon(r.result);queueProjectSave()};r.readAsDataURL(f)}
function showIcon(src){$("prev").src=src;$("prev").hidden=!src;$("droptx").textContent=src?"Click to change the icon":"Click or drag a PNG file here";$("rmicon").hidden=!src}
$("iconf").onchange=e=>setIcon(e.target.files[0]);
drop.ondragover=e=>{e.preventDefault();drop.classList.add("over")};drop.ondragleave=()=>drop.classList.remove("over");
drop.ondrop=e=>{e.preventDefault();drop.classList.remove("over");setIcon(e.dataTransfer.files[0])};
$("rmicon").onclick=e=>{e.preventDefault();iconData=null;removeIcon=true;markGal(-1);showIcon("");queueProjectSave()};
// built-in icon gallery (drawn as SVG, then rendered to a 512x512 PNG through a canvas)
const GI=[
["Globe","#2563eb","#1e3a8a","M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm-1 17.93c-3.95-.49-7-3.85-7-7.93 0-.62.08-1.21.21-1.79L9 15v1c0 1.1.9 2 2 2v1.93zm6.9-2.54c-.26-.81-1-1.39-1.9-1.39h-1v-3c0-.55-.45-1-1-1H8v-2h2c.55 0 1-.45 1-1V7h2c1.1 0 2-.9 2-2v-.41c2.93 1.19 5 4.06 5 7.41 0 2.08-.8 3.97-2.1 5.39z"],
["Home","#f97316","#c2410c","M12 3 3 11h2v9h5v-6h4v6h5v-9h2z"],
["Star","#f59e0b","#b45309","M12 2l3.09 6.26L22 9.27l-5 4.87 1.18 6.88L12 17.77l-6.18 3.25L7 14.14 2 9.27l6.91-1.01z"],
["Heart","#ec4899","#9d174d","M12 21.35l-1.45-1.32C5.4 15.36 2 12.28 2 8.5 2 5.42 4.42 3 7.5 3c1.74 0 3.41.81 4.5 2.09C13.09 3.81 14.76 3 16.5 3 19.58 3 22 5.42 22 8.5c0 3.78-3.4 6.86-8.55 11.54L12 21.35z"],
["Shopping","#10b981","#047857","M7 18c-1.1 0-1.99.9-1.99 2S5.9 22 7 22s2-.9 2-2-.9-2-2-2zM1 2v2h2l3.6 7.59-1.35 2.45c-.16.28-.25.61-.25.96 0 1.1.9 2 2 2h12v-2H7.42c-.14 0-.25-.11-.25-.25l.03-.12.9-1.63h7.45c.75 0 1.41-.41 1.75-1.03l3.58-6.49A1.003 1.003 0 0020 4H5.21l-.94-2H1zm16 16c-1.1 0-1.99.9-1.99 2s.89 2 1.99 2 2-.9 2-2-.9-2-2-2z"],
["Video","#ef4444","#991b1b","M8 5v14l11-7z"],
["Chat","#06b6d4","#0e7490","M20 2H4c-1.1 0-2 .9-2 2v18l4-4h14c1.1 0 2-.9 2-2V4c0-1.1-.9-2-2-2z"],
["Email","#6366f1","#3730a3","M20 4H4c-1.1 0-2 .9-2 2v12c0 1.1.9 2 2 2h16c1.1 0 2-.9 2-2V6c0-1.1-.9-2-2-2zm0 4l-8 5-8-5V6l8 5 8-5v2z"],
["Music","#8b5cf6","#5b21b6","M12 3v10.55c-.59-.34-1.27-.55-2-.55-2.21 0-4 1.79-4 4s1.79 4 4 4 4-1.79 4-4V7h4V3h-6z"],
["Book","#14b8a6","#115e59","M18 2H6c-1.1 0-2 .9-2 2v16c0 1.1.9 2 2 2h12c1.1 0 2-.9 2-2V4c0-1.1-.9-2-2-2zM6 4h5v8l-2.5-1.5L6 12V4z"],
["Bolt","#eab308","#a16207","M7 2v11h3v9l7-12h-4l4-8z"],
["Shield","#64748b","#1e293b","M12 1L3 5v6c0 5.55 3.84 10.74 9 12 5.16-1.26 9-6.45 9-12V5l-9-4z"],
["Cloud","#38bdf8","#0369a1","M19.35 10.04A7.49 7.49 0 0012 4C9.11 4 6.6 5.64 5.35 8.04A5.994 5.994 0 000 14c0 3.31 2.69 6 6 6h13c2.76 0 5-2.24 5-5 0-2.64-2.05-4.78-4.65-4.96z"],
["Location","#f43f5e","#9f1239","M12 2C8.13 2 5 5.13 5 9c0 5.25 7 13 7 13s7-7.75 7-13c0-3.87-3.13-7-7-7zm0 9.5a2.5 2.5 0 010-5 2.5 2.5 0 010 5z"],
["Profile","#84cc16","#3f6212","M12 12c2.21 0 4-1.79 4-4s-1.79-4-4-4-4 1.79-4 4 1.79 4 4 4zm0 2c-2.67 0-8 1.34-8 4v2h16v-2c0-2.66-5.33-4-8-4z"],
["Search","#a855f7","#6b21a8","M15.5 14h-.79l-.28-.27A6.471 6.471 0 0016 9.5 6.5 6.5 0 109.5 16c1.61 0 3.09-.59 4.23-1.57l.27.28v.79l5 4.99L20.49 19l-4.99-5zm-6 0C7.01 14 5 11.99 5 9.5S7.01 5 9.5 5 14 7.01 14 9.5 11.99 14 9.5 14z"],
["Camera","#475569","#0f172a","M12 12m-3.2 0a3.2 3.2 0 1 0 6.4 0a3.2 3.2 0 1 0 -6.4 0M9 2L7.17 4H4c-1.1 0-2 .9-2 2v12c0 1.1.9 2 2 2h16c1.1 0 2-.9 2-2V6c0-1.1-.9-2-2-2h-3.17L15 2H9zm3 15c-2.76 0-5-2.24-5-5s2.24-5 5-5 5 2.24 5 5-2.24 5-5 5z"],
["Phone","#22c55e","#166534","M6.62 10.79c1.44 2.83 3.76 5.14 6.59 6.59l2.2-2.2c.27-.27.67-.36 1.02-.24 1.12.37 2.33.57 3.57.57.55 0 1 .45 1 1V20c0 .55-.45 1-1 1-9.39 0-17-7.61-17-17 0-.55.45-1 1-1h3.5c.55 0 1 .45 1 1 0 1.25.2 2.45.57 3.57.11.35.03.74-.25 1.02l-2.2 2.2z"],
["Game","#7c3aed","#4c1d95","M21 6H3c-1.1 0-2 .9-2 2v8c0 1.1.9 2 2 2h18c1.1 0 2-.9 2-2V8c0-1.1-.9-2-2-2zm-10 7H8v3H6v-3H3v-2h3V8h2v3h3v2zm4.5 2c-.83 0-1.5-.67-1.5-1.5s.67-1.5 1.5-1.5 1.5.67 1.5 1.5-.67 1.5-1.5 1.5zm4-3c-.83 0-1.5-.67-1.5-1.5S18.67 9 19.5 9s1.5.67 1.5 1.5-.67 1.5-1.5 1.5z"],
["Cafe","#92400e","#451a03","M20 3H4v10c0 2.21 1.79 4 4 4h6c2.21 0 4-1.79 4-4v-3h2c1.11 0 2-.89 2-2V5c0-1.11-.89-2-2-2zm0 5h-2V5h2v3zM4 19h16v2H4z"],
["Gift","#e11d48","#881337","M20 6h-2.18c.11-.31.18-.65.18-1 0-1.66-1.34-3-3-3-1.05 0-1.96.54-2.5 1.35l-.5.67-.5-.68C10.96 2.54 10.05 2 9 2 7.34 2 6 3.34 6 5c0 .35.07.69.18 1H4c-1.11 0-1.99.89-1.99 2L2 19c0 1.11.89 2 2 2h16c1.11 0 2-.89 2-2V8c0-1.11-.89-2-2-2zm-5-2c.55 0 1 .45 1 1s-.45 1-1 1-1-.45-1-1 .45-1 1-1zM9 4c.55 0 1 .45 1 1s-.45 1-1 1-1-.45-1-1 .45-1 1-1zm11 15H4v-2h16v2zm0-5H4V8h5.08L7 10.83 8.62 12 11 8.76l1-1.36 1 1.36L15.38 12 17 10.83 14.92 8H20v6z"],
["Lock","#0ea5e9","#075985","M18 8h-1V6c0-2.76-2.24-5-5-5S7 3.24 7 6v2H6c-1.1 0-2 .9-2 2v10c0 1.1.9 2 2 2h12c1.1 0 2-.9 2-2V10c0-1.1-.9-2-2-2zm-6 9c-1.1 0-2-.9-2-2s.9-2 2-2 2 .9 2 2-.9 2-2 2zm3.1-9H8.9V6c0-1.71 1.39-3.1 3.1-3.1 1.71 0 3.1 1.39 3.1 3.1v2z"],
["Notification","#fb923c","#9a3412","M12 22c1.1 0 2-.9 2-2h-4c0 1.1.89 2 2 2zm6-6v-5c0-3.07-1.64-5.64-4.5-6.32V4c0-.83-.67-1.5-1.5-1.5s-1.5.67-1.5 1.5v.68C7.63 5.36 6 7.92 6 11v5l-2 2v1h16v-1l-2-2z"],
["Work","#78716c","#292524","M20 6h-4V4c0-1.11-.89-2-2-2h-4c-1.11 0-2 .89-2 2v2H4c-1.11 0-1.99.89-1.99 2L2 19c0 1.11.89 2 2 2h16c1.11 0 2-.89 2-2V8c0-1.11-.89-2-2-2zm-6 0h-4V4h4v2z"],
["Calendar","#d946ef","#86198f","M19 3h-1V1h-2v2H8V1H6v2H5c-1.11 0-1.99.9-1.99 2L3 19c0 1.1.89 2 2 2h14c1.1 0 2-.9 2-2V5c0-1.1-.9-2-2-2zm0 16H5V8h14v11zM7 10h5v5H7z"],
["Folder","#facc15","#a16207","M10 4H4c-1.1 0-1.99.9-1.99 2L2 18c0 1.1.9 2 2 2h16c1.1 0 2-.9 2-2V8c0-1.1-.9-2-2-2h-8l-2-2z"],
["Chart","#2dd4bf","#0f766e","M5 9.2h3V19H5zM10.6 5h2.8v14h-2.8zm5.6 8H19v6h-2.8z"],
["Car","#3b82f6","#1e40af","M18.92 6.01C18.72 5.42 18.16 5 17.5 5h-11c-.66 0-1.21.42-1.42 1.01L3 12v8c0 .55.45 1 1 1h1c.55 0 1-.45 1-1v-1h12v1c0 .55.45 1 1 1h1c.55 0 1-.45 1-1v-8l-2.08-5.99zM6.5 16c-.83 0-1.5-.67-1.5-1.5S5.67 13 6.5 13s1.5.67 1.5 1.5S7.33 16 6.5 16zm11 0c-.83 0-1.5-.67-1.5-1.5s.67-1.5 1.5-1.5 1.5.67 1.5 1.5-.67 1.5-1.5 1.5zM5 11l1.5-4.5h11L19 11H5z"],
["Sun","#fbbf24","#ea580c","M6.76 4.84l-1.8-1.79-1.41 1.41 1.79 1.79 1.42-1.41zM4 10.5H1v2h3v-2zm9-9.95h-2V3.5h2V.55zm7.45 3.91l-1.41-1.41-1.79 1.79 1.41 1.41 1.79-1.79zm-3.21 13.7l1.79 1.8 1.41-1.41-1.8-1.79-1.4 1.4zM20 10.5v2h3v-2h-3zm-8-5c-3.31 0-6 2.69-6 6s2.69 6 6 6 6-2.69 6-6-2.69-6-6-6zm-1 16.95h2V19.5h-2v2.95zm-7.45-3.91l1.41 1.41 1.79-1.8-1.41-1.41-1.79 1.8z"],
["Headphone","#a78bfa","#4338ca","M12 1c-4.97 0-9 4.03-9 9v7c0 1.66 1.34 3 3 3h3v-8H5v-2c0-3.87 3.13-7 7-7s7 3.13 7 7v2h-4v8h3c1.66 0 3-1.34 3-3v-7c0-4.97-4.03-9-9-9z"],
["Wi-Fi","#4ade80","#15803d","M1 9l2 2c4.97-4.97 13.03-4.97 18 0l2-2C16.93 2.93 7.08 2.93 1 9zm8 8l3 3 3-3c-1.65-1.66-4.34-1.66-6 0zm-4-4l2 2c2.76-2.76 7.24-2.76 10 0l2-2C15.14 9.14 8.87 9.14 5 13z"],
["Photo","#f472b6","#be185d","M21 19V5c0-1.1-.9-2-2-2H5c-1.1 0-2 .9-2 2v14c0 1.1.9 2 2 2h14c1.1 0 2-.9 2-2zM8.5 13.5l2.5 3.01L14.5 12l4.5 6H5l3.5-4.5z"]];
function giSvg(i){const [,a,b,d]=GI[i];
 return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512"><defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="'+a+'"/><stop offset="1" stop-color="'+b+'"/></linearGradient></defs><rect width="512" height="512" rx="112" fill="url(#g)"/><g transform="translate(104 104) scale(12.67)" fill="#fff"><path d="'+d+'"/></g></svg>'}
const giUrl=i=>"data:image/svg+xml;charset=utf-8,"+encodeURIComponent(giSvg(i));
function markGal(n){document.querySelectorAll("#icongal button").forEach((b,i)=>b.classList.toggle("sel",i===n))}
$("icongal").innerHTML=GI.map((g,i)=>'<button type="button" title="'+g[0]+'" data-i="'+i+'"><img alt="'+g[0]+'" src="'+giUrl(i)+'"></button>').join("");
$("icongal").onclick=e=>{const b=e.target.closest("button");if(!b)return;const i=+b.dataset.i,im=new Image();
 im.onload=()=>{const c=document.createElement("canvas");c.width=c.height=512;c.getContext("2d").drawImage(im,0,0,512,512);
  iconData=c.toDataURL("image/png");removeIcon=false;markGal(i);showIcon(iconData);$("err").textContent="";queueProjectSave()};
 im.onerror=()=>{$("err").textContent="Could not create the built-in icon"};im.src=giUrl(i)};
// scripts
$("scriptf").onchange=async e=>{scripts=[];for(const f of e.target.files)scripts.push({name:f.name,content:await f.text()});$("scriptlist").textContent=scripts.map(s=>s.name).join(", ");queueProjectSave()};
const DRAFT_KEY="w2a-form-draft-v3";
function syncDns(){const v=$("customDns").value.trim().toLowerCase(),sel=$("dnsPreset");sel.value=[...sel.options].some(o=>o.value===v&&o.value!=="__custom")?v:"__custom";$("customDns").style.display=sel.value==="__custom"?"":"none"}
function init_dns(){const t=$("customDnsEnabled").closest("label");$("dnsBox").insertBefore(t,$("dnsBox").firstChild);$("dnsPreset").addEventListener("change",e=>{const i=$("customDns");if(e.target.value==="__custom"){i.style.display="";i.focus();i.select()}else{i.value=e.target.value;i.style.display="none";i.dispatchEvent(new Event("input",{bubbles:true}))}});syncDns()}
function form(){const f={iconData,removeIcon,scripts};TXT.forEach(k=>f[k]=$(k).value);ALL.forEach(([k])=>f[k]=$(k).checked);return f}
function saveDraft(){const draft=form();try{localStorage.setItem(DRAFT_KEY,JSON.stringify(draft))}catch(e){
 // Keep the text fields and checkboxes even when large icon/script data exceeds browser quota.
 draft.iconData=null;draft.scripts=[];try{localStorage.setItem(DRAFT_KEY,JSON.stringify(draft))}catch(e2){console.warn("Could not save the draft",e2)}
}}
function restoreDraft(){try{const raw=localStorage.getItem(DRAFT_KEY);if(raw){fill(JSON.parse(raw));return true}}catch(e){console.warn("Could not restore the draft",e)}return false}
function setSaveState(message,kind=""){const e=$("save-state");e.textContent=message;e.className="save-state"+(kind?" "+kind:"")}
function projectCanBeSaved(f=form()){
 return /^[a-z][a-z0-9_]*$/.test(String(f.id||"")) && String(f.name||"").trim().length>0 && /^https?:\/\/\S+$/i.test(String(f.mainURL||"").trim());
}
async function saveProjectNow(showFailure=true){
 if(suppressSave)return false;
 clearTimeout(autoSaveTimer);
 await saveChain.catch(()=>{});
 const snapshot=form();
 if(!projectCanBeSaved(snapshot)){
  setSaveState("Not saved to a project yet: enter a valid URL, app name and project ID.","bad");
  return false;
 }
 try{
  setSaveState("Saving project settings…");
  const result=await api("/api/project/save",snapshot);
  activeProjectId=result.id;
  try{localStorage.setItem(ACTIVE_KEY,result.id)}catch(e){}
  saveDraft();
  setSaveState("✓ Saved for project "+result.id,"ok");
  return true;
 }catch(e){
  setSaveState("Failed to save the project: "+e.message,"bad");
  if(showFailure)showError(e.message);
  return false;
 }
}
function queueProjectSave(){
 if(suppressSave)return;
 saveDraft();
 clearTimeout(autoSaveTimer);
 const snapshot=form();
 if(!projectCanBeSaved(snapshot)){
  setSaveState("Draft saved in the browser. Enter a valid URL, name and ID to save it as a project.");
  return;
 }
 setSaveState("Changes saved as a draft; syncing project…");
 autoSaveTimer=setTimeout(()=>{
  saveChain=saveChain.catch(()=>{}).then(async()=>{
   if(suppressSave)return;
   // Use the latest form at execution time, not an older snapshot queued before a fast edit.
   const latest=form();
   if(!projectCanBeSaved(latest))return;
   try{
    const previousId=activeProjectId;
    const result=await api("/api/project/save",latest);
    activeProjectId=result.id;
    if(previousId!==result.id)refresh();
    try{localStorage.setItem(ACTIVE_KEY,result.id)}catch(e){}
    setSaveState("✓ Auto-saved for project "+result.id,"ok");
   }catch(e){setSaveState("Autosave failed: "+e.message,"bad")}
  });
 },850);
}

function fill(p){
 clearTimeout(autoSaveTimer);
 TXT.forEach(k=>{if(p[k]!==undefined)$(k).value=p[k];else if(k==="customBlockedUrls"||k==="customHideHtml")$(k).value=""});syncDns();
 ALL.forEach(([k,,,v])=>$(k).checked=p[k]!==undefined?!!p[k]:!!v);
 idTouched=true;pk();iconData=p.iconData||null;removeIcon=false;markGal(-1);showIcon(p.iconData|| (p.hasIcon?"":""));
 scripts=p.scripts||[];$("scriptlist").textContent=scripts.map(s=>s.name).join(", ");
 activeProjectId=p.id||$("id").value||"";
 if(activeProjectId){try{localStorage.setItem(ACTIVE_KEY,activeProjectId)}catch(e){}}
 saveDraft();setSaveState("Project settings loaded.","ok");renderProjects();
}
// Save the current project independently from building an APK.
$("saveProject").onclick=async()=>{await saveProjectNow(true);refresh()};
// build
function busy(b){
 isBusy=b;
 $("go").disabled=b;$("saveProject").disabled=b;$("cancel").style.display=b?"block":"none";$("bar").style.display=b?"block":"none";
 document.querySelectorAll("main input,main textarea,main select,#newp,#clean").forEach(el=>{el.disabled=b});
 renderProjects();
}
$("go").onclick=async()=>{$("err").textContent="";$("res").style.display="none";$("log").textContent="";offset=0;
 try{clearTimeout(autoSaveTimer);await saveChain.catch(()=>{});const r=await api("/api/build",form());if(r.error){showError(r.error);return}
 busy(true);tick();poll=setInterval(tick,900)}catch(e){showError(e.message)}};
$("cancel").onclick=async()=>{try{await api("/api/cancel",{})}catch(e){showError(e.message)}};
$("clean").onclick=async()=>{try{$("log").textContent="";offset=0;const r=await api("/api/clean",{});if(r.error){showError(r.error);return}busy(true);tick();poll=setInterval(tick,700)}catch(e){showError(e.message)}};
async function tick(){try{const r=await api("/api/log?from="+offset);const el=$("log");
 if(r.text){const atEnd=el.scrollTop+el.clientHeight>=el.scrollHeight-30;el.textContent+=r.text;if(atEnd)el.scrollTop=el.scrollHeight}
 offset=r.next;
 if(!r.running){clearInterval(poll);poll=null;busy(false);refresh();
  if(r.ok&&r.apk){$("res").style.display="block";$("resinfo").textContent=r.apk;$("dl").href="/download/"+r.apk+"?t="+encodeURIComponent(T)}
  else if(r.ok===false)showError("Build failed — see the log below.")}}catch(e){clearInterval(poll);poll=null;busy(false);showError("Could not read the build status: "+e.message)}}

// ---- project list (open / delete per row) ----
const TRASH='<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 6h18M8 6V4h8v2M6 6l1 14h10l1-14M10 11v6M14 11v6"/></svg>';
function renderProjects(){
 $("pcount").textContent=projects.length;
 if(!projects.length){$("projs").innerHTML='<div class="empty">No saved projects yet.<br>Fill in the form to create one.</div>';return}
 const dis=isBusy?" disabled":"";
 $("projs").innerHTML='<div class="plist">'+projects.map(p=>{
  const id=esc(p.id),nm=esc(p.name);
  if(p.id===confirmId)return `<div class="proj confirm" data-id="${id}"><span class="confirm-tx">Delete “${nm}”${p.apk?" and its APK":""}?</span><span class="acts"><button type="button" class="btn-danger" data-act="del-yes">Delete</button><button type="button" class="btn-ghost" data-act="del-no">Cancel</button></span></div>`;
  return `<div class="proj${p.id===activeProjectId?" active":""}" data-id="${id}"><button type="button" class="proj-main" data-act="open" title="Open project"${dis}><b>${nm}</b><small>${id}</small></button>${p.apk?`<a class="apk-link" href="/download/${id}.apk?t=${encodeURIComponent(T)}" title="Download APK">⬇ APK</a>`:""}<button type="button" class="icon-btn" data-act="del" title="Delete project" aria-label="Delete project ${nm}"${dis}>${TRASH}</button></div>`}).join("")+'</div>'
}
async function openProject(id){
 try{await saveProjectNow(false);const p=await api("/api/project?id="+encodeURIComponent(id));fill(p)}
 catch(err){showError("Could not open the project: "+err.message)}
}
async function deleteProject(id){
 const wasOpen=id===activeProjectId||id===$("id").value.trim();
 // If the deleted project is open in the form, stop autosave so it cannot re-create the project.
 if(wasOpen){suppressSave=true;clearTimeout(autoSaveTimer)}
 try{
  await saveChain.catch(()=>{});
  await api("/api/project/delete",{id});
  if(wasOpen){try{localStorage.removeItem(DRAFT_KEY);localStorage.removeItem(ACTIVE_KEY)}catch(e){}location.reload();return}
  setSaveState("Project “"+id+"” deleted.","ok");
  await refresh();
 }catch(e){suppressSave=false;showError("Could not delete the project: "+e.message);refresh()}
}
$("projs").onclick=async e=>{
 const b=e.target.closest("button[data-act]");if(!b)return;
 const id=b.closest(".proj").dataset.id,act=b.dataset.act;
 if(act==="del"){confirmId=id;clearTimeout(confirmTimer);confirmTimer=setTimeout(()=>{confirmId="";renderProjects()},6000);renderProjects()}
 else if(act==="del-no"){clearTimeout(confirmTimer);confirmId="";renderProjects()}
 else if(act==="del-yes"){clearTimeout(confirmTimer);confirmId="";renderProjects();await deleteProject(id)}
 else if(act==="open")await openProject(id)
};

// ---- sidebar status ----
async function refresh(){try{const s=await api("/api/status");
 const d=s.doctor,auto='<span class="pill m">auto</span>',ok='<span class="pill y">ready</span>',no='<span class="pill n">missing</span>';
 const row=(l,v,a)=>`<div class="chk"><span>${l}</span>${v?ok:(a?auto:no)}</div>`;
 $("doc").innerHTML=row("Python backend",true)+row("Java 17+",d.java,1)+row("Android SDK (auto on build)",d.sdk,1)+row("Signing key",d.keystore,1)+row("adb (optional)",d.adb);
 projects=s.projects;if(confirmId&&!projects.some(p=>p.id===confirmId))confirmId="";
 renderProjects();
 if(s.running&&!poll){busy(true);poll=setInterval(tick,900)}$("ui-state").textContent="Interface ready"}catch(e){$("ui-state").textContent="Backend not connected";showError("Could not reach the backend: "+e.message)}}
$("newp").onclick=async()=>{await saveProjectNow(false);try{localStorage.removeItem(DRAFT_KEY);localStorage.removeItem(ACTIVE_KEY)}catch(e){};location.reload()};
refresh();pk();$("ui-state").textContent="Connecting to the backend…";
document.addEventListener("input",e=>{if(e.target.matches("input,textarea,select")){if(e.target.id==="id")idTouched=true;queueProjectSave()}});
document.addEventListener("change",e=>{if(e.target.matches("input,textarea,select"))queueProjectSave()});
if(restoreDraft()){
 // A refresh may happen before the debounce reaches the local server. Re-sync the recovered
 // draft so it becomes an independent saved project, not only a browser-local value.
 if(projectCanBeSaved())queueProjectSave();
}else{
 const last=(()=>{try{return localStorage.getItem(ACTIVE_KEY)||""}catch(e){return ""}})();
 if(/^[a-z][a-z0-9_]*$/.test(last))api("/api/project?id="+encodeURIComponent(last)).then(p=>fill(p)).catch(()=>{});
}

</script></body></html>
"""


def main():
    os.makedirs(PROJECTS, exist_ok=True)
    port = int(os.environ.get("PORT", "8765"))
    srv = None
    for p in range(port, port + 20):
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", p), H)
            port = p
            break
        except OSError:
            continue
    if srv is None:
        sys.exit("No free port found")
    url = f"http://127.0.0.1:{port}"
    print(f"Website-to-APK GUI running at {url}  (press Ctrl+C to stop)")
    if os.environ.get("NO_BROWSER") != "1":
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
