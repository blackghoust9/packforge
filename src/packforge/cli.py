"""Interface CLI principal do Packforge (init, build, repo, ci)."""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

from .packagers import (
    package_appimage,
    package_archive,
    package_deb,
    package_dmg,
    package_flatpak,
    package_rpm,
    package_snap,
    package_windows_exe,
    package_windows_msi,
)
from .publishers import generate_all_repositories
from .signer import generate_checksums, sign_binary, sign_package


def _rust_target_for(target_os: str, target_arch: str) -> str:
    if target_os == "windows" and target_arch == "amd64":
        return "x86_64-pc-windows-msvc" if platform.system().lower() == "windows" else "x86_64-pc-windows-gnu"
    return {
        ("linux", "amd64"): "x86_64-unknown-linux-gnu",
        ("linux", "arm64"): "aarch64-unknown-linux-gnu",
        ("windows", "arm64"): "aarch64-pc-windows-msvc",
        ("macos", "amd64"): "x86_64-apple-darwin",
        ("macos", "arm64"): "aarch64-apple-darwin",
    }.get((target_os, target_arch), "")


def detect_project(src_dir: Path) -> dict[str, str]:
    """Detecta automaticamente a linguagem e o comando de build do projeto."""
    name = src_dir.resolve().name.lower().replace(" ", "-")
    if (src_dir / "go.mod").exists():
        return {"language": "go", "build_cmd": "go build -ldflags='-s -w' -o {out} ."}
    if (src_dir / "Cargo.toml").exists():
        return {"language": "rust", "build_cmd": "cargo build --release --target {rust_target}"}
    if (src_dir / "pyproject.toml").exists() or (src_dir / "requirements.txt").exists():
        entry = "main.py" if (src_dir / "main.py").exists() else f"{name}.py"
        return {
            "language": "python",
            "build_cmd": f"pyinstaller --onefile --clean --distpath {{out_dir}} --name {{name}} {entry}",
        }
    if (src_dir / "package.json").exists():
        return {
            "language": "node",
            "build_cmd": "npx @yao-pkg/pkg . --targets {pkg_target} --output {out}",
        }
    if (src_dir / "CMakeLists.txt").exists():
        return {
            "language": "cmake",
            "build_cmd": "cmake -B build -DCMAKE_BUILD_TYPE=Release && cmake --build build --config Release",
        }
    return {"language": "custom", "build_cmd": "make"}


def cmd_init(args: argparse.Namespace) -> None:
    """Cria o manifesto packforge.json no diretório do projeto."""
    src_dir = Path(args.path).resolve()
    manifest_path = src_dir / "packforge.json"

    if manifest_path.exists() and not args.force:
        print(f"[erro] {manifest_path} já existe. Use --force para sobrescrever.")
        sys.exit(1)

    detected = detect_project(src_dir)
    project_name = src_dir.name.lower().replace(" ", "-")

    config = {
        "name": project_name,
        "version": "1.0.0",
        "publisher": "DevTeam",
        "description": f"Aplicação {project_name} empacotada via packforge",
        "maintainer": "Dev Team <dev@example.com>",
        "license": "MIT",
        "homepage": f"https://example.com/{project_name}",
        "release_base_url": f"https://github.com/example/{project_name}/releases/download/v1.0.0",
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

    manifest_path.write_text(
        json.dumps(config, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"[ok] Manifesto criado em {manifest_path} (linguagem: {detected['language']})")


def compile_binary(
    config: dict, target_os: str, target_arch: str, src_dir: Path, build_dir: Path
) -> Path:
    """Compila o código-fonte para um binário executável do sistema/arquitetura alvo."""
    name = config["name"]
    ext = ".exe" if target_os == "windows" else ""
    out_dir = build_dir / f"{target_os}-{target_arch}"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_bin = out_dir / f"{name}{ext}"

    env = os.environ.copy()
    lang = config.get("language", "custom")

    if lang == "go":
        env["GOOS"] = "darwin" if target_os == "macos" else target_os
        env["GOARCH"] = target_arch
        env["CGO_ENABLED"] = "0"

    rust_target = _rust_target_for(target_os, target_arch)
    pkg_os = "macos" if target_os == "macos" else target_os
    pkg_arch = "x64" if target_arch == "amd64" else target_arch
    pkg_target = f"node20-{pkg_os}-{pkg_arch}"

    cmd = config["build_cmd"].format(
        out=str(out_bin),
        out_dir=str(out_dir),
        name=name,
        os=target_os,
        arch=target_arch,
        rust_target=rust_target,
        pkg_target=pkg_target,
    )

    print(f" -> Compilando [{target_os}/{target_arch}]: {cmd}")
    subprocess.run(cmd, shell=True, cwd=src_dir, env=env, check=True)

    if not out_bin.exists() and lang == "rust":
        for candidate in (
            src_dir / "target" / rust_target / "release" / f"{name}{ext}",
            src_dir / "target" / "release" / f"{name}{ext}",
        ):
            if candidate.exists():
                shutil.copy2(candidate, out_bin)
                break

    if not out_bin.exists():
        raise FileNotFoundError(f"Binário esperado não encontrado após compilação: {out_bin}")

    if target_os != "windows":
        out_bin.chmod(0o755)

    return out_bin


def cmd_build(args: argparse.Namespace) -> None:
    """Executa compilação, assinatura e empacotamento para os alvos configurados."""
    src_dir = Path(args.path).resolve()
    manifest_path = src_dir / "packforge.json"

    if not manifest_path.exists():
        print("[erro] packforge.json não encontrado. Execute 'packforge init' primeiro.")
        sys.exit(1)

    config = json.loads(manifest_path.read_text(encoding="utf-8"))
    if args.sign:
        config.setdefault("signing", {})["enabled"] = True

    signing_cfg = config.get("signing", {})
    dist_dir = src_dir / "dist"
    build_dir = src_dir / ".packforge-build"
    dist_dir.mkdir(exist_ok=True)
    build_dir.mkdir(exist_ok=True)

    host_os = {"linux": "linux", "windows": "windows", "darwin": "macos"}.get(
        platform.system().lower(), "linux"
    )
    targets = config["targets"]

    if args.target != "all":
        if args.target == "host":
            targets = [t for t in targets if t["os"] == host_os]
        else:
            t_os, t_arch = args.target.split("-", 1)
            targets = [t for t in targets if t["os"] == t_os and t["arch"] == t_arch]

    artifacts: list[Path] = []
    for target in targets:
        t_os, t_arch = target["os"], target["arch"]
        tag = f"{t_os}_{t_arch}"
        print(f"\n=== Alvo: {t_os} ({t_arch}) ===")

        try:
            bin_path = compile_binary(config, t_os, t_arch, src_dir, build_dir)
            sign_binary(bin_path, t_os, signing_cfg)
        except Exception as exc:
            print(f" [aviso] Falha ao compilar/assinar {tag}: {exc}")
            continue

        for fmt in target["formats"]:
            try:
                if fmt in ("tar.gz", "zip"):
                    pkg = package_archive(fmt, config, bin_path, src_dir, dist_dir, tag)
                elif fmt == "deb":
                    pkg = package_deb(config, bin_path, src_dir, dist_dir, t_arch)
                elif fmt == "rpm":
                    pkg = package_rpm(config, bin_path, src_dir, dist_dir, t_arch)
                elif fmt.lower() == "appimage":
                    pkg = package_appimage(config, bin_path, src_dir, dist_dir, t_arch)
                elif fmt == "flatpak":
                    pkg = package_flatpak(config, bin_path, src_dir, dist_dir, t_arch)
                elif fmt == "snap":
                    pkg = package_snap(config, bin_path, src_dir, dist_dir, t_arch)
                elif fmt == "dmg":
                    pkg = package_dmg(config, bin_path, src_dir, dist_dir, t_arch)
                elif fmt == "exe":
                    pkg = package_windows_exe(config, bin_path, src_dir, dist_dir, t_arch)
                elif fmt == "msi":
                    pkg = package_windows_msi(config, bin_path, src_dir, dist_dir, t_arch)
                else:
                    print(f" [aviso] Formato desconhecido: {fmt}")
                    continue

                sign_package(pkg, fmt.lower(), signing_cfg)
                artifacts.append(pkg)
                print(f" [ok] Pacote gerado: {pkg.relative_to(src_dir)}")
            except Exception as exc:
                print(f" [aviso] Pacote '{fmt}' ignorado neste host: {exc}")

    generate_checksums(dist_dir, artifacts, signing_cfg)
    if args.repo:
        generate_all_repositories(config, dist_dir, signing_cfg)

    shutil.rmtree(build_dir, ignore_errors=True)
    print(f"\nConcluído. {len(artifacts)} pacote(s) disponível(is) em {dist_dir}/")


def cmd_repo(args: argparse.Namespace) -> None:
    """Gera índices APT/YUM e manifestos Homebrew/Winget a partir dos pacotes em dist/."""
    src_dir = Path(args.path).resolve()
    manifest_path = src_dir / "packforge.json"

    if not manifest_path.exists():
        print("[erro] packforge.json não encontrado.")
        sys.exit(1)

    config = json.loads(manifest_path.read_text(encoding="utf-8"))
    if args.base_url:
        config["release_base_url"] = args.base_url
    if args.sign:
        config.setdefault("signing", {})["enabled"] = True

    dist_dir = Path(args.dist).resolve() if args.dist else (src_dir / "dist")
    if not dist_dir.exists():
        print(f"[erro] Diretório de artefatos não encontrado: {dist_dir}")
        sys.exit(1)

    generate_all_repositories(config, dist_dir, config.get("signing", {}))


def cmd_ci(args: argparse.Namespace) -> None:
    """Gera workflow GitHub Actions multi-OS com assinatura e publicação de repositórios."""
    src_dir = Path(args.path).resolve()
    wf_dir = src_dir / ".github" / "workflows"
    wf_dir.mkdir(parents=True, exist_ok=True)
    wf_file = wf_dir / "packforge-release.yml"

    workflow_yaml = """name: Multi-OS Signed Package & Repo Release

on:
  push:
    tags:
      - 'v*'
  workflow_dispatch:

jobs:
  build-packages:
    strategy:
      fail-fast: false
      matrix:
        include:
          - os: ubuntu-latest
            target: linux-amd64
          - os: windows-latest
            target: windows-amd64
          - os: macos-latest
            target: macos-arm64
          - os: macos-13
            target: macos-amd64

    runs-on: ${{ matrix.os }}

    steps:
      - name: Checkout do código-fonte
        uses: actions/checkout@v4

      - name: Configurar Python
        uses: actions/setup-python@v5
        with:
          python-version: '3.11'

      - name: Instalar dependências Linux (.rpm e .AppImage)
        if: runner.os == 'Linux'
        run: |
          sudo apt-get update && sudo apt-get install -y rpm libfuse2
          curl -fsSL -o /usr/local/bin/appimagetool https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage
          chmod +x /usr/local/bin/appimagetool

      - name: Instalar dependências Windows (NSIS)
        if: runner.os == 'Windows'
        run: choco install nsis -y

      - name: Importar chave GPG (se configurada)
        if: env.GPG_PRIVATE_KEY != ''
        env:
          GPG_PRIVATE_KEY: ${{ secrets.GPG_PRIVATE_KEY }}
        run: echo "$GPG_PRIVATE_KEY" | gpg --batch --import

      - name: Instalar packforge e empacotar
        env:
          GPG_KEY_ID: ${{ secrets.GPG_KEY_ID }}
          GPG_PASSPHRASE: ${{ secrets.GPG_PASSPHRASE }}
          APPLE_SIGN_IDENTITY: ${{ secrets.APPLE_SIGN_IDENTITY }}
          APPLE_NOTARY_PROFILE: ${{ secrets.APPLE_NOTARY_PROFILE }}
        run: |
          pip install packforge
          packforge build --target ${{ matrix.target }}

      - name: Upload dos artefatos
        uses: actions/upload-artifact@v4
        with:
          name: packages-${{ matrix.target }}
          path: dist/*

  publish-release:
    needs: build-packages
    if: startsWith(github.ref, 'refs/tags/')
    runs-on: ubuntu-latest
    permissions:
      contents: write
    steps:
      - name: Checkout do código-fonte
        uses: actions/checkout@v4

      - name: Instalar ferramentas APT/YUM (createrepo_c)
        run: sudo apt-get update && sudo apt-get install -y createrepo-c

      - name: Baixar todos os pacotes dos runners
        uses: actions/download-artifact@v4
        with:
          path: dist
          merge-multiple: true

      - name: Importar chave GPG
        if: env.GPG_PRIVATE_KEY != ''
        env:
          GPG_PRIVATE_KEY: ${{ secrets.GPG_PRIVATE_KEY }}
        run: echo "$GPG_PRIVATE_KEY" | gpg --batch --import

      - name: Gerar índices APT/YUM e manifestos Homebrew/Winget
        env:
          GPG_KEY_ID: ${{ secrets.GPG_KEY_ID }}
          GPG_PASSPHRASE: ${{ secrets.GPG_PASSPHRASE }}
        run: |
          pip install packforge
          packforge repo --dist dist --base-url "https://github.com/${{ github.repository }}/releases/download/${{ github.ref_name }}"

      - name: Publicar GitHub Release
        uses: softprops/action-gh-release@v2
        with:
          files: |
            dist/*
            dist/manifests/homebrew/*
            dist/manifests/winget/**/*
            dist/manifests/aur/*
            dist/manifests/scoop/*
"""
    wf_file.write_text(workflow_yaml.lstrip(), encoding="utf-8")
    print(f"[ok] Pipeline CI/CD gerado em {wf_file}")


def cmd_gui(args: argparse.Namespace) -> None:
    """Abre a interface gráfica do Packforge."""
    from .gui import launch_gui

    launch_gui(args.path)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="packforge", description="Empacotador multi-OS universal")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Detecta a linguagem e cria packforge.json")
    p_init.add_argument("--path", default=".", help="Diretório do código-fonte")
    p_init.add_argument("--force", action="store_true", help="Sobrescreve packforge.json existente")
    p_init.set_defaults(func=cmd_init)

    p_build = sub.add_parser("build", help="Compila, assina e empacota o programa")
    p_build.add_argument("--path", default=".", help="Diretório do código-fonte")
    p_build.add_argument(
        "--target",
        default="host",
        help="Alvo: host, all, linux-amd64, linux-arm64, windows-amd64, macos-arm64, macos-amd64",
    )
    p_build.add_argument(
        "--sign", action="store_true", help="Força assinatura digital dos binários e pacotes"
    )
    p_build.add_argument(
        "--repo",
        action="store_true",
        help="Gera índices APT/YUM e manifestos Homebrew/Winget",
    )
    p_build.set_defaults(func=cmd_build)

    p_repo = sub.add_parser(
        "repo", help="Gera índices APT/YUM e manifestos Homebrew/Winget a partir de dist/"
    )
    p_repo.add_argument("--path", default=".", help="Diretório do projeto (onde está packforge.json)")
    p_repo.add_argument(
        "--dist", default="", help="Diretório contendo os pacotes gerados (padrão: ./dist)"
    )
    p_repo.add_argument(
        "--base-url", default="", help="URL base pública onde os pacotes ficarão hospedados"
    )
    p_repo.add_argument(
        "--sign",
        action="store_true",
        help="Assina Release/InRelease (APT) e repomd.xml (YUM) com GPG",
    )
    p_repo.set_defaults(func=cmd_repo)

    p_ci = sub.add_parser(
        "ci", help="Gera pipeline GitHub Actions multi-OS com assinatura e repositórios"
    )
    p_ci.add_argument("--path", default=".", help="Diretório do código-fonte")
    p_ci.set_defaults(func=cmd_ci)

    p_gui = sub.add_parser("gui", help="Abre a interface gráfica nativa (tkinter) do Packforge")
    p_gui.add_argument("--path", default=".", help="Diretório do código-fonte")
    p_gui.set_defaults(func=cmd_gui)

    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
