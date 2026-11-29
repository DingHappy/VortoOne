"""Find the native 0.3.20 dialog and activate its GTK button."""
import json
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


for _ in range(125):
    if phase == "approve":
        try:
            for app in pyatspi.Registry.getDesktop(0):
                if app is None or app.get_process_id() != old_pid:
                    continue
                for dialog in app:
                    if dialog is None or "VortoOne 更新" not in dialog.name:
                        continue
                    nodes = list(tree(dialog))
                    if not any("VortoOne 0.3.20" in (node.name or "") for node in nodes):
                        continue
                    for button in nodes:
                        if (button.name or "").replace("_", "") == "更新并重启":
                            capture("before-update.png")
                            if button.queryAction().doAction(0):
                                print('{"offeredVersion":"0.3.20","confirmed":true}')
                                sys.exit(0)
        except (RuntimeError, LookupError):
            pass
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
