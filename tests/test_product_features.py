"""自检：代理库 / 代理桥接 / 备份 / 回收站 / 存储 / 扩展 / Cookie。"""

from __future__ import annotations

import base64
import json
import socket
import sys
import threading
import time
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ob import backup, storage
from ob.extensions import ExtensionStore
from ob.models import Profile
from ob.proxylib import ProxyLibrary, build_url, parse_proxy_line
from ob.proxybridge import ProxyBridge
from ob.store import ProfileStore
from ob.paths import TempDir

OK = True


def check(cond, label, detail=""):
    global OK
    print(f"[{'PASS' if cond else 'FAIL'}] {label}" + (f"  — {detail}" if detail else ""))
    OK = OK and bool(cond)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---------------------------------------------------------------- 代理库
def test_proxylib():
    with TempDir() as td:
        lib = ProxyLibrary(Path(td) / "v")
        item = lib.add({"name": "jp", "protocol": "http", "host": "127.0.0.1", "port": 8080,
                        "username": "u", "password": "p"})
        check(item["id"] and item["name"] == "jp", "代理库：新增")
        check(len(lib.list()) == 1, "代理库：列表")
        check(lib.get(item["id"])["username"] == "u", "代理库：查询")
        upd = lib.update(item["id"], {"name": "jp2"})
        check(upd["name"] == "jp2", "代理库：更新")
        url = build_url(lib.get(item["id"]))
        check(url == "http://u:p@127.0.0.1:8080", "代理库：build_url 带认证", url)

        # 解析
        p1 = parse_proxy_line("http://u:p@1.2.3.4:8080")
        check(p1 and p1["host"] == "1.2.3.4" and p1["port"] == 8080 and p1["username"] == "u", "解析：带协议 URL")
        p2 = parse_proxy_line("5.6.7.8:3128")
        check(p2 and p2["port"] == 3128 and p2["username"] == "", "解析：host:port")
        p3 = parse_proxy_line("5.6.7.8:3128:user:pass")
        check(p3 and p3["username"] == "user" and p3["password"] == "pass", "解析：host:port:user:pass")
        check(parse_proxy_line("") is None and parse_proxy_line("garbage") is None, "解析：无效行返回 None")

        created = lib.import_text("1.1.1.1:1111\n2.2.2.2:2222:u2:p2\n\nbadline\n")
        check(len(created) == 2, "代理库：批量导入", str(len(created)))
        check(lib.remove(item["id"]) is True, "代理库：删除")
        check(lib.remove("nope") is False, "代理库：删不存在返回 False")
    return True


# ---------------------------------------------------------------- 代理桥接
def test_proxybridge():
    # 起一个假上游代理：CONNECT 且带 Proxy-Authorization 才回 200
    expected = "Basic " + base64.b64encode(b"u:p").decode()
    upstream_port = _free_port()
    seen = []

    def upstream():
        srv = socket.socket()
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", upstream_port))
        srv.listen(5)
        try:
            client, _ = srv.accept()
            client.settimeout(5)
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = client.recv(4096)
                if not chunk:
                    break
                data += chunk
            seen.append(data.decode("latin-1"))
            client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            # echo 一次
            try:
                got = client.recv(1024)
                client.sendall(b"ECHO:" + got)
            except Exception:
                pass
            client.close()
        except Exception:
            pass
        finally:
            srv.close()

    t = threading.Thread(target=upstream, daemon=True)
    t.start()
    time.sleep(0.3)

    bridge = ProxyBridge(f"http://u:p@127.0.0.1:{upstream_port}").start()
    try:
        s = socket.create_connection(("127.0.0.1", bridge.port), timeout=10)
        s.sendall(b"CONNECT example.com:443 HTTP/1.1\r\nHost: example.com:443\r\n\r\n")
        resp = s.recv(1024)
        check(b"200" in resp, "桥接：CONNECT 返回 200", resp.decode("latin-1", "replace")[:60])
        s.sendall(b"ping")
        echo = s.recv(1024)
        check(echo == b"ECHO:ping", "桥接：数据通道可用", str(echo))
        s.close()
    finally:
        bridge.stop()
    time.sleep(0.3)
    check(any(expected in d for d in seen), "桥接：上游收到 Proxy-Authorization", str(seen)[:120])
    return True


# ---------------------------------------------------------------- 备份 / 回收站
def test_backup_trash():
    with TempDir() as td:
        st = ProfileStore(Path(td) / "profiles")
        prof = st.save(Profile(name="b1"))
        prof2 = st.save(Profile(name="b2"))
        out = backup.export_backup(st)
        check(out.is_file(), "备份：导出 zip", out.name)
        with zipfile.ZipFile(out) as zf:
            names = zf.namelist()
        check(any("manifest.json" == n for n in names) and any(f"profiles/{prof.id}/profile.json" == n for n in names),
              "备份：内容齐全", str(names))

        created = backup.import_backup(st, out)
        check(len(created) == 2 and all(cid not in (prof.id, prof2.id) for cid in created), "备份：导入生成新 id")
        check(len(st.list()) == 4, "备份：导入后 4 个 profile")

        # 回收站
        check(st.trash(prof.id) is True, "回收站：移入")
        check(st.get(prof.id) is None, "回收站：列表中消失")
        items = st.list_trash()
        check(len(items) == 1 and items[0]["id"] == prof.id, "回收站：可列出")
        restored = st.restore(prof.id)
        check(restored is not None and restored.name == "b1", "回收站：还原")
        check(st.get(prof.id) is not None, "回收站：还原后可读")

        # 再删一次，然后 purge
        st.trash(prof.id)
        check(st.purge(prof.id) is True, "回收站：彻底删除")
        check(st.list_trash() == [], "回收站：清空")

        # purge_older_than
        st.trash(prof2.id)
        # 人为把 trash 时间改旧
        meta_file = st.trash_dir / prof2.id / ".trashed.json"
        if meta_file.is_file():
            meta_file.write_text(json.dumps({"trashedAt": 1}), encoding="utf-8")
        n = st.purge_older_than(30)
        check(n == 1, "回收站：按保留期清理", str(n))
    return True


# ---------------------------------------------------------------- 存储
def test_storage():
    with TempDir() as td:
        st = ProfileStore(Path(td) / "profiles")
        p = st.save(Profile(name="s1"))
        cache = st.chrome_profile_dir(p.id) / "Cache"
        cache.mkdir(parents=True)
        (cache / "blob").write_bytes(b"x" * 4096)
        (st.chrome_profile_dir(p.id) / "Code Cache").mkdir(parents=True)
        (st.chrome_profile_dir(p.id) / "Code Cache" / "b").write_bytes(b"y" * 2048)
        (st.chrome_profile_dir(p.id) / "Cookies").write_bytes(b"z" * 100)
        ov = storage.overview(st)
        check(ov["totalBytes"] > 6000, "存储：总大小统计", str(ov["totalBytes"]))
        check(len(ov["profiles"]) == 1, "存储：per-profile")
        res = storage.clear_cache(st, p.id)
        check(res["removedBytes"] >= 6144, "存储：清理缓存字节数", str(res))
        check(not cache.exists(), "存储：Cache 目录被删")
        check((st.chrome_profile_dir(p.id) / "Cookies").is_file(), "存储：Cookies 不受影响")
    return True


# ---------------------------------------------------------------- 扩展
def test_extensions():
    with TempDir() as td:
        vault = Path(td) / "v"
        store = ExtensionStore(vault)
        src = Path(td) / "ext-src"
        src.mkdir()
        (src / "manifest.json").write_text(json.dumps({"name": "MyExt", "version": "1.2.3", "manifest_version": 3}), encoding="utf-8")
        item = store.import_dir(src)
        check(item["name"] == "MyExt" and item["version"] == "1.2.3", "扩展：导入目录")
        check(len(store.list()) == 1, "扩展：列表")
        check(store.paths_for([item["id"]]) == [item["path"]], "扩展：路径解析")
        check(store.remove(item["id"]) is True, "扩展：删除")
        check(store.list() == [], "扩展：删除后为空")
        # 无 manifest 的目录拒绝
        bad = Path(td) / "bad"
        bad.mkdir()
        try:
            store.import_dir(bad)
            check(False, "扩展：无 manifest 应报错")
        except ValueError:
            check(True, "扩展：无 manifest 拒绝")
    return True


def test_cookies_module():
    """不连真浏览器：用一个假 sessions 验证导出/导入字段清洗与文件读写。"""
    with TempDir() as td:
        from ob import cookies as cookies_mod

        class FakeCdp:
            def __init__(self):
                self.calls = []

            def send(self, method, params=None):
                self.calls.append(method)
                if method == "Network.getAllCookies":
                    return {"cookies": [{"name": "a", "value": "1", "domain": "x.com", "path": "/"}]}
                return {}

        class FakeInst:
            cdp = FakeCdp()

        class FakeSessions:
            def __init__(self):
                self._instances = {"p1": FakeInst()}
                self.store = ProfileStore(Path(td) / "profiles")

            def is_running(self, pid):
                return True

        fs = FakeSessions()
        data = cookies_mod.export_cookies(fs, "p1")
        check(len(data) == 1 and data[0]["name"] == "a", "cookie：导出")
        out = cookies_mod.export_to_file(fs, "p1")
        check(out.is_file(), "cookie：导出到文件")
        n = cookies_mod.import_from_file(fs, "p1", out)
        check(n == 1, "cookie：从文件导入")
        # 未运行报错
        fs2 = FakeSessions()
        fs2._instances = {}
        try:
            cookies_mod.export_cookies(fs2, "p1")
            check(False, "cookie：未运行应报错")
        except Exception:
            check(True, "cookie：未运行报错")
    return True


def main() -> int:
    test_proxylib()
    print()
    test_proxybridge()
    print()
    test_backup_trash()
    print()
    test_storage()
    print()
    test_extensions()
    print()
    test_cookies_module()
    print("\n" + ("全部通过" if OK else "存在失败"))
    return 0 if OK else 1


if __name__ == "__main__":
    raise SystemExit(main())
