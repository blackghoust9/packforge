"""Geradores de repositórios APT/YUM e manifestos Homebrew (.rb), Winget (.yaml), AUR (PKGBUILD/.SRCINFO) e Scoop (.json)."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path

from .signer import gpg_detach_sign


def _hashes(file_path: Path) -> dict[str, object]:
    data = file_path.read_bytes()
    return {
        "size": len(data),
        "md5": hashlib.md5(data).hexdigest(),
        "sha1": hashlib.sha1(data).hexdigest(),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def _to_ruby_class_name(pkg_name: str) -> str:
    parts = re.split(r"[^a-zA-Z0-9]+", pkg_name)
    return "".join(p.capitalize() for p in parts if p) or "AppFormula"


def generate_apt_repo(config: dict, dist_dir: Path, signing_cfg: dict) -> Path | None:
    """Gera estrutura completa de repositório APT (pool/, Packages, Packages.gz, Release e GPG)."""
    deb_files = sorted(dist_dir.glob("*.deb"))
    if not deb_files:
        return None

    if not shutil.which("dpkg-deb"):
        raise RuntimeError("'dpkg-deb' necessário para extrair metadados dos pacotes .deb.")

    name = config["name"]
    apt_root = dist_dir / "repo" / "apt"
    if apt_root.exists():
        shutil.rmtree(apt_root)

    dists_stable = apt_root / "dists" / "stable"
    arch_entries: dict[str, list[str]] = {}

    for deb in deb_files:
        control_raw = subprocess.check_output(["dpkg-deb", "--field", str(deb)], text=True).strip()
        arch_match = re.search(r"^Architecture:\s*(\S+)", control_raw, re.MULTILINE)
        arch = arch_match.group(1) if arch_match else "amd64"

        pool_rel = Path("pool") / "main" / name[0].lower() / name / deb.name
        pool_dest = apt_root / pool_rel
        pool_dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(deb, pool_dest)

        h = _hashes(pool_dest)
        stanza = (
            f"{control_raw}\n"
            f"Filename: {pool_rel.as_posix()}\n"
            f"Size: {h['size']}\n"
            f"MD5sum: {h['md5']}\n"
            f"SHA1: {h['sha1']}\n"
            f"SHA256: {h['sha256']}\n"
        )
        arch_entries.setdefault(arch, []).append(stanza)

    release_files: list[tuple[str, dict[str, object]]] = []
    for arch, stanzas in sorted(arch_entries.items()):
        bin_dir = dists_stable / "main" / f"binary-{arch}"
        bin_dir.mkdir(parents=True, exist_ok=True)

        packages_txt = "\n".join(stanzas) + "\n"
        pkg_file = bin_dir / "Packages"
        pkg_gz_file = bin_dir / "Packages.gz"

        pkg_file.write_text(packages_txt, encoding="utf-8")
        with gzip.open(pkg_gz_file, "wb") as gz:
            gz.write(packages_txt.encode("utf-8"))

        release_files.append((f"main/binary-{arch}/Packages", _hashes(pkg_file)))
        release_files.append((f"main/binary-{arch}/Packages.gz", _hashes(pkg_gz_file)))

    now_rfc2822 = format_datetime(datetime.now(timezone.utc))
    architectures = " ".join(sorted(arch_entries.keys()))

    md5_lines = "\n".join(f" {h['md5']} {h['size']:>8} {rel}" for rel, h in release_files)
    sha1_lines = "\n".join(f" {h['sha1']} {h['size']:>8} {rel}" for rel, h in release_files)
    sha256_lines = "\n".join(f" {h['sha256']} {h['size']:>8} {rel}" for rel, h in release_files)

    release_content = (
        f"Origin: {config.get('publisher', name)}\n"
        f"Label: {name}\n"
        f"Suite: stable\n"
        f"Codename: stable\n"
        f"Date: {now_rfc2822}\n"
        f"Architectures: {architectures}\n"
        f"Components: main\n"
        f"Description: Repositório APT oficial para {name}\n"
        f"MD5Sum:\n{md5_lines}\n"
        f"SHA1:\n{sha1_lines}\n"
        f"SHA256:\n{sha256_lines}\n"
    )
    release_file = dists_stable / "Release"
    release_file.write_text(release_content, encoding="utf-8")

    gpg_key = (signing_cfg.get("gpg_key_id") or os.environ.get("GPG_KEY_ID") or "").strip()
    if signing_cfg.get("enabled") and gpg_key and shutil.which("gpg"):
        sig = gpg_detach_sign(release_file, gpg_key)
        sig.rename(dists_stable / "Release.gpg")

        inrelease = dists_stable / "InRelease"
        cmd = [
            "gpg",
            "--batch",
            "--yes",
            "--clearsign",
            "--local-user",
            gpg_key,
            "--output",
            str(inrelease),
            str(release_file),
        ]
        passphrase = os.environ.get("GPG_PASSPHRASE", "")
        if passphrase:
            cmd.extend(["--pinentry-mode", "loopback", "--passphrase", passphrase])
        subprocess.run(cmd, check=True)

    return apt_root


def generate_yum_repo(config: dict, dist_dir: Path, signing_cfg: dict) -> Path | None:
    """Gera estrutura de repositório YUM/DNF (repodata/repomd.xml) via createrepo_c."""
    rpm_files = sorted(dist_dir.glob("*.rpm"))
    if not rpm_files:
        return None

    tool = shutil.which("createrepo_c") or shutil.which("createrepo")
    if not tool:
        raise RuntimeError("Ferramenta 'createrepo_c' ou 'createrepo' não encontrada no PATH.")

    yum_root = dist_dir / "repo" / "yum"
    if yum_root.exists():
        shutil.rmtree(yum_root)

    pkg_dir = yum_root / "packages"
    pkg_dir.mkdir(parents=True)

    for rpm in rpm_files:
        shutil.copy2(rpm, pkg_dir / rpm.name)

    subprocess.run([tool, "--database", str(yum_root)], check=True)

    gpg_key = (signing_cfg.get("gpg_key_id") or os.environ.get("GPG_KEY_ID") or "").strip()
    repomd = yum_root / "repodata" / "repomd.xml"
    if signing_cfg.get("enabled") and gpg_key and repomd.exists():
        gpg_detach_sign(repomd, gpg_key)

    return yum_root


def generate_homebrew_formula(config: dict, dist_dir: Path) -> Path | None:
    """Gera manifesto Homebrew Formula (.rb) apontando para os pacotes .tar.gz."""
    name = config["name"]
    version = config["version"]
    base_url = config.get(
        "release_base_url", f"https://example.com/{name}/releases/download/v{version}"
    ).rstrip("/")

    targets_map = {
        ("macos", "arm64"): dist_dir / f"{name}_{version}_macos_arm64.tar.gz",
        ("macos", "amd64"): dist_dir / f"{name}_{version}_macos_amd64.tar.gz",
        ("linux", "arm64"): dist_dir / f"{name}_{version}_linux_arm64.tar.gz",
        ("linux", "amd64"): dist_dir / f"{name}_{version}_linux_amd64.tar.gz",
    }

    available = {k: v for k, v in targets_map.items() if v.exists()}
    if not available:
        return None

    class_name = _to_ruby_class_name(name)
    blocks = []

    if ("macos", "arm64") in available or ("macos", "amd64") in available:
        mac_lines = ["  on_macos do"]
        if ("macos", "arm64") in available:
            f = available[("macos", "arm64")]
            mac_lines.extend(
                [
                    "    if Hardware::CPU.arm?",
                    f'      url "{base_url}/{f.name}"',
                    f'      sha256 "{_hashes(f)["sha256"]}"',
                    "    end",
                ]
            )
        if ("macos", "amd64") in available:
            f = available[("macos", "amd64")]
            mac_lines.extend(
                [
                    "    if Hardware::CPU.intel?",
                    f'      url "{base_url}/{f.name}"',
                    f'      sha256 "{_hashes(f)["sha256"]}"',
                    "    end",
                ]
            )
        mac_lines.append("  end")
        blocks.append("\n".join(mac_lines))

    if ("linux", "arm64") in available or ("linux", "amd64") in available:
        lin_lines = ["  on_linux do"]
        if ("linux", "arm64") in available:
            f = available[("linux", "arm64")]
            lin_lines.extend(
                [
                    "    if Hardware::CPU.arm? && Hardware::CPU.is_64_bit?",
                    f'      url "{base_url}/{f.name}"',
                    f'      sha256 "{_hashes(f)["sha256"]}"',
                    "    end",
                ]
            )
        if ("linux", "amd64") in available:
            f = available[("linux", "amd64")]
            lin_lines.extend(
                [
                    "    if Hardware::CPU.intel? && Hardware::CPU.is_64_bit?",
                    f'      url "{base_url}/{f.name}"',
                    f'      sha256 "{_hashes(f)["sha256"]}"',
                    "    end",
                ]
            )
        lin_lines.append("  end")
        blocks.append("\n".join(lin_lines))

    os_blocks = "\n\n".join(blocks)
    formula_rb = f"""class {class_name} < Formula
  desc "{config['description']}"
  homepage "{config.get('homepage', 'https://example.com')}"
  version "{version}"
  license "{config.get('license', 'MIT')}"

{os_blocks}

  def install
    bin.install "{name}"
  end

  test do
    assert_predicate bin/"{name}", :exist?
  end
end
"""
    out_dir = dist_dir / "manifests" / "homebrew"
    out_dir.mkdir(parents=True, exist_ok=True)
    formula_path = out_dir / f"{name}.rb"
    formula_path.write_text(formula_rb, encoding="utf-8")
    return formula_path


def generate_winget_manifests(config: dict, dist_dir: Path) -> Path | None:
    """Gera os 3 arquivos YAML padrão Winget (version, defaultLocale e installer)."""
    name = config["name"]
    version = config["version"]
    publisher = re.sub(r"[^a-zA-Z0-9]", "", config.get("publisher", "DevTeam")) or "DevTeam"
    pkg_id = f"{publisher}.{_to_ruby_class_name(name)}"
    base_url = config.get(
        "release_base_url", f"https://example.com/{name}/releases/download/v{version}"
    ).rstrip("/")

    installers = []
    for arch, winget_arch in (("amd64", "x64"), ("arm64", "arm64")):
        exe_file = dist_dir / f"{name}_{version}_windows_{arch}_setup.exe"
        msi_file = dist_dir / f"{name}_{version}_windows_{arch}.msi"
        zip_file = dist_dir / f"{name}_{version}_windows_{arch}.zip"

        if exe_file.exists():
            installers.append(
                {
                    "arch": winget_arch,
                    "type": "nullsoft",
                    "url": f"{base_url}/{exe_file.name}",
                    "sha256": str(_hashes(exe_file)["sha256"]).upper(),
                    "nested": False,
                }
            )
        if msi_file.exists():
            installers.append(
                {
                    "arch": winget_arch,
                    "type": "wix",
                    "url": f"{base_url}/{msi_file.name}",
                    "sha256": str(_hashes(msi_file)["sha256"]).upper(),
                    "nested": False,
                }
            )
        if not exe_file.exists() and not msi_file.exists() and zip_file.exists():
            installers.append(
                {
                    "arch": winget_arch,
                    "type": "zip",
                    "url": f"{base_url}/{zip_file.name}",
                    "sha256": str(_hashes(zip_file)["sha256"]).upper(),
                    "nested": True,
                }
            )

    if not installers:
        return None

    out_dir = dist_dir / "manifests" / "winget" / publisher / _to_ruby_class_name(name) / version
    out_dir.mkdir(parents=True, exist_ok=True)

    version_yaml = (
        f"PackageIdentifier: {pkg_id}\n"
        f"PackageVersion: {version}\n"
        f"DefaultLocale: en-US\n"
        f"ManifestType: version\n"
        f"ManifestVersion: 1.6.0\n"
    )
    (out_dir / f"{pkg_id}.yaml").write_text(version_yaml, encoding="utf-8")

    locale_yaml = (
        f"PackageIdentifier: {pkg_id}\n"
        f"PackageVersion: {version}\n"
        f"PackageLocale: en-US\n"
        f"Publisher: {config.get('publisher', publisher)}\n"
        f"PackageName: {name}\n"
        f"PackageUrl: {config.get('homepage', 'https://example.com')}\n"
        f"License: {config.get('license', 'MIT')}\n"
        f"ShortDescription: {config['description']}\n"
        f"ManifestType: defaultLocale\n"
        f"ManifestVersion: 1.6.0\n"
    )
    (out_dir / f"{pkg_id}.locale.en-US.yaml").write_text(locale_yaml, encoding="utf-8")

    installer_entries = []
    for inst in installers:
        entry = (
            f"  - Architecture: {inst['arch']}\n"
            f"    InstallerType: {inst['type']}\n"
            f"    InstallerUrl: {inst['url']}\n"
            f"    InstallerSha256: {inst['sha256']}\n"
        )
        if inst["nested"]:
            entry += (
                f"    NestedInstallerType: portable\n"
                f"    NestedInstallerFiles:\n"
                f"      - RelativeFilePath: {name}-{version}\\{name}.exe\n"
                f"        PortableCommandAlias: {name}\n"
            )
        installer_entries.append(entry)

    installer_yaml = (
        f"PackageIdentifier: {pkg_id}\n"
        f"PackageVersion: {version}\n"
        f"Installers:\n"
        + "".join(installer_entries)
        + "ManifestType: installer\n"
        + "ManifestVersion: 1.6.0\n"
    )
    (out_dir / f"{pkg_id}.installer.yaml").write_text(installer_yaml, encoding="utf-8")

    return out_dir


def generate_aur_pkgbuild(config: dict, dist_dir: Path) -> Path | None:
    """Gera PKGBUILD e .SRCINFO (Arch Linux AUR `<name>-bin`) a partir dos .tar.gz Linux."""
    name = config["name"]
    version = config["version"]
    pkgver = version.replace("-", "_")
    base_url = config.get(
        "release_base_url", f"https://example.com/{name}/releases/download/v{version}"
    ).rstrip("/")

    arch_files: list[tuple[str, Path]] = []
    for arch, aur_arch in (("amd64", "x86_64"), ("arm64", "aarch64")):
        tgz = dist_dir / f"{name}_{version}_linux_{arch}.tar.gz"
        if tgz.exists():
            arch_files.append((aur_arch, tgz))

    if not arch_files:
        return None

    arch_list = " ".join(f"'{a}'" for a, _ in arch_files)
    src_blocks = []
    srcinfo_lines = [
        f"pkgbase = {name}-bin",
        f"\tpkgdesc = {config['description']}",
        f"\tpkgver = {pkgver}",
        "\tpkgrel = 1",
        f"\turl = {config.get('homepage', 'https://example.com')}",
    ]
    for aur_arch, _ in arch_files:
        srcinfo_lines.append(f"\tarch = {aur_arch}")
    srcinfo_lines.extend(
        [
            f"\tlicense = {config.get('license', 'MIT')}",
            f"\tprovides = {name}",
            f"\tconflicts = {name}",
        ]
    )

    for aur_arch, f in arch_files:
        sha = str(_hashes(f)["sha256"])
        url = f"{base_url}/{f.name}"
        src_blocks.append(f'source_{aur_arch}=("{url}")\nsha256sums_{aur_arch}=(\'{sha}\')')
        srcinfo_lines.append(f"\tsource_{aur_arch} = {url}")
        srcinfo_lines.append(f"\tsha256sums_{aur_arch} = {sha}")

    srcinfo_lines.append("")
    srcinfo_lines.append(f"pkgname = {name}-bin")

    pkgbuild = (
        f"# Maintainer: {config.get('maintainer', 'Dev Team <dev@example.com>')}\n"
        f"pkgname={name}-bin\n"
        f"pkgver={pkgver}\n"
        "pkgrel=1\n"
        f'pkgdesc="{config["description"]}"\n'
        f"arch=({arch_list})\n"
        f'url="{config.get("homepage", "https://example.com")}"\n'
        f"license=('{config.get('license', 'MIT')}')\n"
        f"provides=('{name}')\n"
        f"conflicts=('{name}')\n"
        + "\n".join(src_blocks)
        + "\n\n"
        "package() {\n"
        f'  cd "$srcdir/{name}-{version}"\n'
        f'  install -Dm755 "{name}" "$pkgdir/usr/bin/{name}"\n'
        "}\n"
    )

    out_dir = dist_dir / "manifests" / "aur"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "PKGBUILD").write_text(pkgbuild, encoding="utf-8")
    (out_dir / ".SRCINFO").write_text("\n".join(srcinfo_lines) + "\n", encoding="utf-8")
    return out_dir


def generate_scoop_manifest(config: dict, dist_dir: Path) -> Path | None:
    """Gera manifesto JSON para Scoop (Windows) a partir dos arquivos .zip Windows."""
    name = config["name"]
    version = config["version"]
    base_url = config.get(
        "release_base_url", f"https://example.com/{name}/releases/download/v{version}"
    ).rstrip("/")

    arch_map: dict[str, dict[str, str]] = {}
    for arch, scoop_arch in (("amd64", "64bit"), ("arm64", "arm64")):
        z = dist_dir / f"{name}_{version}_windows_{arch}.zip"
        if z.exists():
            arch_map[scoop_arch] = {
                "url": f"{base_url}/{z.name}",
                "hash": str(_hashes(z)["sha256"]),
                "extract_dir": f"{name}-{version}",
            }
    if not arch_map:
        return None

    manifest = {
        "version": version,
        "description": config["description"],
        "homepage": config.get("homepage", "https://example.com"),
        "license": config.get("license", "MIT"),
        "architecture": arch_map,
        "bin": f"{name}.exe",
    }
    out_dir = dist_dir / "manifests" / "scoop"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"{name}.json"
    out_file.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return out_file


def generate_all_repositories(config: dict, dist_dir: Path, signing_cfg: dict) -> dict[str, Path | None]:
    """Orquestra a geração de APT, YUM, Homebrew, Winget, AUR e Scoop a partir dos artefatos em dist/."""
    print("\n=== Gerando índices de repositório e manifestos ===")
    tasks = [
        ("apt", "Repositório APT", lambda: generate_apt_repo(config, dist_dir, signing_cfg)),
        ("yum", "Repositório YUM", lambda: generate_yum_repo(config, dist_dir, signing_cfg)),
        ("homebrew", "Homebrew Formula", lambda: generate_homebrew_formula(config, dist_dir)),
        ("winget", "Manifestos Winget", lambda: generate_winget_manifests(config, dist_dir)),
        ("aur", "Arch AUR (PKGBUILD)", lambda: generate_aur_pkgbuild(config, dist_dir)),
        ("scoop", "Manifesto Scoop", lambda: generate_scoop_manifest(config, dist_dir)),
    ]
    results: dict[str, Path | None] = {}
    for key, label, fn in tasks:
        try:
            result = fn()
            results[key] = result
            if result:
                print(f" [ok] {label}: {result.relative_to(dist_dir.parent)}")
            else:
                print(f" [info] {label}: nenhum pacote compatível encontrado em dist/")
        except Exception as exc:
            results[key] = None
            print(f" [aviso] {label} ignorado: {exc}")
    return results
