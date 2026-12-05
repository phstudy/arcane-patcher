"""The window: a helper around the command line. It only fills in the options of `arcane-patcher doctor` / `build` /
`keystore new`, runs them as the command line does (the same program, with those arguments) and shows their output.
Every check and every build step lives in the command line (doctor.py, patch.py), so the two never disagree. Opens
with `arcane-patcher gui`, or when the program is started without arguments (double-click).

What it shows comes from products.py: the two standard products (Offline, Multiplayer) with their descriptions and
fields; Advanced appears only after "Show advanced", and then only the chosen product's fields.
"""

from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path

from arcane_patcher import products
from arcane_patcher.products import ADVANCED, STANDARD


@dataclass
class Form:
    """What the window holds: the tier, the product and each field's value (products.FIELDS keys: text for paths,
    texts and numbers, bool for flags and switches)."""

    tier: str = STANDARD
    variant: str = "offline"
    values: dict[str, object] = field(default_factory=dict)

    def get(self, key: str):
        f = products.field(key)
        default = True if f.kind == "switch" else False if f.kind == "flag" else ""
        return self.values.get(key, default)


def visible_fields(tier: str, variant: str) -> list[products.Field]:
    """The fields the window shows for a product: exactly the list's."""
    return products.fields(tier, variant)


def default_out(apk: str, variant: str) -> str:
    from arcane_patcher.cli import default_out as cli_default

    return str(cli_default(Path(apk), variant)) if apk else ""


def follow_out(out: str, old_apk: str, old_variant: str, apk: str, variant: str) -> str:
    """The Output field after the APK or the product changes: the name the window filled in (the default for the old
    APK and product, or nothing) follows to the new default; a name the user typed or browsed to stays."""
    if out.strip() and out != default_out(old_apk, old_variant):
        return out
    return default_out(apk, variant)


def program() -> list[str]:
    """How to run the command line: this executable (packaged download) or this Python with the package."""
    return [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, "-m", "arcane_patcher"]


def _options(form: Form) -> list[str]:
    args = [form.variant] if form.tier == STANDARD else [ADVANCED, form.variant]
    for f in visible_fields(form.tier, form.variant):
        value = form.get(f.key)
        if f.kind == "secret":
            continue
        if f.kind == "switch":
            args.append(f.flag if value else "--no-" + f.flag[2:])
        elif f.kind == "flag":
            if value:
                args.append(f.flag)
        elif f.key == "out":
            out = str(value).strip() or default_out(str(form.get("apk")).strip(), form.variant)
            if out:
                args += [f.flag, out]
        elif str(value).strip():
            args += [f.flag, str(value).strip()]
    return args


def doctor_command(form: Form) -> list[str]:
    return [*program(), "doctor", *_options(form)]


def build_command(form: Form) -> list[str]:
    return [*program(), "build", *_options(form)]


def keystore_command(path: str, alias: str) -> list[str]:
    return [*program(), "keystore", "new", "--out", path, "--ks-alias", alias]


def child_env(form: Form) -> dict[str, str]:
    """A secret (the keystore password) reaches the command line through its environment variable, never its
    arguments."""
    env = dict(os.environ)
    for f in visible_fields(form.tier, form.variant):
        if f.kind == "secret" and form.get(f.key):
            env[f.env] = str(form.get(f.key))
    return env


def describe(form: Form) -> str:
    """The text above the fields: the product's description."""
    p = products.product(form.variant if form.tier == STANDARD else "advanced")
    return "\n".join(f"{k}: {v}" for k, v in p.lines())


def run() -> int:  # pragma: no cover - interactive
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    from arcane_patcher.doctor import checks  # noqa: F401  (imported early: a broken install fails here, visibly)

    root = tk.Tk()
    root.title("arcane-patcher")
    root.minsize(780, 600)
    root.geometry("820x720")
    tier = tk.StringVar(value=STANDARD)
    variant = tk.StringVar(value="offline")
    show_advanced = tk.BooleanVar(value=False)
    vars_: dict[str, tk.Variable] = {}
    out_queue: queue.Queue[tuple] = queue.Queue()  # the worker only puts; the main loop's pump does every Tk call
    busy = tk.BooleanVar(value=False)

    frm = ttk.Frame(root, padding=12)
    frm.pack(fill="both", expand=True)
    frm.columnconfigure(0, weight=1)

    top = ttk.Frame(frm)
    top.grid(row=0, column=0, sticky="ew")
    choice = ttk.Frame(top)
    choice.pack(side="left")
    ttk.Radiobutton(choice, text="Offline", value="offline", variable=variant, command=lambda: rebuild()).pack(
        side="left")
    ttk.Radiobutton(choice, text="Multiplayer", value="multi", variable=variant, command=lambda: rebuild()).pack(
        side="left", padx=12)
    # Advanced is opened on purpose: the product above, built with any option (a custom build)
    ttk.Checkbutton(top, text="Advanced (custom build, no published sha256)", variable=show_advanced,
                    command=lambda: (tier.set(ADVANCED if show_advanced.get() else STANDARD), rebuild())).pack(
        side="right")

    desc = ttk.Label(frm, text="", wraplength=740, justify="left")
    desc.grid(row=1, column=0, sticky="ew", pady=(8, 8))
    # the fields scroll in a box of their own height, so the buttons and the log stay on screen (the advanced build
    # has some twenty fields)
    holder = ttk.Frame(frm)
    holder.grid(row=2, column=0, sticky="nsew")
    holder.columnconfigure(0, weight=1)
    holder.rowconfigure(0, weight=1)
    canvas = tk.Canvas(holder, height=300, highlightthickness=0, borderwidth=0)
    scroll = ttk.Scrollbar(holder, orient="vertical", command=canvas.yview)
    canvas.configure(yscrollcommand=scroll.set)
    canvas.grid(row=0, column=0, sticky="nsew")
    scroll.grid(row=0, column=1, sticky="ns")
    fields_box = ttk.Frame(canvas)
    fields_box.columnconfigure(1, weight=1)
    inner = canvas.create_window((0, 0), window=fields_box, anchor="nw")
    fields_box.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
    canvas.bind("<Configure>", lambda e: canvas.itemconfigure(inner, width=e.width))

    def wheel(event):
        canvas.yview_scroll(int(-event.delta / (120 if sys.platform == "win32" else 1)) if event.delta else
                            (1 if event.num == 5 else -1), "units")

    for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
        canvas.bind_all(seq, lambda e: wheel(e) if str(e.widget).startswith(str(canvas)) else None)

    def current() -> Form:
        f = Form(tier.get(), variant.get())
        f.values = {k: (v.get() if isinstance(v, tk.BooleanVar) else v.get()) for k, v in vars_.items()}
        return f

    def browse(f: products.Field) -> None:
        var = vars_[f.key]
        if f.kind == "out":
            p = filedialog.asksaveasfilename(title=f.label, defaultextension=".apk")
        elif f.kind == "path" and messagebox.askyesno(f.label, "A folder? (No: a zip file)"):
            p = filedialog.askdirectory(title=f.label)
        else:
            p = filedialog.askopenfilename(title=f.label)
        if p:
            old = var.get()
            var.set(p)
            if f.key == "apk":
                vars_["out"].set(follow_out(vars_["out"].get(), old, variant.get(), p, variant.get()))

    def create_keystore() -> None:
        """A new keystore with the window's Key alias and Password (no extra prompt windows: Tk on macOS can crash on
        text typed into a short-lived dialog)."""
        alias = (vars_["ks_alias"].get() or "arcane").strip()
        pw = vars_["password"].get()
        if len(pw) < 6:
            messagebox.showinfo("New keystore", "Type a Keystore password of at least 6 characters first, then click "
                                "Create… again. Keep it: updates of your app must be signed with it.")
            return
        p = filedialog.asksaveasfilename(title="New keystore", defaultextension=".keystore",
                                         initialfile="arcane.keystore")
        if not p:
            return
        env = dict(os.environ)
        env[products.field("password").env] = pw
        start(keystore_command(p, alias), env, then=lambda ok: ok and (vars_["keystore"].set(p),
                                                                       vars_["ks_alias"].set(alias)))

    shown = {"variant": variant.get()}  # the product the fields were last built for

    def rebuild() -> None:
        """Show only the chosen product's fields (values typed so far are kept; a filled-in Output name follows the
        product: follow_out)."""
        kept = {k: v.get() for k, v in vars_.items()}
        if "out" in kept and kept.get("apk"):
            kept["out"] = follow_out(kept["out"], kept["apk"], shown["variant"], kept["apk"], variant.get())
        shown["variant"] = variant.get()
        for w in fields_box.winfo_children():
            w.destroy()
        vars_.clear()
        f0 = current()
        desc.config(text=describe(f0))
        canvas.yview_moveto(0)
        row = 0
        for f in visible_fields(f0.tier, f0.variant):
            if f.kind in ("flag", "switch"):
                var = tk.BooleanVar(value=kept.get(f.key, f.kind == "switch"))
                vars_[f.key] = var
                ttk.Checkbutton(fields_box, text=f.label, variable=var).grid(row=row, column=1, sticky="w")
            else:
                var = tk.StringVar(value=kept.get(f.key, ""))
                vars_[f.key] = var
                ttk.Label(fields_box, text=f.label).grid(row=row, column=0, sticky="w", pady=2)
                ttk.Entry(fields_box, textvariable=var, show="*" if f.kind == "secret" else "").grid(
                    row=row, column=1, sticky="ew", pady=2)
                if f.kind in ("file", "path", "out"):
                    bf = ttk.Frame(fields_box)
                    bf.grid(row=row, column=2, sticky="w")
                    ttk.Button(bf, text="Browse…", command=lambda f=f: browse(f)).pack(side="left")
                    if f.key == "keystore":
                        ttk.Button(bf, text="Create…", command=create_keystore).pack(side="left", padx=(4, 0))
            row += 1
            ttk.Label(fields_box, text=f.detail or f.help, wraplength=540, foreground="#555555").grid(
                row=row, column=1, columnspan=2, sticky="w")
            row += 1

    bar = ttk.Frame(frm)
    bar.grid(row=3, column=0, sticky="ew", pady=(6, 4))
    check_btn = ttk.Button(bar, text="Check requirements")
    build_btn = ttk.Button(bar, text="Build")
    check_btn.pack(side="left")
    build_btn.pack(side="left", padx=8)
    status = ttk.Label(bar, text="")
    status.pack(side="left", padx=8)

    log = tk.Text(frm, height=10, wrap="word", font=("TkFixedFont", 10))
    log.grid(row=4, column=0, sticky="nsew")
    frm.rowconfigure(2, weight=1)
    frm.rowconfigure(4, weight=1)
    log.tag_configure("bad", foreground="#b00020")
    log.tag_configure("hint", foreground="#0b5394")
    log.tag_configure("ok", foreground="#1b7f3b")

    def write(line: str) -> None:
        tag = ("bad" if "[missing]" in line or "UNOFFICIAL" in line or line.startswith(("error", "WARNING"))
               else "hint" if line.lstrip().startswith("->") else "ok" if line.startswith("[     ok]") else None)
        log.insert("end", line, tag)
        log.see("end")

    def start(cmd: list[str], env: dict[str, str], then=None) -> None:
        if busy.get():
            return
        busy.set(True)
        for b in (check_btn, build_btn):
            b.state(["disabled"])
        log.delete("1.0", "end")
        status.config(text="running…")

        def work():
            try:
                p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, text=True,
                                     encoding="utf-8", bufsize=1,
                                     **({"creationflags": 0x08000000} if sys.platform == "win32" else {}))
                for line in p.stdout:
                    out_queue.put(("line", line))
                code = p.wait()
            except OSError as e:
                out_queue.put(("line", f"error: {e}\n"))
                code = 1
            out_queue.put(("done", code, then))

        threading.Thread(target=work, daemon=True).start()

    def finish(code: int, then) -> None:
        busy.set(False)
        for b in (check_btn, build_btn):
            b.state(["!disabled"])
        status.config(text="done" if code == 0 else "stopped: see the hints above")
        if then:
            then(code == 0)

    def pump():
        try:
            while True:
                item = out_queue.get_nowait()
                if item[0] == "line":
                    write(item[1])
                else:
                    finish(item[1], item[2])
        except queue.Empty:
            pass
        root.after(80, pump)

    def on_check():
        f = current()
        start(doctor_command(f), child_env(f))

    def on_build():
        f = current()
        if not str(f.get("apk")).strip():
            messagebox.showinfo("arcane-patcher", "Choose your game APK first.")
            return
        start(build_command(f), child_env(f))

    check_btn.config(command=on_check)
    build_btn.config(command=on_build)
    rebuild()
    pump()
    root.after(100, on_check)  # show what is missing right away
    root.mainloop()
    return 0
