"""Core logic: firmware lookup, carrier bundle extraction, IPCC packaging, device install.

Everything here is GUI-independent so it can be used from the CLI or tests.
"""
from __future__ import annotations

import concurrent.futures
import json
import logging
import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
import zlib
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import lru_cache
from http.client import HTTPException
from pathlib import Path, PureWindowsPath
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit
from uuid import uuid4

try:
    from ntpath import isreserved as _windows_reserved
except ImportError:  # Python 3.10–3.12
    def _windows_reserved(name: str) -> bool:
        return PureWindowsPath(name).is_reserved()

ROOT = Path(__file__).resolve().parent.parent
IS_WIN = os.name == "nt"
Log = Callable[[str], None]
_warn = logging.getLogger(__name__).warning


def _noop(_: str) -> None:
    pass


# --------------------------------------------------------------------------- helper binary

def helper_path() -> Path:
    name = "ipccx.exe" if IS_WIN else "ipccx"
    for cand in (ROOT / "bin" / name, ROOT / name):
        if cand.is_file():
            return cand
    found = shutil.which(name)
    if found:
        return Path(found)
    raise FileNotFoundError(f"找不到 {name}，请先运行 Install First.bat（或把 {name} 放到 bin\\ 目录）")


def _popen_kwargs() -> dict:
    kw: dict = {}
    if IS_WIN:
        kw["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    return kw


# --------------------------------------------------------------------------- beta detection

# Release build:  21A329 / 22A3354          -> no lowercase seed suffix
# Beta/RC build:  21A5294d / 22A5297f       -> same + trailing lowercase seed letter
_BETA_BUILD_RE = re.compile(r"^\d{2}[A-Z]\d{4,5}[a-z]$")
_PRERELEASE_RE = re.compile(r"(beta|alpha|seed|gm\s*candidate|release\s*candidate|\brc\d*\b|preview)", re.IGNORECASE)


def is_beta_firmware(version: str, build: str) -> bool:
    """True when an IPSW / installed build is a pre-release (beta, RC, seed).

    Works from either signal:
      * version string carries a word, e.g. "18.0 beta", "17.2 RC"
      * build number ends with a lowercase seed letter, e.g. 21A5294d
    """
    v = str(version or "").strip()
    b = str(build or "").strip()
    return bool(_PRERELEASE_RE.search(v) or _PRERELEASE_RE.search(b) or _BETA_BUILD_RE.fullmatch(b))


def firmware_tag(version: str, build: str) -> str:
    """Short label for logs/UI; empty string for a normal release."""
    return "Beta/RC 固件" if is_beta_firmware(version, build) else ""


# --------------------------------------------------------------------------- device families

CARRIER_ROOT_BASE = "/System/Library/Carrier Bundles"
CARRIER_ROOT_IPHONE = f"{CARRIER_ROOT_BASE}/iPhone"
CARRIER_ROOT_IPAD = f"{CARRIER_ROOT_BASE}/iPad"
CARRIER_ROOT_WATCH = f"{CARRIER_ROOT_BASE}/Watch"
CARRIER_ROOT_BY_FAMILY = {
    "iPhone": CARRIER_ROOT_IPHONE,
    "iPad": CARRIER_ROOT_IPAD,
    "Watch": CARRIER_ROOT_WATCH,
}
_OS_NAME_BY_FAMILY = {
    "iPhone": "iOS",
    "iPad": "iPadOS",
    "Watch": "watchOS",
}
_APPLEDB_PREFIX_BY_FAMILY = {
    "iPhone": "iOS;",
    "iPad": "iPadOS;",
    "Watch": "watchOS;",
}


def device_family(identifier: str) -> str:
    """Return 'iPhone', 'iPad', 'Watch', or '' for a ProductType identifier."""
    low = str(identifier or "").strip().lower()
    if low.startswith("iphone"):
        return "iPhone"
    if low.startswith("ipad"):
        return "iPad"
    if low.startswith("watch"):
        return "Watch"
    return ""


def devices_family(devices: Iterable[str] | None) -> str:
    """Infer common family from a list of ProductType strings (e.g. BuildManifest SupportedProductTypes)."""
    fams = {device_family(d) for d in (devices or []) if isinstance(d, str) and d}
    fams.discard("")
    if len(fams) == 1:
        return next(iter(fams))
    for pref in ("iPhone", "iPad", "Watch"):
        if pref in fams:
            return pref
    return ""


def device_os_name(target: str | Iterable[str] | None) -> str:
    """Human-readable OS name ('iOS', 'iPadOS', 'watchOS') for a device id or list."""
    fam = device_family(target) if isinstance(target, str) else devices_family(target)
    return _OS_NAME_BY_FAMILY.get(fam, "iOS")


def _is_ipad_devices(devices: Iterable[str] | None) -> bool:
    return devices_family(devices) == "iPad"


# --------------------------------------------------------------------------- ipsw.me & appledb

IPSW_API = "https://api.ipsw.me/v4"
APPLEDB_API = "https://api.appledb.dev"


def _get_json(url: str, timeout: int = 30, proxy: str = ""):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "ipcc-tool/1.0.0", "Accept": "application/json"})
        open_url = urllib.request.urlopen
        if proxy:
            handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy})
            open_url = urllib.request.build_opener(handler).open
        with open_url(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except (OSError, HTTPException, ValueError) as e:
        if isinstance(e, HTTPError):
            e.close()
        raise RuntimeError(f"读取 {url} 失败: {e}") from e


@lru_cache(maxsize=8)
def _appledb_devices(_five_minute_window: int, proxy: str) -> list[dict]:
    data = _get_json(f"{APPLEDB_API}/device/main.json", timeout=60, proxy=proxy)
    return data if isinstance(data, list) else []


def _list_cellular_watches(proxy: str = "") -> list[dict]:
    """Cellular-capable Apple Watch models from AppleDB (GPS-only watches have no Carrier Bundles)."""
    window = int(time.monotonic() // 300)
    devs = _appledb_devices(window, proxy)
    seen: set[str] = set()
    out: list[dict] = []
    for d in devs:
        if not isinstance(d, dict) or d.get("type") != "Apple Watch":
            continue
        name = str(d.get("name") or "").strip()
        low = name.lower()
        if "unreleased" in low or not any(w in low for w in ("cellular", "lte", "ultra")):
            continue
        for ident in d.get("identifier") or []:
            if isinstance(ident, str) and ident.startswith("Watch") and ident not in seen:
                seen.add(ident)
                out.append({"identifier": ident, "name": name or ident})
    return out


def list_iphones(proxy: str = "") -> list[dict]:
    """Return all IPCC-capable devices [{'identifier': ..., 'name': ...}] (iPhone, iPad, Cellular Apple Watch)."""
    from concurrent.futures import ThreadPoolExecutor

    def fetch_ipsw_me():
        devs = _get_json(f"{IPSW_API}/devices", proxy=proxy)
        if not isinstance(devs, list):
            raise RuntimeError("机型列表格式错误")
        return [
            {"identifier": d["identifier"], "name": d.get("name", d["identifier"])}
            for d in devs
            if isinstance(d, dict) and isinstance(d.get("identifier"), str)
            and d["identifier"].startswith(("iPhone", "iPad"))
        ]

    def fetch_watches():
        try:
            return _list_cellular_watches(proxy=proxy)
        except Exception as e:  # noqa: BLE001 - keep iPhone/iPad working if AppleDB is unreachable
            _warn(f"获取 Apple Watch 机型列表失败: {e}")
            return []

    with ThreadPoolExecutor(max_workers=2) as ex:
        f_ipsw = ex.submit(fetch_ipsw_me)
        f_watch = ex.submit(fetch_watches)
        out = f_ipsw.result()
        seen = {d["identifier"] for d in out}
        for w in f_watch.result():
            if w["identifier"] not in seen:
                seen.add(w["identifier"])
                out.append(w)

    order = {"iPhone": 0, "iPad": 1, "Watch": 2}

    def key(d):
        m = re.match(r"(iPhone|iPad|Watch)(\d+),(\d+)", d["identifier"])
        return (order.get(m.group(1), 9), -int(m.group(2)), -int(m.group(3))) if m else (9, 0, 0)

    out.sort(key=key)
    return out


list_supported_devices = list_iphones


def _list_appledb_firmwares(identifier: str, *, include_releases: bool, include_betas: bool,
                            limit: int = 40, log: Log = _warn, proxy: str = "") -> list[dict]:
    """Fetch release and/or beta/RC IPSWs for a device from AppleDB."""
    from concurrent.futures import ThreadPoolExecutor
    fam = device_family(identifier)
    prefix = _APPLEDB_PREFIX_BY_FAMILY.get(fam, "iOS;")
    plen = len(prefix)
    window = int(time.monotonic() // 300)
    keys = _appledb_json("index.json", window, proxy)
    if not isinstance(keys, list):
        raise RuntimeError("AppleDB 索引格式错误")
    cands = []
    for k in keys:
        if not isinstance(k, str) or not k.startswith(prefix):
            continue
        build = k[plen:]
        base = build.split("-")[0]
        suffix = build[len(base):].lower()
        if "sim" in suffix or "sdk" in suffix:
            continue
        m = _BUILD_RE.match(base)
        if not m:
            continue
        is_beta_like = int(m.group(3)) >= 5000 or "rc" in suffix or "beta" in suffix
        if (is_beta_like and include_betas) or (not is_beta_like and include_releases):
            cands.append(k)
    cands.sort(key=lambda k: _build_key(k[plen:]), reverse=True)
    cands = cands[:limit]

    def fetch(k):
        try:
            return _appledb_json(f"{quote(k, safe='')}.json", window, proxy)
        except RuntimeError as e:
            log(str(e))
            return None

    out = []
    with ThreadPoolExecutor(max_workers=8) as ex:
        for d in ex.map(fetch, cands):
            if not isinstance(d, dict):
                continue
            is_pre = bool(d.get("beta") or d.get("rc"))
            if is_pre and not include_betas:
                continue
            if not is_pre and not include_releases:
                continue
            ver, bld, sources = d.get("version", ""), d.get("build", ""), d.get("sources")
            if sources is None:
                continue
            if not isinstance(ver, str) or not isinstance(bld, str) or not isinstance(sources, list):
                log(f"AppleDB 固件记录格式错误: {bld}")
                continue
            for src in sources:
                if not isinstance(src, dict) or src.get("type") != "ipsw":
                    continue
                devices, links = src.get("deviceMap"), src.get("links")
                if not isinstance(devices, list) or identifier not in devices or not isinstance(links, list):
                    continue
                links = [link for link in links if isinstance(link, dict)
                         and link.get("active", True) and isinstance(link.get("url"), str) and link["url"]]
                links.sort(key=lambda l: (not l.get("preferred"), not l.get("url", "").startswith("https")))
                if not links:
                    continue
                rec = {
                    "version": ver,
                    "build": bld,
                    "signed": identifier in (d.get("signed") or []) if isinstance(d.get("signed"), list) else bool(d.get("signed")),
                    "size": src.get("size", 0),
                    "url": links[0]["url"],
                    "beta": is_pre or is_beta_firmware(ver, bld),
                    "released": d.get("released", ""),
                }
                if is_pre:
                    rec["kind"] = "RC" if d.get("rc") else "Beta"
                out.append(rec)
                break
    out.sort(key=lambda f: _build_key(f["build"]), reverse=True)
    return out


def list_firmwares(identifier: str, proxy: str = "") -> list[dict]:
    """Release firmwares from ipsw.me (or AppleDB for Watch / devices ipsw.me lacks)."""
    if device_family(identifier) == "Watch":
        return _list_appledb_firmwares(identifier, include_releases=True, include_betas=False, limit=60, proxy=proxy)
    data = _get_json(f"{IPSW_API}/device/{quote(identifier, safe=',')}?type=ipsw", proxy=proxy)
    if not isinstance(data, dict) or not isinstance(data.get("firmwares"), list):
        raise RuntimeError(f"{identifier} 的固件列表格式错误")
    out = []
    for f in data["firmwares"]:
        if not isinstance(f, dict) or not all(isinstance(f.get(k), str) for k in ("version", "buildid", "url")):
            raise RuntimeError(f"{identifier} 的固件记录格式错误")
        ver, bld = f["version"], f["buildid"]
        out.append({
            "version": ver,
            "build": bld,
            "signed": f.get("signed", False),
            "size": f.get("filesize", 0),
            "url": f["url"],
            # ipsw.me normally lists releases only, but be defensive: never KeyError
            "beta": is_beta_firmware(ver, bld),
        })
    return out


# --------------------------------------------------------------------------- beta / RC (appledb)

APPLEDB = f"{APPLEDB_API}/ios"
_BUILD_RE = re.compile(r"^(\d+)([A-Z])(\d+)([a-z]?)")


def _build_key(build: str) -> tuple:
    m = _BUILD_RE.match(build)
    if not m:
        return (0, "", 0, "")
    return (int(m.group(1)), m.group(2), int(m.group(3)), m.group(4))


@lru_cache(maxsize=128)
def _appledb_json(path: str, _five_minute_window: int, proxy: str):
    return _get_json(f"{APPLEDB}/{path}", timeout=60 if path == "index.json" else 30, proxy=proxy)


def list_beta_firmwares(identifier: str, limit: int = 40, log: Log = _warn, proxy: str = "") -> list[dict]:
    """Beta / RC IPSWs for a device, from appledb (ipsw.me only lists releases).

    Only the newest `limit` beta/RC builds are checked (one small JSON each).
    """
    return _list_appledb_firmwares(identifier, include_releases=False, include_betas=True,
                                   limit=limit, log=log, proxy=proxy)


def merge_firmwares(releases: list[dict], betas: list[dict]) -> list[dict]:
    """Newest first, beta builds de-duplicated against releases."""
    known = {f["build"] for f in releases}
    extra = []
    for b in betas:
        if b["build"] not in known:
            extra.append(b)
            known.add(b["build"])
    return sorted(list(releases) + extra, key=lambda f: _build_key(f.get("build", "")), reverse=True)


# --------------------------------------------------------------------------- extraction

@contextmanager
def _atomic_output(path: Path):
    tmp = path.with_name(f".ipcc-{uuid4().hex}.part")
    f = tmp.open("xb")
    try:
        with f:
            yield f
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


@dataclass
class ExtractResult:
    info: dict = field(default_factory=dict)
    out_dir: Path = Path()
    bundles: int = 0
    files: int = 0
    errors: list = field(default_factory=list)
    stats: dict = field(default_factory=dict)


_EXTRACT_IDLE_TIMEOUT = 3600  # compressed images can go a long time between events


@contextmanager
def _helper_stdout(cmd: list[str], res: ExtractResult):
    # Keep stderr separate from JSON lines without blocking on a full second pipe.
    with tempfile.TemporaryDirectory(prefix="ipccx-") as td, tempfile.TemporaryFile() as err:
        env = {**os.environ, "TMPDIR": td, "TMP": td, "TEMP": td}
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err, text=True, encoding="utf-8",
                              errors="replace", env=env, **_popen_kwargs()) as p:
            timed_out = False
            deadline = time.monotonic() + _EXTRACT_IDLE_TIMEOUT
            finished = threading.Event()

            def lines():
                nonlocal deadline
                for line in p.stdout:
                    deadline = time.monotonic() + _EXTRACT_IDLE_TIMEOUT
                    yield line

            def expire():
                nonlocal timed_out
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        if p.poll() is None:
                            timed_out = True
                            p.kill()
                        return
                    if finished.wait(remaining):
                        return

            watchdog = threading.Thread(target=expire, daemon=True)
            watchdog.start()
            try:
                yield lines()
                rc = p.wait()
                if timed_out:
                    raise RuntimeError(f"ipccx 提取超时（{_EXTRACT_IDLE_TIMEOUT} 秒无输出）")
                if rc:
                    size = err.seek(0, os.SEEK_END)
                    err.seek(max(0, size - 8192))
                    detail = err.read().decode("utf-8", "replace").strip()
                    raise RuntimeError((res.errors[-1] if res.errors else detail) or f"ipccx 退出码 {rc}")
            finally:
                finished.set()
                watchdog.join()
                if p.poll() is None:
                    p.kill()


def _detect_carrier_root(source: str, device: str = "") -> str:
    """Pick /System/Library/Carrier Bundles/{iPhone|iPad|Watch} before invoking ipccx."""
    fam = device_family(device)
    if fam in CARRIER_ROOT_BY_FAMILY:
        return CARRIER_ROOT_BY_FAMILY[fam]
    is_url = source.startswith(("http://", "https://"))
    if not is_url:
        p = Path(source)
        if p.is_file():
            try:
                with zipfile.ZipFile(p) as z:
                    if "BuildManifest.plist" in z.namelist():
                        with z.open("BuildManifest.plist") as f:
                            bm = plistlib.load(f)
                        if isinstance(bm, dict):
                            fam = devices_family(bm.get("SupportedProductTypes"))
                            if fam in CARRIER_ROOT_BY_FAMILY:
                                return CARRIER_ROOT_BY_FAMILY[fam]
            except Exception:  # noqa: BLE001 - fall back to filename / runtime discovery
                pass
    name = Path(unquote(urlsplit(source).path)).name if is_url else Path(source).name
    low_name = name.lower()
    if "watch" in low_name and "iphone" not in low_name and "ipad" not in low_name:
        return CARRIER_ROOT_WATCH
    if "ipad" in low_name and "iphone" not in low_name:
        return CARRIER_ROOT_IPAD
    return CARRIER_ROOT_IPHONE


_LS_ENTRY_RE = re.compile(r"^ls\s+(.+?)\s+type=(\d+)\s+id=\d+\s*$")


def _discover_carrier_roots(source: str, proxy: str = "") -> list[str]:
    """List subdirectories/symlinks inside /System/Library/Carrier Bundles via ipccx IPCCX_LS."""
    cmd = [str(helper_path()), "-i", source, "-list"]
    if proxy:
        cmd += ["-proxy", proxy]
    with tempfile.TemporaryDirectory(prefix="ipccx-ls-") as td:
        env = {**os.environ, "TMPDIR": td, "TMP": td, "TEMP": td, "IPCCX_LS": CARRIER_ROOT_BASE}
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           env=env, timeout=300, **_popen_kwargs())
    if r.returncode != 0:
        return []
    roots: list[str] = []
    for line in (r.stderr or "").splitlines():
        m = _LS_ENTRY_RE.match(line.strip())
        if not m:
            continue
        name, ftype = m.group(1).strip(), int(m.group(2))
        # DT_DIR = 4, DT_LNK = 10
        if ftype in (4, 10) and name and not name.startswith(".") and "/" not in name:
            roots.append(f"{CARRIER_ROOT_BASE}/{name}")
    return roots


def _run_extract_once(source: str, out_dir: Path, carrier_root: str, log: Log, proxy: str,
                      names: list[str], progress: Callable[[int, int], None] | None,
                      res_out: ExtractResult | None = None) -> ExtractResult:
    cmd = [str(helper_path()), "-i", source, "-o", str(out_dir), "-root", carrier_root]
    if proxy:
        cmd += ["-proxy", proxy]
    if names:
        cmd += ["-only", ",".join(names)]
    log("运行: " + " ".join(f'"{c}"' if " " in c else c for c in cmd))
    res = res_out if res_out is not None else ExtractResult(out_dir=out_dir)
    total = 0
    done = False
    with _helper_stdout(cmd, res) as stdout:
        for line in stdout:
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                log(line)
                continue
            if not isinstance(ev, dict):
                log(line)
                continue
            kind = ev.get("event")
            if kind == "info":
                res.info = ev["info"]
                i = res.info
                pv, bv = i.get("product_version", ""), i.get("build_version", "")
                devs = i.get("devices") or []
                os_name = device_os_name(devs)
                tag = firmware_tag(pv, bv)
                log(f"固件: {os_name} {pv} ({bv})" + (f"  [{tag}]" if tag else "")
                    + f"  适用机型: {', '.join(devs)}")
                log(f"系统镜像: {i.get('os_image')}")
            elif kind == "status":
                m = ev.get("message", "")
                log("系统镜像已加密(AEA)，正在获取密钥并解密..." if "AEA" in m else m)
            elif kind == "bundles":
                total = ev.get("count", 0)
                if names:
                    total = len(names)
                log(f"镜像中共有 {ev.get('count')} 个运营商 bundle，开始提取...")
            elif kind == "bundle":
                if progress:
                    progress(ev.get("index", 0), total)
            elif kind == "warning":
                log("警告: " + ev.get("message", ""))
            elif kind == "stats":
                res.stats = ev
                log(f"远程读取: {ev.get('requests')} 次请求, 下载 {ev.get('downloaded', 0) / 1048576:.1f} MB"
                    f"（整个固件 {ev.get('ipsw_size', 0) / 1073741824:.2f} GB）")
            elif kind == "done":
                done = True
                res.bundles = ev.get("bundles_extracted", 0)
                res.files = ev.get("files", 0)
                res.errors = ev.get("errors") or []
            elif kind == "error":
                res.errors.append(ev.get("message"))
    if not done:
        raise RuntimeError("ipccx 未返回提取完成事件")
    return res


def extract_bundles(source: str, out_dir: Path, log: Log = _noop, proxy: str = "",
                    only: Iterable[str] | None = None,
                    progress: Callable[[int, int], None] | None = None,
                    device: str = "", root: str = "") -> ExtractResult:
    """Extract /System/Library/Carrier Bundles/<Device>/*.bundle from any IPSW path or URL."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    names = list(only) if only is not None else []
    explicit_root = root.strip()
    queue_roots = [explicit_root] if explicit_root else [_detect_carrier_root(source, device=device)]
    tried: set[str] = set()
    discovered = False
    res: ExtractResult | None = None

    while queue_roots:
        cur_root = queue_roots.pop(0)
        if cur_root in tried:
            continue
        tried.add(cur_root)
        attempt = ExtractResult(out_dir=out_dir)
        try:
            res = _run_extract_once(source, out_dir, cur_root, log, proxy, names, progress, res_out=attempt)
            break
        except RuntimeError as e:
            msg = str(e)
            missing_dir = "carrier bundle directory " in msg and " not found" in msg
            if explicit_root or not missing_dir:
                raise
            # If /System/Library/Carrier Bundles itself does not exist, no device subdir can succeed.
            if "missing: Carrier Bundles" in msg:
                raise RuntimeError(
                    "该固件中不包含运营商配置目录（/System/Library/Carrier Bundles）。"
                    "请确认所选机型为蜂窝版（iPhone / iPad 蜂窝版 / Apple Watch GPS + 蜂窝版）。"
                ) from e
            # 1) Try family inferred from BuildManifest devices reported by ipccx
            fam = devices_family(attempt.info.get("devices"))
            inferred = CARRIER_ROOT_BY_FAMILY.get(fam, "")
            if inferred and inferred not in tried and inferred not in queue_roots:
                log(f"未找到 {cur_root}，按固件适用机型改试 {inferred}...")
                queue_roots.append(inferred)
                continue
            # 2) Dynamically discover any subdirectory under /System/Library/Carrier Bundles
            if not discovered:
                discovered = True
                log(f"未找到 {cur_root}，正在扫描镜像内的 {CARRIER_ROOT_BASE} 目录...")
                found_roots = [r for r in _discover_carrier_roots(source, proxy=proxy) if r not in tried]
                if found_roots:
                    log("自动发现运营商目录: " + ", ".join(found_roots))
                    queue_roots.extend(found_roots)
                    continue
            raise RuntimeError(
                f"固件中未找到可用的运营商配置目录（已尝试: {', '.join(sorted(tried))}）。"
                "请确认所选机型为支持蜂窝网络的设备（iPhone / iPad 蜂窝版 / Apple Watch 蜂窝版）。"
            ) from e
    assert res is not None
    with _atomic_output(out_dir / "_firmware.json") as f:
        f.write(json.dumps(res.info, ensure_ascii=False, indent=2).encode("utf-8"))
    log(f"提取完成: {res.bundles} 个 bundle, {res.files} 个文件, {len(res.errors)} 个警告 -> {out_dir}")
    return res


# --------------------------------------------------------------------------- bundle metadata

SPECIAL_BUNDLES = {
    "OtherKnown": "系统运营商识别数据库（非运营商）",
    "Default": "系统默认兜底配置（非运营商）",
    "Unknown": "未知运营商兜底配置（非运营商）",
}


@dataclass
class Bundle:
    name: str            # e.g. CMCC_cn.bundle
    path: Path
    version: str = ""
    carrier: str = ""
    sims: list[str] = field(default_factory=list)  # ["46000", "310410_GID1-FFFF", ...]

    @property
    def is_special(self) -> bool:
        """System fallback/database bundles, not a real carrier (OtherKnown, Default, Unknown)."""
        return bool(skip_reason(self))

    @property
    def short(self) -> str:
        return self.name[:-7] if self.name.endswith(".bundle") else self.name

    @property
    def has_signatures(self) -> bool:
        try:
            return (self.path / "signatures").is_dir() and any((self.path / "signatures").iterdir())
        except OSError:
            return False

    def matches(self, mcc: str, mnc: str) -> bool:
        mcc = str(mcc).strip() if mcc is not None else ""
        mnc = str(mnc).strip() if mnc is not None else ""
        if not mcc or not mnc:
            return False
        codes = {f"{mcc}{mnc}", f"{mcc}{mnc.zfill(2)}", f"{mcc}{mnc.zfill(3)}"}
        return any(s.split("_")[0] in codes for s in self.sims)

    def search_text(self) -> str:
        return " ".join([self.name, self.carrier, self.version] + list(self.sims)).lower()


def skip_reason(b: Bundle) -> str:
    """Why this bundle must not be flashed. Empty string means it is a real carrier bundle.

    OtherKnown / Default / Unknown ship without carrier.plist and without
    signatures/, so installation_proxy rejects them (校验失败：缺少 carrier.plist).
    """
    if b.short in SPECIAL_BUNDLES:
        return SPECIAL_BUNDLES[b.short]
    if not (b.path / "carrier.plist").is_file():
        return "目录里没有 carrier.plist，不是运营商配置"
    return ""


def _load_plist(p: Path, log: Log) -> dict:
    try:
        if not stat.S_ISREG(p.stat().st_mode) or not p.resolve().is_relative_to(p.parent.resolve()):
            raise ValueError("不是 bundle 内的普通文件")
        with open(p, "rb") as f:
            data = plistlib.load(f)
        if not isinstance(data, dict):
            raise ValueError("plist 顶层应为字典")
        return data
    except FileNotFoundError:
        return {}
    except Exception as e:  # plistlib can report several XML and binary format errors
        log(f"读取 {p} 失败: {str(e) or type(e).__name__}")
        return {}


def scan_bundles(folder: Path, log: Log = _warn) -> list[Bundle]:
    folder = Path(folder)
    out = []
    if not folder.is_dir():
        return out
    root = folder.resolve()
    for d in sorted(folder.iterdir(), key=lambda x: x.name.lower()):
        if not (d.is_dir() and d.name.endswith(".bundle")):
            continue
        if not d.resolve().is_relative_to(root):
            log(f"跳过指向所选目录外的 bundle: {d}")
            continue
        info = _load_plist(d / "Info.plist", log)
        car = _load_plist(d / "carrier.plist", log)
        sims = car.get("SupportedSIMs") or []
        if not isinstance(sims, list):
            sims = [sims]
        name = car.get("CarrierName") or ""
        if not isinstance(name, str):
            name = ""
        short = d.name[:-7]
        if short in SPECIAL_BUNDLES:
            name = "⚠ " + SPECIAL_BUNDLES[short]
        elif not name and not (d / "carrier.plist").exists():
            name = "⚠ 无 carrier.plist（非运营商配置）"
        out.append(Bundle(
            name=d.name, path=d,
            version=str(info.get("CFBundleVersion") or info.get("CFBundleShortVersionString") or ""),
            carrier=name,
            sims=[str(s) for s in sims if isinstance(s, (str, int))],
        ))
    return out


def read_firmware_info(folder: Path, log: Log = _warn) -> dict:
    p = Path(folder) / "_firmware.json"
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            raise ValueError("固件信息应为 JSON 对象")
        return data
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        log(f"读取 {p} 失败: {e}")
        return {}


# --------------------------------------------------------------------------- IPCC packaging

def checked_filename(name: str) -> str:
    """One portable path component, including when processing Windows names on Linux."""
    if (not name or name.endswith((" ", ".")) or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
            or _windows_reserved(name)):
        raise ValueError(f"无效的文件名: {name!r}")
    return name


def make_ipcc(bundle_dir: Path, out_path: Path) -> Path:
    """Zip <X>.bundle as Payload/<X>.bundle/... (the .ipcc format iTunes/3uTools use)."""
    bundle_dir = Path(bundle_dir)
    out_path = Path(out_path)
    if not bundle_dir.is_dir():
        raise NotADirectoryError(str(bundle_dir))
    bundle_root = bundle_dir.resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    output_file = out_path.parent.resolve() / out_path.name
    prefix = f"Payload/{checked_filename(bundle_dir.name)}"

    def walk_error(error: OSError):
        raise error

    with _atomic_output(out_path) as tmp, zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr(zipfile.ZipInfo("Payload/"), b"")
        z.writestr(zipfile.ZipInfo(prefix + "/"), b"")
        for root, dirs, files in os.walk(bundle_dir, onerror=walk_error):
            dirs.sort()
            current_dir = Path(root).resolve()
            rel_root = Path(root).relative_to(bundle_dir).as_posix()
            base = prefix if rel_root == "." else f"{prefix}/{rel_root}"
            for d in dirs:
                if not (Path(root) / d).resolve().is_relative_to(bundle_root):
                    raise ValueError(f"目录指向 bundle 外: {d}")
                z.writestr(zipfile.ZipInfo(f"{base}/{checked_filename(d)}/"), b"")
            for fn in sorted(files):
                src = current_dir / fn
                if fn.endswith(".part") or src == output_file:
                    continue
                if not src.is_file() or not src.resolve().is_relative_to(bundle_root):
                    raise ValueError(f"不是 bundle 内的普通文件: {src}")
                z.write(src, f"{base}/{checked_filename(fn)}")
    return out_path


def ipcc_name(b: Bundle, info: dict) -> str:
    ver = b.version or "0"
    build = info.get("build_version") or ""
    return checked_filename(f"{b.short}_{ver}{'_' + str(build) if build else ''}.ipcc")


def validate_ipcc(path: Path) -> tuple[bool, str]:
    """Packaging sanity check: single Payload/*.bundle, Info.plist present, plists parseable.

    This does NOT verify Apple's signature contents; installation_proxy decides that.
    """
    try:
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            if len(set(names)) != len(names):
                return False, "ZIP 中有重名条目"
            tops = set()
            for entry in z.infolist():
                parts = entry.orig_filename.removesuffix("/").split("/")
                for part in parts:
                    checked_filename(part)
                if stat.S_ISLNK(entry.external_attr >> 16):
                    return False, f"ZIP 中有符号链接: {entry.filename}"
                if entry.filename == "Payload/":
                    continue
                if (parts[0] != "Payload" or len(parts) < 2
                        or (len(parts) == 2 and not entry.is_dir())):
                    return False, f"条目不在 bundle 内: {entry.filename}"
                tops.add(parts[1])
            if len(tops) != 1 or not next(iter(tops)).endswith(".bundle"):
                return False, f"Payload 下应当只有一个 .bundle，实际: {sorted(tops)}"
            b = next(iter(tops))
            if f"Payload/{b}/Info.plist" not in names:
                return False, "缺少 Info.plist"
            bad = z.testzip()
            if bad:
                return False, f"CRC 错误: {bad}"
            for n in names:
                if not n.endswith(".plist"):
                    continue
                try:
                    with z.open(n) as f:
                        plistlib.load(f)
                except Exception as e:  # noqa: BLE001
                    return False, f"{n} 无法解析: {e}"
    except (zipfile.BadZipFile, OSError, ValueError, RuntimeError, EOFError, zlib.error) as e:
        return False, str(e)
    return True, b


def ipcc_warnings(path: Path) -> list[str]:
    """Non-fatal remarks about an IPCC (shown to the user, never block)."""
    w = []
    try:
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
    except zipfile.BadZipFile:
        return ["不是有效的 zip"]
    except OSError as e:
        return [f"无法读取 {path}: {e}"]
    tops = sorted({n.split("/")[1] for n in names
                   if n.startswith("Payload/") and n.count("/") >= 2 and n.split("/")[1]})
    b = tops[0] if tops else ""
    if f"Payload/{b}/carrier.plist" not in names:
        w.append("没有 carrier.plist：这不是普通运营商配置（系统数据库/兜底包），手机会拒绝，不要刷")
    if not any(n.startswith(f"Payload/{b}/signatures/") for n in names):
        w.append("没有 signatures/ 签名目录，iOS 14+ 会拒绝")
    return w


# --------------------------------------------------------------------------- device (pymobiledevice3)

def _pmd3(args: list[str], udid: str = "", timeout: int = 300) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["NO_COLOR"] = "1"
    env["TERM"] = "dumb"
    if udid:
        env["PYMOBILEDEVICE3_UDID"] = udid
    exe = sys.executable
    if exe.lower().endswith("pythonw.exe"):
        cand = exe[:-len("pythonw.exe")] + "python.exe"
        if os.path.exists(cand):
            exe = cand
    try:
        return subprocess.run([exe, "-m", "pymobiledevice3"] + args, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", env=env, timeout=timeout, **_popen_kwargs())
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f"pymobiledevice3 {' '.join(args[:2])} 超时（{timeout} 秒）") from e


def _parse_json(text: str):
    text = re.sub(r"\x1b\[[0-9;]*m", "", text)
    decoder = json.JSONDecoder()
    for m in re.finditer(r"[\[{]", text):
        try:
            return decoder.raw_decode(text, m.start())[0]
        except json.JSONDecodeError:
            continue
    return None


def _pmd3_error(r: subprocess.CompletedProcess, default: str) -> str:
    text = re.sub(r"\x1b\[[0-9;]*m", "", (r.stderr or "") + "\n" + (r.stdout or ""))
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    err = [l for l in lines if "ERROR" in l or "Error" in l or "error" in l]
    msg = (err[-1] if err else (lines[-1] if lines else default))
    low = text.lower()
    if "usbmuxd" in low:
        msg += "\n→ 未连接到 Apple Mobile Device 服务：请安装 iTunes 或 Microsoft Store 的“Apple 设备”，并确认服务已启动"
    elif "pair" in low or "trust" in low or "password" in low:
        msg += "\n→ 请解锁手机，在弹出的“要信任此电脑吗？”中点“信任”，然后重试"
    elif "no device" in low or "not found" in low:
        msg += "\n→ 未检测到手机：请检查数据线并解锁手机"
    return msg


def pmd3_available() -> bool:
    try:
        import importlib.util
        return importlib.util.find_spec("pymobiledevice3") is not None
    except (ImportError, ValueError):
        return False


def list_devices() -> list[dict]:
    """USB devices. Read-only, never triggers a trust prompt."""
    r = _pmd3(["usbmux", "list", "--usb"], timeout=60)
    data = _parse_json(r.stdout)
    if r.returncode or not isinstance(data, list):
        raise RuntimeError(_pmd3_error(r, "无法列出设备"))
    out = []
    for d in data:
        if not isinstance(d, dict):
            raise RuntimeError("设备列表格式错误")
        udid = d.get("UniqueDeviceID") or d.get("Identifier") or d.get("SerialNumber")
        if not isinstance(udid, str) or not udid:
            raise RuntimeError("设备列表缺少 UDID")
        out.append({
            "udid": udid,
            "name": d.get("DeviceName", ""),
            "product": d.get("ProductType", ""),
            "ios": d.get("ProductVersion", ""),
            "build": d.get("BuildVersion", ""),
        })
    return out


# ---------------------------------------------------------------- pairing state

_PAIR_TTL = 15.0
_pair_cache: dict[str, tuple[bool, float]] = {}
_pair_lock = threading.Lock()


def _pair_record_on_disk(udid: str) -> bool:
    """Trusted pairs live here, written by iTunes / Apple Devices."""
    if not udid:
        return False
    try:
        name = checked_filename(f"{udid}.plist")
    except ValueError:
        return False
    paths = []
    if IS_WIN:
        paths.append(Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "Apple" / "Lockdown")
        paths.append(Path(os.environ.get("ALLUSERSPROFILE", r"C:\ProgramData")) / "Apple" / "Lockdown")
    paths += [Path.home() / "Library" / "Lockdown", Path("/var/db/lockdown"), Path("/var/lib/lockdown")]
    for d in paths:
        try:
            if (d / name).is_file():
                return True
        except OSError:
            continue
    return False


class DeviceNotPaired(RuntimeError):
    """The selected device needs to trust this computer."""


def _lockdown_info(udid: str) -> dict:
    r = _pmd3(["lockdown", "info"], udid=udid, timeout=60)
    data = _parse_json(r.stdout)
    if r.returncode or not isinstance(data, dict):
        msg = _pmd3_error(r, "无法读取设备信息（手机需解锁并点“信任此电脑”）")
        detail = ((r.stderr or "") + (r.stdout or "")).lower()
        if "pair" in detail or "trust" in detail:
            raise DeviceNotPaired(msg)
        raise RuntimeError(msg)
    return data


def _pair_status(udid: str, use_cache: bool) -> tuple[bool, dict | None]:
    if use_cache:
        with _pair_lock:
            hit = _pair_cache.get(udid)
            if hit and time.monotonic() - hit[1] < _PAIR_TTL:
                return hit[0], None
    paired = _pair_record_on_disk(udid)
    info = None
    if not paired:
        try:
            info = _lockdown_info(udid)
            paired = True
        except DeviceNotPaired:
            paired = False
    with _pair_lock:
        _pair_cache[udid] = (paired, time.monotonic())
    return paired, info


def device_paired(udid: str, use_cache: bool = True) -> bool:
    """Check the cache, on-disk record, then lockdown info for a trusted device."""
    try:
        return _pair_status(udid, use_cache)[0]
    except (OSError, RuntimeError):
        return False


def pair_device(udid: str) -> bool:
    """Explicitly pair. This is the call that shows "信任此电脑" on the phone."""
    try:
        r = _pmd3(["pair", "trust"], udid=udid, timeout=120)
        if not r.returncode:
            with _pair_lock:
                _pair_cache[udid] = (True, time.monotonic())
        return r.returncode == 0
    except (OSError, RuntimeError):
        return False


def device_info(udid: str, use_cache: bool = True) -> dict:
    """Lockdown info for an already-trusted device.

    Never triggers pairing: an untrusted device gets a clear error instead of a
    trust popup on the phone.
    """
    paired, info = _pair_status(udid, use_cache)
    if not paired:
        raise DeviceNotPaired("手机尚未信任此电脑。请解锁手机，在手机上点一次“信任此电脑”"
                              "（只需一次），然后点“刷新设备”。")
    return info if info is not None else _lockdown_info(udid)


def sim_slots(info: dict) -> list[dict]:
    """Current carrier bundle per SIM/eSIM slot, from lockdown CarrierBundleInfoArray."""
    slots = []
    for i, c in enumerate(info.get("CarrierBundleInfoArray") or []):
        if not isinstance(c, dict):
            continue
        slots.append({
            "slot": i + 1,
            "bundle_id": c.get("CFBundleIdentifier", ""),
            "version": str(c.get("CFBundleVersion", "")),
            "mcc": str(c.get("MCC", "") or ""),
            "mnc": str(c["MNC"]) if c.get("MNC") is not None else "",
            "gid1": str(c.get("GID1", "") or ""),
        })
    if not slots:
        mcc = str(info.get("MobileCountryCode") or info.get("MCC") or "").strip()
        mnc_val = info.get("MobileNetworkCode")
        if mnc_val is None:
            mnc_val = info.get("MNC")
        mnc = str(mnc_val).strip() if mnc_val is not None else ""
        if mcc or mnc:
            slots.append({
                "slot": 1,
                "bundle_id": str(info.get("CarrierBundleIdentifier") or ""),
                "version": str(info.get("CarrierBundleVersion") or ""),
                "mcc": mcc,
                "mnc": mnc,
                "gid1": str(info.get("GID1") or ""),
            })
    return slots


def ipcc_version_text(info: dict) -> str:
    """Short label of the device's current IPCC (carrier bundle) version, for UI / logs.

    All slots on the same version -> "IPCC 73.0"; different -> "IPCC 卡1 73.0 / 卡2 72.0.2";
    no usable slot data -> "IPCC 未读到". Never raises.
    """
    try:
        slots = sim_slots(info) if isinstance(info, dict) else []
    except Exception:  # noqa: BLE001 - a display helper must never break the caller
        slots = []
    seen: list[tuple] = []
    for i, s in enumerate(slots, 1):
        if not isinstance(s, dict):
            continue
        ver = str(s.get("version") or "").strip()
        if not ver:
            continue
        try:
            slot = int(s.get("slot") or i)
        except (TypeError, ValueError):
            slot = i
        seen.append((slot, ver))
    if not seen:
        return "IPCC 未读到"
    if len({v for _, v in seen}) == 1:
        return f"IPCC {seen[0][1]}"
    return "IPCC " + " / ".join(f"卡{n} {v}" for n, v in seen)


def bundle_dir_name(bundle_id: str) -> str:
    """Bundle directory name inside an IPSW for a lockdown bundle id.

    "com.apple.CMCC_cn" -> "CMCC_cn.bundle". Empty string when the id is missing or
    cannot be used as a path component.
    """
    name = bundle_id.strip() if isinstance(bundle_id, str) else ""
    if name.startswith("com.apple."):
        name = name[len("com.apple."):]
    if not name:
        return ""
    try:
        return checked_filename(f"{name}.bundle")
    except ValueError:
        return ""


def install_ipcc(udid: str, ipcc: Path, log: Log = _noop) -> bool:
    """Install one .ipcc via installation_proxy (PackageType=CarrierBundle), like iTunes / 3uTools."""
    r = _pmd3(["apps", "install", str(ipcc)], udid=udid, timeout=600)
    text = re.sub(r"\x1b\[[0-9;]*m", "", (r.stdout or "") + "\n" + (r.stderr or ""))
    reported = False
    for line in text.splitlines():
        line = line.strip()
        if line and ("ERROR" in line or "Error" in line or "succeed" in line or "Stage" in line or "Exception" in line):
            log("  " + line[-300:])
            reported = True
    ok = r.returncode == 0 and "AppInstallError" not in text and "Traceback" not in text
    if not ok and not reported:
        log("  " + _pmd3_error(r, f"pymobiledevice3 退出码 {r.returncode}"))
    return ok


def restart_device(udid: str, timeout: int = 60) -> None:
    """Restart the device via the diagnostics service. Nothing is erased or deleted."""
    r = _pmd3(["diagnostics", "restart"], udid=udid, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(_pmd3_error(r, f"pymobiledevice3 退出码 {r.returncode}"))


def restore_original_ipcc(udid: str, info: dict, proxy: str = "", log: Log = _noop,
                          progress: Callable[[int, int], None] | None = None) -> dict:
    """Re-install the stock carrier bundles that ship inside the device's exact iOS build.

    The phone keeps whichever copy of a carrier bundle has the higher version: the signed
    one inside the iOS image (/System) or a newer installed overlay copy. There is no USB
    way to delete the overlay and the original cannot be read off the phone, so restoring
    means installing the stock bundle of the device's exact build again.

    Never deletes anything on the phone, never uninstalls apps, never erases or resets.
    Returns {"restored": [...], "skipped": [...], "failed": [(name, reason)], "firmware": {...}}.
    """
    if not isinstance(info, dict) or not info:
        info = device_info(udid, use_cache=False)
    result: dict = {"restored": [], "skipped": [], "failed": [], "firmware": {}}

    slots = sim_slots(info) if isinstance(info, dict) else []
    names: list[str] = []
    installed: dict[str, str] = {}
    for s in slots:
        if not isinstance(s, dict):
            continue
        bundle_id = s.get("bundle_id", "")
        name = bundle_dir_name(bundle_id)
        if not name:
            log(f"跳过无法识别的运营商 bundle 标识: {bundle_id!r}")
            continue
        if name in installed:
            continue
        names.append(name)
        installed[name] = str(s.get("version") or "")
    if not names:
        log("未读到卡槽运营商信息，没有可还原的 IPCC。")
        return result

    product = str(info.get("ProductType") or "").strip()
    build = str(info.get("BuildVersion") or "").strip()
    if not product or not build:
        raise RuntimeError("无法读取手机的机型或系统版本号（BuildVersion），无法确定系统原版 IPCC。")
    log(f"需要还原的运营商 bundle: {', '.join(names)}")

    try:
        releases = list_firmwares(product, proxy=proxy)
    except Exception as e:  # noqa: BLE001 - the Beta/RC list may still have the build
        log(f"获取正式版固件列表失败: {e}")
        releases = []
    fw = next((f for f in releases if isinstance(f, dict) and str(f.get("build") or "") == build), None)
    if fw is None:
        log(f"ipsw.me 里没有该版本，正在查 AppleDB...（{build}）")
        try:
            appledb_releases = _list_appledb_firmwares(product, include_releases=True,
                                                       include_betas=False, limit=200,
                                                       log=log, proxy=proxy)
        except Exception as e:  # noqa: BLE001 - the Beta/RC list may still have the build
            log(f"获取 AppleDB 正式版固件列表失败: {e}")
            appledb_releases = []
        fw = next((f for f in appledb_releases
                   if isinstance(f, dict) and str(f.get("build") or "") == build), None)
    if fw is None:
        log(f"正式版固件列表中找不到 {build}，正在尝试 Beta/RC 固件列表...")
        try:
            candidates = merge_firmwares(releases, list_beta_firmwares(product, log=log, proxy=proxy))
        except Exception as e:  # noqa: BLE001
            log(f"获取 Beta/RC 固件列表失败: {e}")
            candidates = releases
        fw = next((f for f in candidates if isinstance(f, dict) and str(f.get("build") or "") == build), None)
    if fw is None:
        raise RuntimeError(
            f"找不到与手机当前系统版本完全一致的固件（{product}，build {build}），无法还原系统原版 IPCC。\n"
            "请改用手机上的 设置 > 通用 > 传输或还原 iPhone > 还原 > 还原网络设置"
            "（不会删除资料，这是苹果官方的可靠还原方式）。"
        )
    url = str(fw.get("url") or "").strip()
    if not url:
        raise RuntimeError(f"固件 {build} 没有可用的下载地址，无法还原系统原版 IPCC。")
    result["firmware"] = dict(fw)
    log(f"系统原版固件: {product} {fw.get('version', '')} ({build})")

    with tempfile.TemporaryDirectory(prefix="ipcc-restore-") as td:
        tmp = Path(td)
        bundles_dir = tmp / "bundles"
        ipcc_dir = tmp / "ipcc"
        extract_bundles(url, bundles_dir, only=names, device=product, proxy=proxy, log=log)
        found = {b.name: b for b in scan_bundles(bundles_dir, log=log)}
        total = len(names)
        for k, name in enumerate(names, 1):
            if progress:
                progress(k, total)
            b = found.get(name)
            if b is None:
                log(f"  ✘ {name}: 该版本固件里没有这个运营商 bundle")
                result["failed"].append((name, "该版本固件里没有这个运营商 bundle"))
                continue
            why = skip_reason(b)
            if why:
                log(f"  ⏭ 跳过 {b.short}：{why}（不是运营商配置）")
                result["skipped"].append(name)
                continue
            current = installed.get(name, "")
            if version_tuple(current) <= version_tuple(b.version):
                log(f"  ⏭ {b.short}: 已是系统原版，无需还原（手机 {current or '未知'} ≤ 系统原版 {b.version}）")
                result["skipped"].append(name)
                continue
            try:
                ipcc = make_ipcc(b.path, ipcc_dir / ipcc_name(b, {}))
                ok, msg = validate_ipcc(ipcc)
                if not ok:
                    raise RuntimeError(msg)
                for w in ipcc_warnings(ipcc):
                    log(f"  提示 {b.short}: {w}")
                if not install_ipcc(udid, ipcc, log=log):
                    raise RuntimeError("手机拒绝或安装出错（详见日志）")
            except Exception as e:  # noqa: BLE001 - one failure never aborts the batch
                log(f"  ✘ {b.short} 还原失败（继续下一个）: {e}")
                result["failed"].append((name, str(e)))
                continue
            log(f"  ✔ 已安装系统原版 {b.short} {b.version}（手机原为 {current or '未知'}）")
            result["restored"].append(name)
    return result


def version_tuple(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v or "")[:4]) or (0,)


# --------------------------------------------------------------------------- firmware IPCC versions

def firmware_bundle_versions(url: str, device: str, names: list[str], proxy: str = "",
                             log: Log = _noop) -> dict[str, str]:
    """Carrier bundle versions of the stock bundles inside an IPSW (partial remote read).

    Returns {bundle_name: version} for the bundles that were found; bundles the firmware
    does not ship are simply absent. Everything is extracted into a TemporaryDirectory,
    so nothing is left on disk. Extraction errors propagate to the caller.
    """
    wanted = [n for n in (names or []) if isinstance(n, str) and n]
    if not wanted:
        return {}
    with tempfile.TemporaryDirectory(prefix="ipcc-fwver-") as td:
        folder = Path(td) / "bundles"
        extract_bundles(url, folder, log=log, proxy=proxy, only=wanted, device=device)
        return {b.name: b.version for b in scan_bundles(folder, log=log) if b.name in wanted}


FW_IPCC_CACHE_VERSION = 2



def _bundle_short(name: str) -> str:
    """File-cache key for a bundle: drop the redundant .bundle suffix."""
    n = str(name or "")
    return n[:-7] if n.endswith(".bundle") else n


def _bundle_full(short: str) -> str:
    s = str(short or "")
    return s if s.endswith(".bundle") else f"{s}.bundle"


def _parse_cache_file(data: object) -> tuple[dict[tuple[str, str, str], str], bool]:
    """Return (values, needs_migrate) from a parsed cache document. Raises ValueError if unusable."""
    if not isinstance(data, dict):
        raise ValueError("root")
    ver = data.get("version")
    values: dict[tuple[str, str, str], str] = {}
    if ver == 1:
        entries = data.get("entries")
        if not isinstance(entries, dict):
            raise ValueError("entries")
        for k, v in entries.items():
            if not isinstance(k, str) or not isinstance(v, str) or not v:
                continue
            parts = k.split("|", 2)
            if len(parts) != 3:
                continue
            values[(parts[0], parts[1], parts[2])] = v
        return values, True
    if ver == FW_IPCC_CACHE_VERSION:
        blob = data.get("data")
        if not isinstance(blob, dict):
            raise ValueError("data")
        for ident, bundles in blob.items():
            if not isinstance(ident, str) or not isinstance(bundles, dict):
                continue
            for short, builds in bundles.items():
                if not isinstance(short, str) or not isinstance(builds, dict):
                    continue
                name = _bundle_full(short)
                for build, ver_s in builds.items():
                    if isinstance(build, str) and isinstance(ver_s, str) and ver_s:
                        values[(ident, build, name)] = ver_s
        return values, False
    raise ValueError("version")


class FirmwareIpccCache:
    """Thread-safe cache of IPCC versions found inside firmwares.

    Key: (identifier, build, bundle_name). Value: non-empty version in memory and
    in the optional JSON file, or "" meaning "tried, unknown / failed" in memory
    only. Names are also marked in flight so two workers never read the same
    bundle of the same firmware twice.
    """

    def __init__(self, path: Path | None = None) -> None:
        self._lock = threading.Lock()
        self._values: dict[tuple[str, str, str], str] = {}
        self._loading: set[tuple[str, str, str]] = set()
        self._saved_keys: set[tuple[str, str, str]] = set()
        self.path = Path(path) if path is not None else None
        if self.path is not None:
            self.load()

    @staticmethod
    def _key(ident: str, build: str, name: str) -> tuple[str, str, str]:
        return (str(ident or ""), str(build or ""), str(name or ""))

    @staticmethod
    def _key_text(key: tuple[str, str, str]) -> str:
        return "|".join(key)

    @staticmethod
    def _parse_key(text: str) -> tuple[str, str, str] | None:
        if not isinstance(text, str):
            return None
        parts = text.split("|", 2)
        if len(parts) != 3:
            return None
        return (parts[0], parts[1], parts[2])

    def load(self) -> None:
        """Load successful entries from `self.path`; corrupt/missing files start empty."""
        if self.path is None:
            return
        values: dict[tuple[str, str, str], str] = {}
        saved: set[tuple[str, str, str]] = set()
        migrate = False
        try:
            raw = self.path.read_text(encoding="utf-8-sig")
        except FileNotFoundError:
            return
        except OSError as e:
            _warn(f"读取固件 IPCC 缓存失败: {e}")
            with self._lock:
                self._values = {}
                self._loading = set()
                self._saved_keys = set()
            return
        try:
            values, migrate = _parse_cache_file(json.loads(raw))
            saved = set(values)
        except (OSError, ValueError, TypeError):
            _warn("固件 IPCC 缓存已损坏，已重置")
            values = {}
            saved = set()
            migrate = False
        with self._lock:
            self._values = values
            self._loading = set()
            self._saved_keys = saved
            if migrate and self.path is not None:
                self._save_locked()

    def save(self) -> None:
        """Atomically write all successful in-memory entries to `self.path`."""
        if self.path is None:
            return
        with self._lock:
            self._save_locked()

    def _file_payload_locked(self) -> dict[str, dict[str, dict[str, str]]]:
        """Group successful entries: model -> bundle (short) -> build -> version."""
        data: dict[str, dict[str, dict[str, str]]] = {}
        for (ident, build, name), ver in self._values.items():
            if not ver:
                continue
            bundles = data.setdefault(ident, {})
            builds = bundles.setdefault(_bundle_short(name), {})
            builds[build] = ver
        return data

    def _save_locked(self) -> None:

        if self.path is None:
            return
        tmp: Path | None = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(prefix=f"{self.path.name}.", suffix=".tmp", dir=str(self.path.parent))
            tmp = Path(tmp_name)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"version": FW_IPCC_CACHE_VERSION, "data": self._file_payload_locked()},
                          f, ensure_ascii=False, separators=(",", ":"))
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
            self._saved_keys = {k for k, v in self._values.items() if v}
        except (OSError, ValueError, TypeError) as e:
            _warn(f"保存固件 IPCC 缓存失败: {e}")
        finally:
            if tmp is not None:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass

    def get(self, ident: str, build: str, name: str) -> str | None:
        """Cached version, or None when this bundle was not read yet."""
        with self._lock:
            return self._values.get(self._key(ident, build, name))

    def put(self, ident: str, build: str, name: str, version: str) -> None:
        with self._lock:
            key = self._key(ident, build, name)
            value = str(version or "")
            self._values[key] = value
            self._loading.discard(key)
            if self.path is not None:
                if value:
                    self._save_locked()
                elif key in self._saved_keys:
                    self._save_locked()

    def put_many(self, entries: Iterable[tuple[str, str, str, str]]) -> None:
        """Set many (ident, build, name, version) values with at most one file write."""
        with self._lock:
            dirty = False
            for ident, build, name, version in entries or []:
                key = self._key(ident, build, name)
                value = str(version or "")
                self._values[key] = value
                self._loading.discard(key)
                if value or key in self._saved_keys:
                    dirty = True
            if self.path is not None and dirty:
                self._save_locked()

    def forget(self, ident: str, builds: Iterable[str], names: Iterable[str]) -> None:
        """Drop memory-only "" markers (tried / unknown) so they can be read again. No file write."""
        build_set = {str(b or "") for b in builds or []}
        name_set = {str(n or "") for n in names or []}
        with self._lock:
            for key in list(self._values):
                if key[0] != str(ident or "") or key[1] not in build_set or key[2] not in name_set:
                    continue
                if self._values.get(key) == "":
                    self._values.pop(key, None)
                    self._saved_keys.discard(key)

    def missing(self, ident: str, build: str, names: Iterable[str]) -> list[str]:
        """Names with no cached value and not currently being read."""
        with self._lock:
            out: list[str] = []
            for n in names or []:
                key = self._key(ident, build, n)
                if key not in self._values and key not in self._loading:
                    out.append(n)
            return out

    def claim(self, ident: str, build: str, names: Iterable[str]) -> list[str]:
        """Atomically mark the missing names as in flight and return them."""
        with self._lock:
            claimed: list[str] = []
            for n in names or []:
                key = self._key(ident, build, n)
                if key in self._values or key in self._loading:
                    continue
                self._loading.add(key)
                claimed.append(n)
            return claimed

    def release(self, ident: str, build: str, names: Iterable[str]) -> None:
        with self._lock:
            for n in names or []:
                self._loading.discard(self._key(ident, build, n))

    def is_loading(self, ident: str, build: str, name: str) -> bool:
        with self._lock:
            return self._key(ident, build, name) in self._loading

    def bundle_names(self, ident: str) -> list[str]:
        """Carrier bundles already cached for this model, in first-seen order."""
        ident_s = str(ident or "")
        out: list[str] = []
        with self._lock:
            for (i, _build, name), ver in self._values.items():
                if i == ident_s and ver and name and name not in out:
                    out.append(name)
        return out

    def clear(self, ident: str | None = None, names: Iterable[str] | None = None) -> None:
        """Clear memory and file entries. ident=None clears all keys."""
        with self._lock:
            if ident is None:
                self._values.clear()
                self._loading.clear()
                self._saved_keys.clear()
            else:
                ident_s = str(ident or "")
                name_set = {str(n or "") for n in names} if names is not None else None
                keys = set(self._values) | self._loading | self._saved_keys
                for key in list(keys):
                    if key[0] != ident_s:
                        continue
                    if name_set is not None and key[2] not in name_set:
                        continue
                    self._values.pop(key, None)
                    self._loading.discard(key)
                    self._saved_keys.discard(key)
            if self.path is not None:
                self._save_locked()


def fw_ipcc_text(names: list[str], versions: dict[str, str | None],
                 loading: set[str] | frozenset = frozenset(), max_names: int = 2) -> str:
    """IPCC suffix for a firmware list entry, without the leading "  |  " separator.

    versions[name] is the bundle version, "" for tried-but-unknown, None when not read yet.
    """
    names = [n for n in (names or []) if isinstance(n, str) and n]
    if not names:
        return ""
    shown = names[:max(1, int(max_names))]
    tail = " …" if len(names) > len(shown) else ""
    vals = [versions.get(n) for n in shown]
    if any(v is None and n in loading for n, v in zip(shown, vals)):
        return "IPCC 读取中" + tail
    if any(v is None for v in vals):
        return "IPCC 待读取" + tail
    if all(v == "" for v in vals):
        return "IPCC 未知" + tail
    if len(set(vals)) == 1:
        return f"IPCC {vals[0]}" + tail
    parts = []
    for n, v in zip(shown, vals):
        short = n[:-len(".bundle")] if n.endswith(".bundle") else n
        parts.append(f"{short} {v or '未知'}")
    return "IPCC " + " / ".join(parts) + tail


def read_firmware_ipcc(cache: FirmwareIpccCache, ident: str, build: str, url: str,
                       names: list[str], proxy: str = "", log: Log = _noop) -> None:
    """Read one firmware's carrier bundle versions into `cache`. Never raises."""
    wanted = [n for n in (names or []) if isinstance(n, str) and n]
    claimed = cache.claim(ident, build, wanted)
    if not claimed:
        return
    try:
        found = firmware_bundle_versions(url, ident, claimed, proxy=proxy, log=log)
        for name in claimed:
            cache.put(ident, build, name, found.get(name, ""))
    except Exception as e:  # noqa: BLE001 - a display helper must never break the caller
        log(f"读取 {build} 的 IPCC 版本失败：{e}")
        for name in claimed:
            cache.put(ident, build, name, "")
    finally:
        cache.release(ident, build, claimed)


# --------------------------------------------------------------------------- online IPCC versions

ONLINE_IPCC_SITE = "carrierexplode.com"
ONLINE_IPCC_API = "https://api.carrierexplode.com/v1/ios/carriers"
ONLINE_IPCC_UA = "IPCC-Tool/1.0.0 (+desktop IPCC tool; firmware IPCC version lookup)"


def _online_get_json(url: str, proxy: str = "", timeout: float = 20) -> dict:
    """GET one JSON object from the public carrier-bundle API (needs a descriptive UA)."""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": ONLINE_IPCC_UA,
                                                   "Accept": "application/json"})
        if proxy:
            p = proxy if "://" in proxy else f"http://{proxy}"
            open_url = urllib.request.build_opener(
                urllib.request.ProxyHandler({"http": p, "https": p})).open
        else:
            open_url = urllib.request.urlopen
        with open_url(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
    except HTTPError:
        raise
    except (URLError, OSError, ValueError, HTTPException) as e:
        raise RuntimeError(f"{ONLINE_IPCC_SITE} 请求失败: {e}") from e
    return data if isinstance(data, dict) else {}


def _version_key(v: str) -> tuple[int, ...]:
    """Numeric tuple for dotted versions; non-numeric parts count as 0."""
    return tuple(int(p) if p.isdigit() else 0 for p in str(v or "").split("."))


def _versions_page_url(base: str, next_url: str, limit: int = 500) -> str:
    """Full URL of the next page, always anchored on our carrier base.

    The API normally returns absolute next URLs already under `base`. If it returns a
    generic pager URL instead, keep its query parameters but reuse our own path so the
    carrier name stays part of every request.
    """
    if next_url.startswith(base):
        return next_url
    params = parse_qsl(urlsplit(next_url).query, keep_blank_values=True)
    if not any(k == "limit" for k, _ in params):
        params.insert(0, ("limit", str(limit)))
    return f"{base}/versions?{urlencode(params)}"


def online_carrier_build_versions(name: str, proxy: str = "", log: Log = _noop, workers: int = 8,
                                  progress: Callable[[int, int], None] | None = None) -> dict[str, str]:
    """Map every iOS build whose firmware ships this carrier bundle to that bundle's version."""
    short = name[:-7] if name.endswith(".bundle") else name
    base = f"{ONLINE_IPCC_API}/{quote(short, safe='')}"
    next_url = base + "/versions?limit=500"
    items: list[dict] = []
    pages = 0
    while next_url and pages < 20:
        pages += 1
        try:
            data = _online_get_json(next_url, proxy=proxy)
        except HTTPError as e:
            if e.code == 404 and pages == 1:
                return {}
            raise RuntimeError(f"{ONLINE_IPCC_SITE} 请求失败: {e}") from e
        page_items = data.get("items")
        if isinstance(page_items, list):
            items.extend(x for x in page_items if isinstance(x, dict))
        nxt = data.get("next")
        next_url = ""
        if isinstance(nxt, dict) and isinstance(nxt.get("url"), str) and nxt["url"]:
            next_url = _versions_page_url(base, nxt["url"])
            if not next_url.startswith(base):
                next_url = ""
    total = len(items)
    versions: dict[str, str] = {}

    def detail(item):
        slug = item.get("slug")
        if not isinstance(slug, str) or not slug:
            return None
        durl = f"{base}/versions/{quote(slug, safe='')}?fields=identity"
        try:
            return item, _online_get_json(durl, proxy=proxy)
        except HTTPError as e:
            raise RuntimeError(f"{ONLINE_IPCC_SITE} 请求失败: {e}") from e

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        futures = [ex.submit(detail, it) for it in items]
        done = 0
        for fut in concurrent.futures.as_completed(futures):
            done += 1
            res = fut.result()
            if progress is not None:
                try:
                    progress(done, total)
                except Exception:  # noqa: BLE001 - a progress callback must never break the fetch
                    pass
            if not res:
                continue
            item, data = res
            version = item.get("version")
            if not isinstance(version, str):
                continue
            shipped = data.get("shipped")
            if not isinstance(shipped, list):
                continue
            for entry in shipped:
                if not isinstance(entry, dict) or entry.get("kind") != "build":
                    continue
                build = entry.get("id")
                if not isinstance(build, str) or not build:
                    continue
                old = versions.get(build)
                if old is None or _version_key(version) > _version_key(old):
                    versions[build] = version
    return versions


class OnlineIpccIndex:
    """Thread-safe, memory-only cache of {carrier: (fetched_monotonic, {build: version})}."""

    def __init__(self, max_age: float = 1800) -> None:
        self.max_age = float(max_age)
        self._lock = threading.Lock()
        self._data: dict[str, tuple[float, dict[str, str]]] = {}

    @staticmethod
    def _short(name: str) -> str:
        n = str(name or "")
        return n[:-7] if n.endswith(".bundle") else n

    def get(self, name: str, proxy: str = "", log: Log = _noop,
            progress: Callable[[int, int], None] | None = None, force: bool = False) -> dict[str, str]:
        key = self._short(name)
        if not force:
            with self._lock:
                hit = self._data.get(key)
                if hit is not None and time.monotonic() - hit[0] < self.max_age:
                    return dict(hit[1])
        data = online_carrier_build_versions(key, proxy=proxy, log=log, progress=progress)
        with self._lock:
            self._data[key] = (time.monotonic(), dict(data))
        return dict(data)

    def invalidate(self, names: Iterable[str] | None = None) -> None:
        with self._lock:
            if names is None:
                self._data.clear()
                return
            for n in names or []:
                self._data.pop(self._short(n), None)


def fill_fw_ipcc_from_online(cache: FirmwareIpccCache, index: OnlineIpccIndex, ident: str,
                             builds: list[str], names: list[str], proxy: str = "", log: Log = _noop,
                             progress: Callable[[str, int, int], None] | None = None,
                             refresh: bool = False) -> tuple[list[str], list[str]]:
    """Fill firmware IPCC versions from the online API. Never raises, never extracts a firmware.

    Normal mode only asks for (build, carrier) pairs that are not cached yet. refresh=True also
    re-checks cached pairs: online values overwrite them, but a cached value (for example one
    read from the firmware earlier) is never replaced by "unknown". A carrier whose request
    failed (network error) is left unmarked so it is retried on the next refresh.
    Returns (builds that now have a version for at least one carrier, builds that still have none).
    """
    wanted = [n for n in (names or []) if isinstance(n, str) and n]
    pairs: list[tuple[str, str]] = []
    claimed: list[tuple[str, str]] = []
    for build in builds or []:
        b = str(build)
        got = cache.claim(ident, b, wanted)
        claimed.extend((b, n) for n in got)
        if refresh:
            pairs.extend((b, n) for n in wanted if n in got or not cache.is_loading(ident, b, n))
        else:
            pairs.extend((b, n) for n in got)
    maps: dict[str, dict[str, str]] = {}
    failed: set[str] = set()
    try:
        for name in dict.fromkeys(n for _b, n in pairs):
            try:
                maps[name] = index.get(
                    name, proxy, log,
                    progress=(lambda d, t, n=name: progress(n, d, t)) if progress else None,
                ) or {}
            except Exception as e:  # noqa: BLE001 - one carrier failing must not break the others
                short = name[:-7] if name.endswith(".bundle") else name
                log(f"从 {ONLINE_IPCC_SITE} 获取 {short} 失败：{e}")
                failed.add(name)
        entries = []
        for build, name in pairs:
            if name in failed:
                continue
            ver = (maps.get(name) or {}).get(build, "") or ""
            old = cache.get(ident, build, name)
            if ver and ver != old:
                entries.append((ident, build, name, ver))  # new, or online corrects the cache
            elif not ver and old is None:
                entries.append((ident, build, name, ""))  # memory-only "not online" marker
        if entries:
            cache.put_many(entries)
    finally:
        for build, name in claimed:
            cache.release(ident, build, [name])
    by_build: dict[str, list[str]] = {}
    for build, name in pairs:
        by_build.setdefault(build, []).append(name)
    found = [b for b, ns in by_build.items() if any((maps.get(n) or {}).get(b) for n in ns)]
    missing = [b for b, ns in by_build.items() if not any(cache.get(ident, b, n) for n in ns)]
    return found, missing
