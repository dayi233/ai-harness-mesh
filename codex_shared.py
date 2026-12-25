"""Optional client of a running Codex app-server control socket. Never starts a daemon."""
import json
import os
import queue
import subprocess
import threading
import time
from pathlib import Path


class _Proxy:
    """Bounded socket-like stream over the official CLI proxy, including on Windows."""
    def __init__(self, exe, home):
        env = {**os.environ, "CODEX_HOME": str(home)}
        for k in ("ANTIGRAVITY_CSRF_TOKEN", "AI_BRIDGE_UI_TOKEN", "AI_BRIDGE_BROWSER_TOKEN", "AI_BRIDGE_ADMIN_TOKEN"):
            env.pop(k, None)
        self.proc = subprocess.Popen([str(exe), "app-server", "proxy"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            env=env, bufsize=0)
        self.timeout = 4
        self.buffer = bytearray()
        self.chunks = queue.Queue()
        threading.Thread(target=self._read,daemon=True).start()

    def _read(self):
        try:
            while data := self.proc.stdout.read(65536):
                self.chunks.put(data)
        except (OSError,ValueError):
            pass
        finally:
            self.chunks.put(b"")

    def gettimeout(self):
        return self.timeout

    def settimeout(self, value):
        self.timeout = value

    def recv(self, size):
        if not self.buffer:
            try:
                self.buffer.extend(self.chunks.get(timeout=self.timeout))
            except queue.Empty:
                raise TimeoutError("Codex 共享连接超时") from None
        part = bytes(self.buffer[:size])
        del self.buffer[:size]
        return part

    def send(self,data):
        return self.proc.stdin.write(data)

    def close(self):
        if not self.proc.stdin.closed:
            self.proc.stdin.close()
        if self.proc.poll() is None:
            self.proc.terminate()
        self.proc.wait(timeout=3)
        self.proc.stdout.close()


class SharedCodex:
    shared_transport = True
    def __init__(self, cfg):
        self.home = Path(cfg["codex_home"])
        self.exe = cfg.get("codex_exe")
        self.seq = 0

    def __enter__(self):
        if not self.exe or not (self.home/"app-server-control"/"app-server-control.sock").exists():
            raise ValueError("未发现 Codex 共享服务。无法访问桌面输入框，默认设置仍独立可用。")
        try:
            import websocket
        except ImportError:
            raise ValueError("源码运行请安装 websocket-client") from None
        self.stream = _Proxy(self.exe,self.home)
        try:
            self.ws = websocket.create_connection("ws://localhost/", socket=self.stream,
                timeout=4, suppress_origin=True, redirect_limit=0)
            self.rpc("initialize",{"clientInfo":{"name":"mesh_selector","version":"1.5.0"},
                                   "capabilities":{"experimentalApi":True}})
            self.ws.send(json.dumps({"method":"initialized","params":{}}))
            return self
        except Exception:
            self.stream.close()
            raise

    def __exit__(self,*args):
        self.stream.close()

    def rpc(self,method,params):
        self.seq+=1
        self.ws.send(json.dumps({"id":self.seq,"method":method,"params":params}))
        until=time.monotonic()+6
        while time.monotonic()<until:
            msg=json.loads(self.ws.recv())
            if msg.get("id")==self.seq and "method" not in msg:
                if "error" in msg:
                    raise ValueError("共享服务无法完成 "+method+"，请检查会话是否仍在运行")
                return msg["result"]
        raise TimeoutError("共享服务未及时响应")

    def loaded(self):
        return self.rpc("thread/loaded/list",{"limit":100})["data"]
