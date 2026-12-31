#!/usr/bin/env python3
"""QEMU network scenario test for the GCC kernel (e1000 + lwIP + SSH shell).

Boots through FAT32/newldr with an explicit QEMU e1000 NIC and user-mode
network backend, verifies the e1000 driver registers g1000_if_0 with the
configured MAC, acquires a DHCP lease, configures a static IPv4 address via
the network shell application, exercises loopback and gateway ping, and
checks that the SSH shell command is present in the build.
"""
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness import (  # noqa: E402
    HarnessError, QemuMachine, make_newldr_boot_disk, ROOT,
    wait_for_boot_background,
)

FORBIDDEN = [
    "INIT ERROR",
    "Fault Error",
    "Exception",
    "BUG:",
    "could not open logging file",
]


def main():
    out = ROOT / "tests/out/qemu_network"
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)

    print("[qemu/network] Building FAT32/newldr boot disk...")
    boot_img, _ = make_newldr_boot_disk(out / "boot.img", out)

    extra_args = [
        "-netdev", "user,id=net0",
        "-device", "e1000,netdev=net0,mac=52:54:00:12:34:56",
    ]

    qemu = None
    try:
        print("[qemu/network] Starting QEMU with e1000 NIC...")
        qemu = QemuMachine(boot_img, data_img=None, workdir=out,
                           extra_args=extra_args)
        qemu.wait_for(
            lambda t: "[hellox-cli]" in t and "HelloX [Version" in t,
            timeout=30.0, desc="kernel boot to shell prompt")

        print("[qemu/network] Waiting for e1000 driver/interface registration...")
        qemu.wait_for_history(
            lambda h: "Add interface[name:g1000_if_0" in h,
            timeout=20.0, desc="e1000 interface registration")
        session = "\n".join(qemu.history)
        for token in ("Init [lwip_IP] OK.",
                      "Add interface[name:g1000_if_0"):
            if token not in session:
                raise HarnessError(f"missing network boot marker: {token!r}")
        for token in FORBIDDEN:
            if token in session:
                raise HarnessError(f"forbidden boot output: {token!r}")
        print("[qemu/network] e1000 + lwIP initialization OK")

        wait_for_boot_background(qemu)
        qemu.wait_quiet(quiet_for=1.0, timeout=10.0)

        cleared = False
        for _ in range(3):
            qemu.send_text("\n")
            time.sleep(0.2)
            try:
                qemu.run_command("cls", prompt="[hellox-cli]", timeout=3.0)
                cleared = True
                break
            except HarnessError:
                pass
        if not cleared:
            raise HarnessError("shell did not respond to 'cls'")

        help_text = qemu.run_command("help", prompt="[hellox-cli]", timeout=5.0)
        for cmd in ("network", "ssh"):
            if cmd not in help_text:
                raise HarnessError(f"help output missing {cmd!r}\n{help_text}")
        print("[qemu/network] network + ssh shell commands present OK")

        qemu.run_command("network", prompt="[network_view]", timeout=5.0)
        iflist = qemu.run_command("iflist", prompt="[network_view]", timeout=5.0)
        if "Inetface name : g0" not in iflist or "g1000_if_0" not in iflist:
            raise HarnessError(f"iflist output unexpected\n{iflist}")

        showgif = qemu.run_command("showgif", prompt="[network_view]", timeout=5.0)
        if "g1000_if_0" not in showgif or "up" not in showgif:
            raise HarnessError(f"showgif output unexpected\n{showgif}")

        # The driver must acquire a DHCP lease automatically after link-up.
        dhcp_text = ""
        deadline = time.monotonic() + 12.0
        while time.monotonic() < deadline:
            dhcp_text = qemu.run_command(
                "showgif 1", prompt="[network_view]", timeout=5.0)
            if "ip addr/mask: 10.0.2.15/255.255.255.0" in dhcp_text:
                break
            time.sleep(0.5)
        else:
            raise HarnessError(
                f"gif1 did not acquire DHCP address\n{dhcp_text}")
        for token in ("hard addr: [52-54-00-12-34-56]",
                      "ip addr/mask: 10.0.2.15/255.255.255.0",
                      "gateway: 10.0.2.2"):
            if token not in dhcp_text:
                raise HarnessError(f"showgif 1 missing {token!r}\n{dhcp_text}")
        print("[qemu/network] e1000 MAC + DHCP lease OK")

        loop_text = qemu.run_command(
            "ping /c 1 127.0.0.1", prompt="[network_view]", timeout=15.0)
        if ("Reply from 127.0.0.1" not in loop_text or
                "received = 1" not in loop_text):
            raise HarnessError(f"loopback ping failed\n{loop_text}")
        print("[qemu/network] loopback ping OK")

        set_text = qemu.run_command(
            "setgif 1 /a 10.0.2.15 /m 255.255.255.0 /g 10.0.2.2",
            prompt="[network_view]", timeout=5.0)
        if "set genif addr ok." not in set_text:
            raise HarnessError(f"setgif failed\n{set_text}")

        iflist = qemu.run_command("iflist", prompt="[network_view]", timeout=5.0)
        for addr in ("10.0.2.15", "255.255.255.0", "10.0.2.2"):
            if addr not in iflist:
                raise HarnessError(f"iflist missing IPv4 config {addr}\n{iflist}")

        ping_text = qemu.run_command(
            "ping /c 1 10.0.2.2", prompt="[network_view]", timeout=15.0)
        if ("Reply from 10.0.2.2" not in ping_text or
                "received = 1" not in ping_text):
            raise HarnessError(f"gateway ping failed\n{ping_text}")

        qemu.run_command("exit", prompt="[hellox-cli]", timeout=5.0)
        print("[qemu/network] e1000 static IPv4 + gateway ping path OK")

        session = "\n".join(qemu.history)
        for token in FORBIDDEN:
            if token in session:
                raise HarnessError(f"fatal marker seen: {token!r}")

        qemu.close()
        qemu = None
    finally:
        if qemu is not None:
            qemu.close()

    boot_img.unlink(missing_ok=True)
    print("[qemu/network] PASS")


if __name__ == "__main__":
    try:
        main()
    except HarnessError as exc:
        print(f"[qemu/network] FAIL: {exc}", file=sys.stderr)
        sys.exit(1)
