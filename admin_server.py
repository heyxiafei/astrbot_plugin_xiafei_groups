"""仅在本机运行的分群草稿编辑器。Ctrl+C 退出，无后台驻留。"""
from __future__ import annotations

import argparse
import secrets
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

if __package__:
    from .group_admin import ROOT, Conflict, Draft, Invalid, decode, encode
else:
    from group_admin import ROOT, Conflict, Draft, Invalid, decode, encode


class Handler(BaseHTTPRequestHandler):
    timeout = 5

    def log_message(self, *args):
        pass  # 不记录请求、问题或条目

    def respond(self, code, data, mime="application/json", nonce=None):
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'; "
                         f"connect-src 'self'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'")
        if mime == "application/zip":
            self.send_header("Content-Disposition", 'attachment; filename="xiafei-groups.zip"')
        self.end_headers()
        self.wfile.write(data)

    def error(self, status, text="本机请求校验未通过。"):
        self.respond(status, encode({"error": text}))

    def local(self):
        return (self.headers.get_all("Host") == [self.server.host]
                and self.headers.get("Sec-Fetch-Site", "none") in ("none", "same-origin"))

    def do_GET(self):
        if not self.local() or self.headers.get_all("Origin", []) not in ([], [self.server.origin]):
            return self.error(403)
        if self.path != "/":
            return self.error(404)
        nonce = secrets.token_hex(16)
        page = self.server.page.replace("__NONCE__", nonce).replace("__TOKEN__", self.server.token)
        self.respond(200, page.encode("utf8"), "text/html; charset=utf-8", nonce)

    def do_POST(self):
        if (not self.local() or self.headers.get_all("Origin") != [self.server.origin]
                or self.headers.get_all("X-Draft-Token") != [self.server.token]):
            return self.error(403)
        if self.path != "/api":
            return self.error(404)
        if (self.headers.get_all("Content-Type") != ["application/json"] or "Transfer-Encoding" in self.headers
                or len(self.headers.get_all("Content-Length", [])) != 1):
            return self.error(400)
        length = self.headers["Content-Length"]
        if not length.isascii() or not length.isdecimal() or len(length) > 5 or not 0 < int(length) <= 16384:
            return self.error(413, "请求过大或长度无效。")
        try:
            raw = self.rfile.read(int(length))
            if len(raw) != int(length):
                return self.error(400)
            result = self.server.draft.handle(decode(raw))
        except Conflict as exc:
            return self.error(409, str(exc))
        except Invalid as exc:
            return self.error(400, str(exc))
        except (ValueError, OSError, RuntimeError):
            return self.error(503, "草稿不可用。请检查文件和访问权限，保留现有数据。")
        if isinstance(result, bytes):
            self.respond(200, result, "application/zip")
        else:
            self.respond(200, encode(result))


class Server(ThreadingHTTPServer):
    def server_bind(self):
        # HTTPServer 默认会调用 getfqdn。这里不做主机名解析。
        self.socket.bind(self.server_address)
        self.server_address = self.socket.getsockname()
        self.server_name, self.server_port = self.server_address

    def __init__(self, draft):
        self.draft = draft
        self.token = secrets.token_hex(32)
        self.page = (ROOT / "admin.html").read_text(encoding="utf8")
        super().__init__(("127.0.0.1", 0), Handler)
        self.host = f"127.0.0.1:{self.server_port}"
        self.origin = f"http://{self.host}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--open", action="store_true", help="用 macOS 默认浏览器打开本机页面")
    args = parser.parse_args()
    try:
        draft = Draft()
    except (OSError, ValueError, RuntimeError):
        raise SystemExit("草稿目录或文件异常，已停止。请保留 .a4-admin-drafts 供检查。") from None
    with Server(draft) as server:
        print(f"夏飞小助手 · 本机分群管理台\n{server.origin}/\n草稿目录 {draft.path}\n按 Ctrl+C 停止。", flush=True)
        if args.open:
            subprocess.run(["/usr/bin/open", server.origin + "/"], check=False)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("已停止本机管理台。")


if __name__ == "__main__":
    main()
