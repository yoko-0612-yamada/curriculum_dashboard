"""Select local folders on Windows, then invoke the existing offline exporter."""

from datetime import datetime
import os
from pathlib import Path
import sys

from snapshot import CONFIRMATION, ExportError, local_windows_path


TITLE = "教室引き継ぎ用Excel出力"
HERE = Path(__file__).resolve().parent
STOP_CONFIRMATION = "アプリ・他端末・同期・バックグラウンド処理・CSV編集をすべて停止しました"
ENCODINGS = ("UTF-8", "Windowsの日本語（CP932）")
ENCODING_VALUES = dict(zip(ENCODINGS, ("utf-8-sig", "cp932"), strict=True))


def export_selected(data_dir, output_dir, has_stopped, encoding_choice):
    """Keep platform, write-stop, snapshot and publication checks at their existing boundaries."""
    if not has_stopped:
        raise ExportError("すべての書込みを停止し、確認欄にチェックを入れてください。")
    if not data_dir or not output_dir:
        raise ExportError("元データのフォルダと、出力先のフォルダを選んでください。")
    if encoding_choice not in ENCODING_VALUES:
        raise ExportError("文字コードを確認してください。")

    root = local_windows_path(Path(data_dir))
    output = local_windows_path(Path(output_dir))
    template = local_windows_path(HERE / "approved_template.xlsm")
    if not root.is_dir() or not output.is_dir():
        raise ExportError("元データと出力先には、既にあるローカルフォルダを選んでください。")

    # Import only in the offline program, never from the running dashboard.
    from export_phase113 import export

    now = datetime.now()
    destination = output / f"教室引き継ぎ_{now:%Y-%m-%d_%H-%M-%S}.zip"
    export(root, template, destination, CONFIRMATION, now.date(), ENCODING_VALUES[encoding_choice])
    return destination


def run_window():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    try:
        window = tk.Tk()
    except tk.TclError as error:
        raise RuntimeError("Windowsの出力画面を起動できません。操作手順書の初回準備を確認してください。") from error
    window.title(TITLE)
    window.minsize(590, 340)
    body = ttk.Frame(window, padding=20)
    body.grid(sticky="nsew")
    window.columnconfigure(0, weight=1)
    body.columnconfigure(0, weight=1)

    ttk.Label(body, text=TITLE, font=("Yu Gothic UI", 16, "bold")).grid(sticky="w")
    ttk.Label(
        body,
        text="教室アプリを起動したウィンドウを終了し、関連する書込みを止めてから使います。",
        wraplength=550,
    ).grid(sticky="w", pady=(8, 12))

    source = tk.StringVar()
    destination = tk.StringVar()
    encoding = tk.StringVar(value=ENCODINGS[0])
    stopped = tk.BooleanVar(value=False)
    default_source = HERE.parents[1] / "data"

    def choose(variable, label, initial=None):
        current = variable.get() or (str(initial) if initial and initial.is_dir() else "")
        options = {"parent": window, "mustexist": True, "title": label}
        if current:
            options["initialdir"] = current
        result = filedialog.askdirectory(**options)
        if result:
            variable.set(result)
            stopped.set(False)

    for row, (label, variable, initial) in enumerate(
        (
            ("元データのフォルダ", source, default_source),
            ("出力先のローカルフォルダ", destination, None),
        ),
        2,
    ):
        frame = ttk.LabelFrame(body, text=label, padding=6)
        frame.grid(row=row, column=0, sticky="ew", pady=(0, 8))
        frame.columnconfigure(0, weight=1)
        ttk.Entry(frame, textvariable=variable, state="readonly").grid(row=0, column=0, sticky="ew")
        ttk.Button(
            frame, text="選ぶ",
            command=lambda variable=variable, label=label, initial=initial: choose(variable, label, initial),
        ).grid(row=0, column=1, padx=(8, 0))

    options = ttk.Frame(body)
    options.grid(sticky="w", pady=(0, 6))
    ttk.Label(options, text="文字コード").pack(side="left", padx=(0, 8))
    ttk.Combobox(options, textvariable=encoding, state="readonly", values=ENCODINGS, width=26).pack(side="left")
    ttk.Checkbutton(body, variable=stopped, text=STOP_CONFIRMATION).grid(sticky="w")
    status = tk.StringVar(value="出力先に日付付きのZIPを新規作成します。")
    ttk.Label(body, textvariable=status, wraplength=550).grid(sticky="w", pady=(8, 10))

    def submit():
        button.state(["disabled"])
        status.set("停止状態とデータを検査しています。完了までお待ちください。")
        window.update_idletasks()
        try:
            result = export_selected(source.get(), destination.get(), stopped.get(), encoding.get())
        except ExportError as error:
            stopped.set(False)
            status.set("出力を中止しました。")
            messagebox.showerror(TITLE, str(error), parent=window)
        except ModuleNotFoundError:
            status.set("出力を中止しました。")
            messagebox.showerror(TITLE, "出力に必要なライブラリがありません。操作手順書の初回準備を確認してください。", parent=window)
        except (OSError, ValueError):
            stopped.set(False)
            status.set("出力を中止しました。")
            messagebox.showerror(TITLE, "入出力を完了できませんでした。保存先、空き容量、操作手順書を確認してください。", parent=window)
        else:
            stopped.set(False)
            status.set(f"出力しました。{result.name}")
            messagebox.showinfo(TITLE, f"保存したZIP\n{result}", parent=window)
        finally:
            button.state(["!disabled"])

    button = ttk.Button(body, text="ZIPを出力", command=submit)
    button.grid(sticky="e")
    window.mainloop()


def main():
    if os.name != "nt":
        print("この起動ファイルは教室Windows用です。", file=sys.stderr)
        return 1
    try:
        run_window()
    except ImportError:
        print("Tcl/Tkを含む承認済みPython環境を用意してください。操作手順書を参照してください。", file=sys.stderr)
        return 1
    except RuntimeError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
