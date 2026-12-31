#!/usr/bin/env python3
"""QEMU user-process/loadapp regression test (GCC user-memory copy path).

Builds a minimal USRAGENT.BIN from bin/usragent.asm, seeds it on the FAT32
boot volume together with the kernel, then runs `loadapp` in background and
foreground modes.  The agent prints its argv via syscalls and exits, which
exercises CreateProcess -> PrepareUserStack -> __copy_to_user -> user mode
entry/exit.  A broken CR3 switch in __copy_to_user previously crashed the
GCC kernel before the agent could run.
"""
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness import (  # noqa: E402
    HarnessError, QemuMachine, make_newldr_boot_disk, require_tool, ROOT,
    wait_for_boot_background,
)

AGENT_SIZE = 32768  # KMEM_USERAGENT_LENGTH: 4096 * 8 * 8
FORBIDDEN = [
    "INIT ERROR",
    "Fault Error",
    "Exception",
    "BUG:",
    "Create process fail",
    "Load binary module error",
]


def build_user_agent(out):
    nasm = require_tool("nasm")
    raw = out / "usragent.raw"
    subprocess.run(
        [nasm, "-f", "bin", str(ROOT / "bin/usragent.asm"), "-o", str(raw)],
        cwd=ROOT, check=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True)
    data = raw.read_bytes()
    if len(data) > AGENT_SIZE:
        raise HarnessError(f"user agent too large: {len(data)}")
    agent = out / "USRAGENT.BIN"
    agent.write_bytes(data + b"\0" * (AGENT_SIZE - len(data)))
    return agent


def main():
    out = ROOT / "tests/out/qemu_loadapp"
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)

    print("[qemu/loadapp] Building minimal USRAGENT.BIN + boot disk...")
    agent = build_user_agent(out)
    boot_img, _ = make_newldr_boot_disk(
        out / "boot.img", out, files={"USRAGENT.BIN": agent})

    qemu = None
    try:
        print("[qemu/loadapp] Starting QEMU...")
        qemu = QemuMachine(boot_img, data_img=None, workdir=out)
        qemu.wait_for(
            lambda t: "[hellox-cli]" in t and "HelloX [Version" in t,
            timeout=30.0, desc="kernel boot to shell prompt")
        wait_for_boot_background(qemu)
        qemu.wait_quiet(quiet_for=1.0, timeout=8.0)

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

        # Background mode, matching the reported command line. The prompt
        # returns before the agent output, so do not require the prompt to be
        # the last screen line here.
        qemu.send_text("loadapp c:\\ftp\\ftpd.exe &\n")
        qemu.wait_for(
            lambda t: (t.count("c:\\ftp\\ftpd.exe") >= 2 and
                       "[hellox-cli]" in t),
            timeout=10.0, desc="background user agent argv output")
        qemu.wait_quiet(quiet_for=0.5, timeout=5.0)
        if qemu.proc.poll() is not None:
            raise HarnessError(
                f"QEMU exited after background loadapp rc={qemu.proc.returncode}")
        print("[qemu/loadapp] background loadapp user process OK")

        # Foreground mode waits for the user process to exit and returns to
        # the shell prompt.
        fg_text = qemu.run_command("loadapp c:\\ftp\\ftpd.exe",
                                   prompt="[hellox-cli]", timeout=10.0)
        if "c:\\ftp\\ftpd.exe" not in fg_text:
            raise HarnessError(f"foreground agent argv output missing\n{fg_text}")
        if qemu.proc.poll() is not None:
            raise HarnessError(
                f"QEMU exited after foreground loadapp rc={qemu.proc.returncode}")
        print("[qemu/loadapp] foreground loadapp user process OK")

        session = "\n".join(qemu.history)
        for token in FORBIDDEN:
            if token in session:
                raise HarnessError(f"forbidden loadapp output: {token!r}")

        qemu.close()
        qemu = None
    finally:
        if qemu is not None:
            qemu.close()

    boot_img.unlink(missing_ok=True)
    print("[qemu/loadapp] PASS")


if __name__ == "__main__":
    try:
        main()
    except HarnessError as exc:
        print(f"[qemu/loadapp] FAIL: {exc}", file=sys.stderr)
        sys.exit(1)
