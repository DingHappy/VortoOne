"""Find the native 0.3.23 dialog and activate its GTK button."""
import json
import re
import subprocess
import sys
import time

import pyatspi

phase, old_pid, evidence = sys.argv[1:]
old_pid = int(old_pid)


def tree(node, depth=5):
    yield node
    if depth:
        for child in node:
            if child is not None:
                yield from tree(child, depth - 1)


def capture(name):
    subprocess.run(["scrot", "--overwrite", f"{evidence}/{name}"], check=True, timeout=8)


def is_offer(text):
    return bool(re.search(r"(?<![\d.])0\.3\.23(?![\d.])", text))


def report_public_offer():
    capture("public-update-offer.png")
    print('{"offeredVersion":"0.3.23","confirmed":false}')
    sys.exit(0)


for _ in range(125):
    if phase in {"approve", "offer"}:
        try:
            for app in pyatspi.Registry.getDesktop(0):
                if app is None or app.get_process_id() != old_pid:
                    continue
                for dialog in app:
                    if dialog is None or "VortoOne 更新" not in dialog.name:
                        continue
                    nodes = list(tree(dialog))
                    if not any(is_offer(node.name or "") for node in nodes):
                        continue
                    if phase == "offer":
                        report_public_offer()
                    for button in nodes:
                        if (button.name or "").replace("_", "") == "更新并重启":
                            capture("before-update.png")
                            if button.queryAction().doAction(0):
                                print('{"offeredVersion":"0.3.23","confirmed":true}')
                                sys.exit(0)
        except (RuntimeError, LookupError):
            pass
        # Some Gtk dialogs are not exported via the accessibility bus inside Xvfb.
        for line in subprocess.check_output(["wmctrl", "-lG"], text=True).splitlines():
            fields = line.split(maxsplit=7)
            if len(fields) < 8 or fields[7].strip() != "VortoOne 更新":
                continue
            wid = fields[0]
            subprocess.run(["scrot", "--overwrite", f"{evidence}/before-update.png"], check=True)
            subprocess.run(["import", "-window", wid, f"{evidence}/dialog.png"], check=True, timeout=10)
            image = f"{evidence}/dialog.png"
            dialog_text = subprocess.check_output(["tesseract", image, "stdout", "--psm", "11"], text=True)
            if not is_offer(dialog_text):
                continue
            if phase == "offer":
                report_public_offer()
            width, height = map(int, subprocess.check_output(["identify", "-format", "%w %h", image], text=True).split())
            subprocess.run(["xdotool", "mousemove", "--window", wid, str(width // 4), str(height - 17), "click", "1"], check=True)
            print('{"offeredVersion":"0.3.23","confirmed":true}')
            sys.exit(0)
    else:
        windows = subprocess.check_output(["wmctrl", "-lp"], text=True)
        for line in windows.splitlines():
            fields = line.split(maxsplit=4)
            if len(fields) != 5 or not fields[2].isdigit():
                continue
            new_pid = int(fields[2])
            title = fields[4]
            if new_pid != old_pid and "VortoOne" in title and "更新" not in title:
                try:
                    exe = subprocess.check_output(["readlink", f"/proc/{new_pid}/exe"], text=True).strip()
                except subprocess.CalledProcessError:
                    continue
                if exe == "/usr/bin/vortoone":
                    capture("after-update.png")
                    print(json.dumps({"visibleWindow": True, "pid": new_pid, "title": title}))
                    sys.exit(0)
    time.sleep(1)
capture(f"timeout-{phase}.png")
raise RuntimeError(f"No matching VortoOne window for {phase}")
