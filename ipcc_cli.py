# -*- coding: utf-8 -*-
"""命令行版本。示例:
  python ipcc_cli.py firmwares iPhone14,7
  python ipcc_cli.py firmwares iPhone14,7 --beta
  python ipcc_cli.py extract --device iPhone14,7            (在线, 最新固件)
  python ipcc_cli.py extract iPhone.ipsw -o out\\bundles
  python ipcc_cli.py list out\\bundles --search 46001
  python ipcc_cli.py pack out\\bundles CMCC_cn Unicom_cn -o out\\ipcc
  python ipcc_cli.py devices
  python ipcc_cli.py install out\\bundles CMCC_cn Unicom_cn ChinaTelecom_USIM_cn [--udid XXX]
  python ipcc_cli.py install --auto-sim out\\bundles          (按手机 SIM 自动选择)
  python ipcc_cli.py restart [-y]                            (重启手机)
  python ipcc_cli.py restore [-y]                            (还原为当前系统版本自带的原版 IPCC)
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ipcc_tool import core  # noqa: E402


def pick(bundles, names):
    want = {n.lower().removesuffix(".bundle") for n in names}
    sel = [b for b in bundles if b.short.lower() in want]
    missing = want - {b.short.lower() for b in sel}
    if missing:
        sys.exit(f"找不到: {', '.join(sorted(missing))}")
    return sel


def main():
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure is not None:
        try:
            reconfigure(encoding="utf-8")
        except (OSError, ValueError) as e:
            print(f"无法设置 UTF-8 输出: {e}", file=sys.stderr)
    ap = argparse.ArgumentParser(description="IPCC 提取 & 刷入")
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("firmwares"); f.add_argument("device"); f.add_argument("--beta", action="store_true", help="同时列出 Beta/RC")
    e = sub.add_parser("extract"); e.add_argument("source", nargs="?", help="IPSW 路径或 URL")
    e.add_argument("--device", help="在线: 机型标识, 如 iPhone14,7 / iPad14,2 / Watch7,3"); e.add_argument("--build", help="在线: 版本号或 build, 默认最新")
    e.add_argument("--beta", action="store_true", help="在线: 在 Beta/RC 中查找 (--build 可写 24C5049f)")
    e.add_argument("-o", "--out", default=""); e.add_argument("--proxy", default="")
    e.add_argument("--root", default="", help="镜像内运营商目录，默认自动识别（iPhone / iPad / Watch 等）")
    l = sub.add_parser("list"); l.add_argument("dir"); l.add_argument("--search", default="")
    p = sub.add_parser("pack"); p.add_argument("dir"); p.add_argument("names", nargs="*"); p.add_argument("-o", "--out", default="")
    p.add_argument("--all", action="store_true")
    p.add_argument("--allow-special", action="store_true", help="也打包 OtherKnown/Default/Unknown 等非运营商包（通常无效）")
    sub.add_parser("devices")
    i = sub.add_parser("install"); i.add_argument("dir"); i.add_argument("names", nargs="*")
    i.add_argument("--udid", default=""); i.add_argument("--auto-sim", action="store_true"); i.add_argument("-y", action="store_true")
    i.add_argument("--allow-special", action="store_true")
    r = sub.add_parser("restart"); r.add_argument("--udid", default=""); r.add_argument("-y", action="store_true")
    s = sub.add_parser("restore"); s.add_argument("--udid", default=""); s.add_argument("-y", action="store_true")
    a = ap.parse_args()

    if a.cmd == "firmwares":
        fws = core.list_firmwares(a.device)
        if a.beta:
            fws = core.merge_firmwares(fws, core.list_beta_firmwares(a.device))
        for fw in fws:
            beta = bool(fw.get("beta")) or core.is_beta_firmware(fw.get("version", ""), fw.get("build", ""))
            tag = f"[{fw.get('kind') or 'Beta'}]" if beta else ""
            print(f"{tag:8} {fw.get('version', '?'):16} {fw['build']:10} "
                  f"{'signed' if fw.get('signed') else '      '} {fw['url']}")
    elif a.cmd == "extract":
        src = a.source
        tag = ""
        if src:
            name = unquote(urlsplit(src).path) if src.startswith(("https://", "http://")) else src
            tag = Path(name).stem
        if not src:
            if not a.device:
                sys.exit("需要 IPSW 路径/URL 或 --device")
            fws = core.list_firmwares(a.device, proxy=a.proxy)
            if a.beta:
                fws = core.merge_firmwares(fws, core.list_beta_firmwares(a.device, proxy=a.proxy))
            fw = next((x for x in fws if not a.build or a.build in (x["version"], x["build"])), None)
            if not fw:
                sys.exit("找不到该版本")
            ver = fw["version"].replace(" ", "-").replace("/", "-")
            src, tag = fw["url"], f"{a.device.replace(',', '_')}_{ver}_{fw['build']}"
        out = Path(a.out) if a.out else Path(__file__).resolve().parent / "output" / core.checked_filename(tag) / "bundles"
        last = [-1]

        def prog(k, n):
            pct = int(k * 100 / max(n, 1))
            if pct // 10 != last[0]:
                last[0] = pct // 10
                print(f"  {k}/{n}")
        core.extract_bundles(src, out, log=print, proxy=a.proxy, progress=prog, device=a.device or "", root=a.root)
        skipped = [b.short for b in core.scan_bundles(out) if core.skip_reason(b)]
        if skipped:
            print(f"注意: {len(skipped)} 个系统数据库/兜底包不是运营商配置，刷入无效: {', '.join(skipped)}")
    elif a.cmd == "list":
        terms = a.search.lower().split()
        for b in core.scan_bundles(Path(a.dir)):
            if all(t in b.search_text() for t in terms):
                mark = "⚠ " if core.skip_reason(b) else "   "
                print(f"{mark}{b.short:32} {b.version:8} {b.carrier:20} {','.join(b.sims[:8])}")
    elif a.cmd == "pack":
        bundles = core.scan_bundles(Path(a.dir))
        sel = bundles if a.all else pick(bundles, a.names)
        info = core.read_firmware_info(Path(a.dir))
        out = Path(a.out) if a.out else Path(a.dir).parent / "ipcc"
        todo = []
        for b in sel:
            why = core.skip_reason(b)
            if why and not a.allow_special:
                print(f"SKIP {b.short}: {why}")
                continue
            todo.append(b)
        if not todo:
            sys.exit("没有可打包的运营商配置（选中的都是系统数据库/兜底包）")
        n_ok = 0
        for b in todo:
            try:
                pth = core.make_ipcc(b.path, out / core.ipcc_name(b, info))
                ok, msg = core.validate_ipcc(pth)
            except Exception as e:  # noqa: BLE001
                print(f"BAD {b.short}: {e}")
                continue
            n_ok += ok
            print(("OK  " if ok else "BAD ") + str(pth) + ("" if ok else "  " + msg))
            for w in core.ipcc_warnings(pth):
                print(f"    提示: {w}")
        print(f"{n_ok}/{len(todo)} 打包成功 -> {out}")
        if n_ok != len(todo):
            sys.exit(1)
    elif a.cmd == "devices":
        for d in core.list_devices():
            print(d)
            try:
                info = core.device_info(d["udid"])
            except RuntimeError as e:
                print(f"    {e}")
                continue
            pv, bv = info.get("ProductVersion", ""), info.get("BuildVersion", "")
            os_name = core.device_os_name(info.get("ProductType", ""))
            tag = "  " if core.is_beta_firmware(pv, bv) else ""
            print(f"    {info.get('DeviceName', '')} {os_name} {pv}{tag} ({bv})  |  {core.ipcc_version_text(info)}")
            for s in core.sim_slots(info):
                print("   ", s)
    elif a.cmd == "install":
        devs = core.list_devices()
        if not devs:
            sys.exit("没有找到 USB 设备")
        udid = a.udid or devs[0]["udid"]
        info = core.device_info(udid)
        slots = core.sim_slots(info)
        pv, bv = info.get("ProductVersion", ""), info.get("BuildVersion", "")
        os_name = core.device_os_name(info.get("ProductType", ""))
        tag = "  " if core.is_beta_firmware(pv, bv) else ""
        print(f"设备 {info.get('ProductType')} {os_name} {pv}{tag} ({bv})")
        for s in slots:
            print(f"  卡槽{s['slot']}: {s['bundle_id']} v{s['version']} {s['mcc']}/{s['mnc']}")
        bundles = core.scan_bundles(Path(a.dir))
        avail = [b for b in bundles if a.allow_special or not core.skip_reason(b)]
        sel = pick(avail, a.names) if a.names else []
        if a.auto_sim:
            for s in slots:
                sel += [b for b in avail if s["mcc"] and b.matches(s["mcc"], s["mnc"]) and b not in sel]
        if not sel:
            skipped = [b.short for b in bundles if core.skip_reason(b)]
            extra = f"（{len(skipped)} 个系统数据库/兜底包不是运营商配置，已排除）" if skipped else ""
            sys.exit("没有选择任何运营商" + extra)
        print("将安装: " + ", ".join(f"{b.short} v{b.version}" for b in sel))
        if not a.y and input("继续? [y/N] ").strip().lower() != "y":
            return
        info_fw = core.read_firmware_info(Path(a.dir))
        out = Path(a.dir).parent / "ipcc"
        ok_n, failed = 0, []
        for b in sel:
            try:
                pth = core.make_ipcc(b.path, out / core.ipcc_name(b, info_fw))
                good, msg = core.validate_ipcc(pth)
                if not good:
                    raise RuntimeError(msg)
                for w in core.ipcc_warnings(pth):
                    print(f"  提示: {w}")
                print(f"安装 {pth.name} ...")
                ok = core.install_ipcc(udid, pth, log=print)
            except Exception as e:  # noqa: BLE001
                ok = False
                print(f"  错误: {e}")
            print("  ✔ 已被设备接受" if ok else "  ✘ 失败（继续下一个）")
            ok_n += ok
            if not ok:
                failed.append(b.short)
        print(f"{ok_n}/{len(sel)} 成功" + (f"，失败: {', '.join(failed)}" if failed else "")
              + "。重启手机后到 设置>通用>关于本机>运营商 核对版本号。")
        if failed:
            sys.exit(1)
    elif a.cmd == "restart":
        devs = core.list_devices()
        if not devs:
            sys.exit("没有找到 USB 设备")
        udid = a.udid or devs[0]["udid"]
        if not a.y and input("将重启手机（约离线 1 分钟），未保存的内容会丢失。\n继续? [y/N] ").strip().lower() != "y":
            return
        core.restart_device(udid)
        print("已发送重启指令，手机大约离线 1 分钟后会重新连接。")
    elif a.cmd == "restore":
        devs = core.list_devices()
        if not devs:
            sys.exit("没有找到 USB 设备")
        udid = a.udid or devs[0]["udid"]
        info = core.device_info(udid, use_cache=False)
        pv, bv = info.get("ProductVersion", ""), info.get("BuildVersion", "")
        os_name = core.device_os_name(info.get("ProductType", ""))
        print(f"设备 {info.get('ProductType')} {os_name} {pv} ({bv})  |  {core.ipcc_version_text(info)}")
        for s in core.sim_slots(info):
            print(f"  卡槽{s['slot']}: {s['bundle_id']} v{s['version']} {s['mcc']}/{s['mnc']}")
        if not a.y and input("将把以上运营商配置还原为当前系统版本自带的原版"
                             "（IPCC 会被安装到手机，不会删除任何东西）。\n继续? [y/N] ").strip().lower() != "y":
            return
        res = core.restore_original_ipcc(udid, info, log=print)
        print(f"已还原: {', '.join(res['restored']) or '无'}")
        if res["skipped"]:
            print(f"已是系统原版，无需还原: {', '.join(res['skipped'])}")
        for name, why in res["failed"]:
            print(f"失败: {name}: {why}")
        print("“安装完成”只代表手机收下了文件。请重启手机，再到 设置>通用>关于本机>运营商 核对版本；"
              "若版本仍未回到原版，请在手机上 设置 > 通用 > 传输或还原 iPhone > 还原 > 还原网络设置"
              "（不会删除资料，这是苹果官方的可靠还原方式）。")
        if res["failed"]:
            sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, ValueError) as e:
        sys.exit(f"错误: {e}")
