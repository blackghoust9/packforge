"""Interface gráfica (GUI) nativa do Packforge em tkinter (zero dependências externas)."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import queue
import threading
from pathlib import Path

from . import __version__
from .cli import cmd_build, cmd_ci, cmd_init, cmd_repo, detect_project

ALL_FORMATS = ("deb", "rpm", "AppImage", "flatpak", "snap", "exe", "msi", "dmg", "tar.gz", "zip")
DEFAULT_TARGET_OPTIONS = (
    "host",
    "all",
    "linux-amd64",
    "linux-arm64",
    "windows-amd64",
    "macos-arm64",
    "macos-amd64",
)


def default_gui_config(project_dir: Path) -> dict:
    """Carrega packforge.json se existir ou gera um rascunho a partir da detecção."""
    manifest = project_dir / "packforge.json"
    if manifest.is_file():
        return json.loads(manifest.read_text(encoding="utf-8"))
    detected = detect_project(project_dir)
    name = project_dir.resolve().name.lower().replace(" ", "-")
    return {
        "name": name,
        "version": "1.0.0",
        "publisher": "DevTeam",
        "description": f"Aplicação {name} empacotada via packforge",
        "maintainer": "Dev Team <dev@example.com>",
        "license": "MIT",
        "homepage": f"https://example.com/{name}",
        "release_base_url": f"https://github.com/example/{name}/releases/download/v1.0.0",
        "icon": "",
        "gui": False,
        "language": detected["language"],
        "build_cmd": detected["build_cmd"],
        "extra_files": [],
        "signing": {
            "enabled": False,
            "gpg_key_id": "",
            "apple_identity": "",
            "apple_notary_profile": "",
            "win_pfx_path": "",
        },
        "targets": [
            {"os": "linux", "arch": "amd64", "formats": ["deb", "rpm", "AppImage", "flatpak", "snap", "tar.gz"]},
            {"os": "linux", "arch": "arm64", "formats": ["deb", "rpm", "tar.gz"]},
            {"os": "windows", "arch": "amd64", "formats": ["exe", "msi", "zip"]},
            {"os": "macos", "arch": "arm64", "formats": ["dmg", "tar.gz"]},
            {"os": "macos", "arch": "amd64", "formats": ["dmg", "tar.gz"]},
        ],
    }


def launch_gui(initial_path: str = ".") -> None:
    """Abre a janela gráfica do Packforge."""
    import tkinter as tk
    from tkinter import filedialog, messagebox, scrolledtext, ttk

    root = tk.Tk()
    root.title(f"Packforge {__version__} — Empacotador Multi-OS")
    root.geometry("820x680")
    root.minsize(720, 560)

    log_queue: queue.Queue[str] = queue.Queue()
    busy = {"running": False}
    loaded_cfg: dict = {}

    path_var = tk.StringVar(value=str(Path(initial_path).resolve()))
    name_var = tk.StringVar()
    version_var = tk.StringVar()
    publisher_var = tk.StringVar()
    maintainer_var = tk.StringVar()
    license_var = tk.StringVar()
    homepage_var = tk.StringVar()
    release_url_var = tk.StringVar()
    desc_var = tk.StringVar()
    lang_var = tk.StringVar()
    build_cmd_var = tk.StringVar()
    extras_var = tk.StringVar()
    gui_app_var = tk.BooleanVar(value=False)
    target_var = tk.StringVar(value="host")
    sign_var = tk.BooleanVar(value=False)
    repo_var = tk.BooleanVar(value=True)

    main_frame = ttk.Frame(root, padding=12)
    main_frame.pack(fill=tk.BOTH, expand=True)

    # Linha 1: Pasta do projeto
    top_row = ttk.Frame(main_frame)
    top_row.pack(fill=tk.X, pady=(0, 8))
    ttk.Label(top_row, text="Projeto:").pack(side=tk.LEFT)
    ttk.Entry(top_row, textvariable=path_var).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)

    def append_log(msg: str) -> None:
        log_queue.put(msg)

    def load_from_path() -> None:
        nonlocal loaded_cfg
        p = Path(path_var.get().strip() or ".").resolve()
        if not p.is_dir():
            messagebox.showerror("Packforge", f"Pasta não encontrada:\n{p}")
            return
        loaded_cfg = default_gui_config(p)
        name_var.set(str(loaded_cfg.get("name", "")))
        version_var.set(str(loaded_cfg.get("version", "1.0.0")))
        publisher_var.set(str(loaded_cfg.get("publisher", "DevTeam")))
        maintainer_var.set(str(loaded_cfg.get("maintainer", "")))
        license_var.set(str(loaded_cfg.get("license", "MIT")))
        homepage_var.set(str(loaded_cfg.get("homepage", "")))
        release_url_var.set(str(loaded_cfg.get("release_base_url", "")))
        desc_var.set(str(loaded_cfg.get("description", "")))
        lang_var.set(str(loaded_cfg.get("language", "custom")))
        build_cmd_var.set(str(loaded_cfg.get("build_cmd", "")))
        extras_var.set(", ".join(loaded_cfg.get("extra_files", [])))
        gui_app_var.set(bool(loaded_cfg.get("gui", False)))
        status = "carregado de packforge.json" if (p / "packforge.json").is_file() else "detectado automaticamente"
        append_log(f"[info] Projeto '{p.name}' {status} (linguagem: {lang_var.get()}).\n")

    def browse_dir() -> None:
        chosen = filedialog.askdirectory(initialdir=path_var.get() or ".")
        if chosen:
            path_var.set(chosen)
            load_from_path()

    ttk.Button(top_row, text="Procurar...", command=browse_dir).pack(side=tk.LEFT, padx=(0, 4))
    ttk.Button(top_row, text="Carregar / Detectar", command=load_from_path).pack(side=tk.LEFT)

    # Metadados do manifesto
    meta_box = ttk.LabelFrame(main_frame, text="Manifesto (packforge.json)", padding=8)
    meta_box.pack(fill=tk.X, pady=(0, 8))
    meta_box.columnconfigure(1, weight=1)
    meta_box.columnconfigure(3, weight=1)

    fields = [
        ("Nome:", name_var, "Versão:", version_var),
        ("Publicador:", publisher_var, "Licença:", license_var),
        ("Mantenedor:", maintainer_var, "Linguagem:", lang_var),
        ("Homepage:", homepage_var, "URL Release:", release_url_var),
    ]
    for r, (l1, v1, l2, v2) in enumerate(fields):
        ttk.Label(meta_box, text=l1).grid(row=r, column=0, sticky=tk.W, padx=(0, 4), pady=2)
        ttk.Entry(meta_box, textvariable=v1).grid(row=r, column=1, sticky=tk.EW, padx=(0, 10), pady=2)
        ttk.Label(meta_box, text=l2).grid(row=r, column=2, sticky=tk.W, padx=(0, 4), pady=2)
        ttk.Entry(meta_box, textvariable=v2).grid(row=r, column=3, sticky=tk.EW, pady=2)

    ttk.Label(meta_box, text="Descrição:").grid(row=4, column=0, sticky=tk.W, padx=(0, 4), pady=2)
    ttk.Entry(meta_box, textvariable=desc_var).grid(row=4, column=1, columnspan=3, sticky=tk.EW, pady=2)

    ttk.Label(meta_box, text="Build cmd:").grid(row=5, column=0, sticky=tk.W, padx=(0, 4), pady=2)
    ttk.Entry(meta_box, textvariable=build_cmd_var).grid(row=5, column=1, columnspan=3, sticky=tk.EW, pady=2)

    ttk.Label(meta_box, text="Extras (vírgula):").grid(row=6, column=0, sticky=tk.W, padx=(0, 4), pady=2)
    ttk.Entry(meta_box, textvariable=extras_var).grid(row=6, column=1, columnspan=2, sticky=tk.EW, padx=(0, 8), pady=2)
    ttk.Checkbutton(meta_box, text="Aplicação GUI (sem terminal)", variable=gui_app_var).grid(
        row=6, column=3, sticky=tk.W, pady=2
    )

    def save_manifest() -> Path | None:
        p = Path(path_var.get().strip() or ".").resolve()
        if not p.is_dir():
            messagebox.showerror("Packforge", f"Pasta não encontrada:\n{p}")
            return None
        cfg = dict(loaded_cfg or default_gui_config(p))
        cfg["name"] = name_var.get().strip() or p.name.lower()
        cfg["version"] = version_var.get().strip() or "1.0.0"
        cfg["publisher"] = publisher_var.get().strip() or "DevTeam"
        cfg["maintainer"] = maintainer_var.get().strip()
        cfg["license"] = license_var.get().strip() or "MIT"
        cfg["homepage"] = homepage_var.get().strip()
        cfg["release_base_url"] = release_url_var.get().strip()
        cfg["description"] = desc_var.get().strip()
        cfg["language"] = lang_var.get().strip() or "custom"
        cfg["build_cmd"] = build_cmd_var.get().strip()
        cfg["extra_files"] = [x.strip() for x in extras_var.get().split(",") if x.strip()]
        cfg["gui"] = bool(gui_app_var.get())
        manifest = p / "packforge.json"
        manifest.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        append_log(f"[ok] Manifesto salvo em {manifest}\n")
        return manifest

    # Opções e ações
    opts_row = ttk.LabelFrame(main_frame, text="Execução", padding=8)
    opts_row.pack(fill=tk.X, pady=(0, 8))
    ttk.Label(opts_row, text="Alvo:").pack(side=tk.LEFT)
    ttk.Combobox(
        opts_row,
        textvariable=target_var,
        values=DEFAULT_TARGET_OPTIONS,
        width=16,
        state="readonly",
    ).pack(side=tk.LEFT, padx=(4, 12))
    ttk.Checkbutton(opts_row, text="Assinar (--sign)", variable=sign_var).pack(side=tk.LEFT, padx=(0, 10))
    ttk.Checkbutton(opts_row, text="Gerar repositórios/manifestos (--repo)", variable=repo_var).pack(
        side=tk.LEFT
    )

    btn_row = ttk.Frame(main_frame)
    btn_row.pack(fill=tk.X, pady=(0, 8))

    def run_in_bg(label: str, fn) -> None:
        if busy["running"]:
            messagebox.showwarning("Packforge", "Já existe uma tarefa em andamento.")
            return
        busy["running"] = True
        append_log(f"\n>>> {label}\n")

        def worker() -> None:
            buf = io.StringIO()
            try:
                with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                    fn()
            except SystemExit as exc:
                buf.write(f"[saída] código {exc.code}\n")
            except Exception as exc:
                buf.write(f"[erro] {exc}\n")
            finally:
                out = buf.getvalue()
                if out:
                    append_log(out)
                append_log(f"<<< Fim: {label}\n")
                busy["running"] = False

        threading.Thread(target=worker, daemon=True).start()

    ttk.Button(btn_row, text="Salvar packforge.json", command=save_manifest).pack(side=tk.LEFT, padx=(0, 6))
    ttk.Button(
        btn_row,
        text="Inicializar (init)",
        command=lambda: run_in_bg(
            "packforge init",
            lambda: cmd_init(argparse.Namespace(path=path_var.get(), force=True)),
        ),
    ).pack(side=tk.LEFT, padx=(0, 6))
    ttk.Button(
        btn_row,
        text="Compilar & Empacotar",
        command=lambda: (
            save_manifest(),
            run_in_bg(
                f"packforge build --target {target_var.get()}",
                lambda: cmd_build(
                    argparse.Namespace(
                        path=path_var.get(),
                        target=target_var.get(),
                        sign=sign_var.get(),
                        repo=repo_var.get(),
                    )
                ),
            ),
        ),
    ).pack(side=tk.LEFT, padx=(0, 6))
    ttk.Button(
        btn_row,
        text="Gerar Repositórios (repo)",
        command=lambda: run_in_bg(
            "packforge repo",
            lambda: cmd_repo(
                argparse.Namespace(
                    path=path_var.get(),
                    dist="",
                    base_url=release_url_var.get().strip(),
                    sign=sign_var.get(),
                )
            ),
        ),
    ).pack(side=tk.LEFT, padx=(0, 6))
    ttk.Button(
        btn_row,
        text="Gerar CI GitHub Actions",
        command=lambda: run_in_bg(
            "packforge ci",
            lambda: cmd_ci(argparse.Namespace(path=path_var.get())),
        ),
    ).pack(side=tk.LEFT)

    # Console de saída
    log_box = scrolledtext.ScrolledText(main_frame, height=16, font=("Consolas", 9))
    log_box.pack(fill=tk.BOTH, expand=True)

    def poll_logs() -> None:
        while True:
            try:
                chunk = log_queue.get_nowait()
            except queue.Empty:
                break
            log_box.insert(tk.END, chunk)
            log_box.see(tk.END)
        root.after(100, poll_logs)

    load_from_path()
    poll_logs()
    root.mainloop()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="packforge-gui", description="Interface gráfica do Packforge")
    parser.add_argument("--path", default=".", help="Diretório do projeto")
    args = parser.parse_args(argv)
    launch_gui(args.path)


if __name__ == "__main__":
    main()
