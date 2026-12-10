"""Empacotadores nativos multi-OS (.tar.gz, .zip, .deb, .rpm, .AppImage, .flatpak, .snap, .dmg, .exe NSIS, .msi WiX)."""

from __future__ import annotations

import json
import os
import re
import shutil
import struct
import subprocess
import tarfile
import uuid
import xml.sax.saxutils as xmlutils
import zipfile
import zlib
from pathlib import Path

from .signer import sign_macos_target

RPM_ARCH_MAP = {
    "amd64": "x86_64",
    "arm64": "aarch64",
}


def copy_extra_files(config: dict, src_dir: Path, dest_dir: Path) -> None:
    """Copia arquivos/pastas adicionais (README, LICENSE, assets) definidos no manifesto."""
    for rel_path in config.get("extra_files", []):
        src_item = src_dir / rel_path
        if src_item.is_dir():
            shutil.copytree(src_item, dest_dir / src_item.name, dirs_exist_ok=True)
        elif src_item.is_file():
            shutil.copy2(src_item, dest_dir / src_item.name)


def _write_fallback_png(png_path: Path) -> None:
    """Gera um ícone PNG 1×1 válido em Python puro caso nenhum ícone seja fornecido."""

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack("!I", len(data))
            + tag
            + data
            + struct.pack("!I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    ihdr = struct.pack("!IIBBBBB", 1, 1, 8, 6, 0, 0, 0)
    raw_pixel = zlib.compress(b"\x00\x25\x63\xeb\xff")
    png_bytes = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", raw_pixel)
        + chunk(b"IEND", b"")
    )
    png_path.write_bytes(png_bytes)


def package_archive(
    fmt: str,
    config: dict,
    bin_path: Path,
    src_dir: Path,
    dist_dir: Path,
    tag: str,
) -> Path:
    """Gera pacotes universais .tar.gz ou .zip."""
    name = config["name"]
    version = config["version"]
    staging_parent = dist_dir / f"_stage_parent_{name}_{version}_{tag}"
    if staging_parent.exists():
        shutil.rmtree(staging_parent)
    staging = staging_parent / f"{name}-{version}"
    staging.mkdir(parents=True)

    shutil.copy2(bin_path, staging / bin_path.name)
    copy_extra_files(config, src_dir, staging)

    if fmt == "tar.gz":
        out_file = dist_dir / f"{name}_{version}_{tag}.tar.gz"
        with tarfile.open(out_file, "w:gz") as tar:
            tar.add(staging, arcname=f"{name}-{version}")
    else:
        out_file = dist_dir / f"{name}_{version}_{tag}.zip"
        with zipfile.ZipFile(out_file, "w", zipfile.ZIP_DEFLATED) as zf:
            for item in staging.rglob("*"):
                if item.is_file():
                    zf.write(item, item.relative_to(staging_parent))

    shutil.rmtree(staging_parent)
    return out_file


def package_deb(config: dict, bin_path: Path, src_dir: Path, dist_dir: Path, arch: str) -> Path:
    """Constrói um pacote Debian (.deb) válido via dpkg-deb."""
    if not shutil.which("dpkg-deb"):
        raise RuntimeError("Ferramenta 'dpkg-deb' não encontrada no PATH.")

    name = config["name"]
    version = config["version"]
    pkg_root = dist_dir / f"_deb_{name}_{version}_{arch}"
    if pkg_root.exists():
        shutil.rmtree(pkg_root)

    bin_dest = pkg_root / "usr" / "bin"
    debian_dir = pkg_root / "DEBIAN"
    bin_dest.mkdir(parents=True)
    debian_dir.mkdir(parents=True)

    shutil.copy2(bin_path, bin_dest / name)
    (bin_dest / name).chmod(0o755)

    if config.get("extra_files"):
        share_dir = pkg_root / "usr" / "share" / name
        share_dir.mkdir(parents=True)
        copy_extra_files(config, src_dir, share_dir)

    control_content = (
        f"Package: {name}\n"
        f"Version: {version}\n"
        f"Section: utils\n"
        f"Priority: optional\n"
        f"Architecture: {arch}\n"
        f"Maintainer: {config['maintainer']}\n"
        f"Description: {config['description']}\n"
    )
    (debian_dir / "control").write_text(control_content, encoding="utf-8")
    debian_dir.chmod(0o755)

    out_deb = dist_dir / f"{name}_{version}_{arch}.deb"
    subprocess.run(
        ["dpkg-deb", "--build", "--root-owner-group", str(pkg_root), str(out_deb)],
        check=True,
    )
    shutil.rmtree(pkg_root)
    return out_deb


def package_rpm(config: dict, bin_path: Path, src_dir: Path, dist_dir: Path, arch: str) -> Path:
    """Constrói um pacote RPM nativo usando rpmbuild."""
    if not shutil.which("rpmbuild"):
        raise RuntimeError(
            "Ferramenta 'rpmbuild' não encontrada (instale o pacote 'rpm' ou 'rpm-build')."
        )

    name = config["name"]
    version = config["version"].replace("-", "_")
    rpm_arch = RPM_ARCH_MAP.get(arch, arch)
    rpm_root = dist_dir / f"_rpm_{name}_{version}_{rpm_arch}"
    if rpm_root.exists():
        shutil.rmtree(rpm_root)

    for sub in ("BUILD", "RPMS", "SOURCES", "SPECS", "SRPMS"):
        (rpm_root / sub).mkdir(parents=True)

    sources_dir = rpm_root / "SOURCES"
    shutil.copy2(bin_path, sources_dir / name)

    has_extras = bool(config.get("extra_files"))
    if has_extras:
        extra_stage = sources_dir / "extra"
        extra_stage.mkdir()
        copy_extra_files(config, src_dir, extra_stage)

    extra_install_cmd = (
        f"mkdir -p %{{buildroot}}/usr/share/{name}\n"
        f"cp -r %{{_sourcedir}}/extra/* %{{buildroot}}/usr/share/{name}/\n"
        if has_extras
        else ""
    )
    extra_files_entry = f"/usr/share/{name}\n" if has_extras else ""

    spec_content = f"""%define _topdir {rpm_root}
%global debug_package %{{nil}}
%define _build_id_links none

Name:           {name}
Version:        {version}
Release:        1%{{?dist}}
Summary:        {config['description']}
License:        {config.get('license', 'MIT')}
URL:            {config.get('homepage', 'https://example.com')}

%description
{config['description']}

%install
mkdir -p %{{buildroot}}/usr/bin
install -m 0755 %{{_sourcedir}}/{name} %{{buildroot}}/usr/bin/{name}
{extra_install_cmd}
%files
/usr/bin/{name}
{extra_files_entry}
"""
    spec_file = rpm_root / "SPECS" / f"{name}.spec"
    spec_file.write_text(spec_content, encoding="utf-8")

    subprocess.run(
        ["rpmbuild", "-bb", "--target", rpm_arch, str(spec_file)],
        check=True,
    )

    built_rpms = list((rpm_root / "RPMS").rglob("*.rpm"))
    if not built_rpms:
        raise FileNotFoundError("Nenhum arquivo .rpm gerado pelo rpmbuild.")

    out_rpm = dist_dir / f"{name}-{version}-1.{rpm_arch}.rpm"
    shutil.copy2(built_rpms[0], out_rpm)
    shutil.rmtree(rpm_root)
    return out_rpm


def package_appimage(
    config: dict, bin_path: Path, src_dir: Path, dist_dir: Path, arch: str
) -> Path:
    """Constrói um pacote portátil Linux .AppImage usando appimagetool."""
    tool = os.environ.get("APPIMAGETOOL_PATH") or shutil.which("appimagetool")
    if not tool:
        raise RuntimeError(
            "Ferramenta 'appimagetool' não encontrada no PATH ou em APPIMAGETOOL_PATH."
        )

    name = config["name"]
    version = config["version"]
    app_title = name.capitalize()
    rpm_arch = RPM_ARCH_MAP.get(arch, arch)

    appdir = dist_dir / f"_appdir_{name}_{version}_{rpm_arch}.AppDir"
    if appdir.exists():
        shutil.rmtree(appdir)

    usr_bin = appdir / "usr" / "bin"
    usr_bin.mkdir(parents=True)
    shutil.copy2(bin_path, usr_bin / name)
    (usr_bin / name).chmod(0o755)

    if config.get("extra_files"):
        share_dir = appdir / "usr" / "share" / name
        share_dir.mkdir(parents=True)
        copy_extra_files(config, src_dir, share_dir)

    icon_dest = appdir / f"{name}.png"
    custom_icon = config.get("icon", "")
    if custom_icon and (src_dir / custom_icon).is_file():
        shutil.copy2(src_dir / custom_icon, icon_dest)
    else:
        _write_fallback_png(icon_dest)

    is_gui = bool(config.get("gui", False))
    categories = config.get("categories", "Utility;")
    desktop_entry = (
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={app_title}\n"
        f"Exec={name}\n"
        f"Icon={name}\n"
        f"Categories={categories}\n"
        f"Terminal={'false' if is_gui else 'true'}\n"
    )
    (appdir / f"{name}.desktop").write_text(desktop_entry, encoding="utf-8")

    apprun = appdir / "AppRun"
    apprun.write_text(
        "#!/bin/sh\n"
        'HERE="$(dirname "$(readlink -f "${0}")")"\n'
        f'exec "${{HERE}}/usr/bin/{name}" "$@"\n',
        encoding="utf-8",
    )
    apprun.chmod(0o755)

    out_appimage = dist_dir / f"{name}_{version}_{rpm_arch}.AppImage"
    if out_appimage.exists():
        out_appimage.unlink()

    env = os.environ.copy()
    env["ARCH"] = rpm_arch
    subprocess.run([tool, "--no-appstream", str(appdir), str(out_appimage)], env=env, check=True)
    out_appimage.chmod(0o755)

    shutil.rmtree(appdir)
    return out_appimage


def package_dmg(config: dict, bin_path: Path, src_dir: Path, dist_dir: Path, arch: str) -> Path:
    """Constrói um .app bundle e empacota em imagem de disco .dmg (macOS)."""
    if not shutil.which("hdiutil"):
        raise RuntimeError("'hdiutil' disponível apenas no macOS.")

    name = config["name"]
    version = config["version"]
    app_title = name.capitalize()
    dmg_stage = dist_dir / f"_dmg_{name}_{version}_{arch}"
    if dmg_stage.exists():
        shutil.rmtree(dmg_stage)

    app_bundle = dmg_stage / f"{app_title}.app"
    macos_dir = app_bundle / "Contents" / "MacOS"
    res_dir = app_bundle / "Contents" / "Resources"
    macos_dir.mkdir(parents=True)
    res_dir.mkdir(parents=True)

    shutil.copy2(bin_path, macos_dir / name)
    (macos_dir / name).chmod(0o755)
    copy_extra_files(config, src_dir, res_dir)

    plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleExecutable</key><string>{name}</string>
  <key>CFBundleIdentifier</key><string>com.packforge.{name}</string>
  <key>CFBundleName</key><string>{app_title}</string>
  <key>CFBundleVersion</key><string>{version}</string>
  <key>CFBundleShortVersionString</key><string>{version}</string>
  <key>CFBundlePackageType</key><string>APPL</string>
</dict>
</plist>
"""
    (app_bundle / "Contents" / "Info.plist").write_text(plist, encoding="utf-8")

    signing_cfg = config.get("signing", {})
    apple_id = (signing_cfg.get("apple_identity") or os.environ.get("APPLE_SIGN_IDENTITY") or "").strip()
    if signing_cfg.get("enabled") and apple_id:
        sign_macos_target(app_bundle, apple_id)

    os.symlink("/Applications", dmg_stage / "Applications")

    out_dmg = dist_dir / f"{name}_{version}_macos_{arch}.dmg"
    if out_dmg.exists():
        out_dmg.unlink()

    subprocess.run(
        [
            "hdiutil",
            "create",
            "-volname",
            app_title,
            "-srcfolder",
            str(dmg_stage),
            "-ov",
            "-format",
            "UDZO",
            str(out_dmg),
        ],
        check=True,
    )
    shutil.rmtree(dmg_stage)
    return out_dmg


def package_windows_exe(
    config: dict, bin_path: Path, src_dir: Path, dist_dir: Path, arch: str
) -> Path:
    """Gera um instalador Windows (.exe) usando NSIS (makensis)."""
    if not shutil.which("makensis"):
        raise RuntimeError("Ferramenta 'makensis' (NSIS) não encontrada no PATH.")

    name = config["name"]
    version = config["version"]
    stage = dist_dir / f"_nsis_{name}_{version}_{arch}"
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)

    shutil.copy2(bin_path, stage / f"{name}.exe")
    copy_extra_files(config, src_dir, stage)

    out_exe = dist_dir / f"{name}_{version}_windows_{arch}_setup.exe"
    nsi_script = f"""
Name "{name} {version}"
OutFile "{out_exe}"
InstallDir "$PROGRAMFILES64\\{name}"
RequestExecutionLevel admin

Page directory
Page instfiles

Section "Install"
  SetOutPath "$INSTDIR"
  File /r "{stage}\\*.*"
  WriteUninstaller "$INSTDIR\\Uninstall.exe"
SectionEnd

Section "Uninstall"
  Delete "$INSTDIR\\*.*"
  RMDir /r "$INSTDIR"
SectionEnd
"""
    nsi_file = stage / "installer.nsi"
    nsi_file.write_text(nsi_script, encoding="utf-8")
    subprocess.run(["makensis", str(nsi_file)], check=True)
    shutil.rmtree(stage)
    return out_exe


def _safe_msi_version(raw: str) -> str:
    """Converte versão semver para formato X.Y.Z aceito pelo Windows Installer."""
    parts = [int(p) for p in re.findall(r"\d+", raw)[:3]]
    while len(parts) < 3:
        parts.append(0)
    return ".".join(str(min(p, 65535)) for p in parts)


def build_wix_wxs(config: dict, stage: Path, arch: str) -> str:
    """Gera código WiX v4 (.wxs) para empacotamento MSI no Windows."""
    name = config["name"]
    display_name = config.get("display_name") or name.capitalize()
    publisher = config.get("publisher") or config.get("maintainer") or "DevTeam"
    version = _safe_msi_version(config["version"])
    upgrade_guid = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"packforge.msi.{publisher}.{name}")).upper()
    prog_folder = "ProgramFiles64Folder" if arch == "amd64" else "ProgramFilesFolder"

    file_entries: list[str] = []
    for idx, item in enumerate(sorted(stage.rglob("*")), start=1):
        if item.is_file() and item.suffix.lower() != ".wxs":
            rel = item.relative_to(stage)
            src = xmlutils.quoteattr(str(item))
            if len(rel.parts) == 1:
                file_entries.append(f'          <File Id="File_{idx}" Source={src} />')
            else:
                subdir = xmlutils.quoteattr(str(rel.parent))
                file_entries.append(
                    f'          <File Id="File_{idx}" Source={src} Subdirectory={subdir} />'
                )

    files_xml = "\n".join(file_entries) or f'          <File Id="MainExe" Source="{stage / (name + ".exe")}" />'
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Wix xmlns="http://wixtoolset.org/schemas/v4/wxs">\n'
        f'  <Package Name={xmlutils.quoteattr(display_name)}\n'
        f'           Manufacturer={xmlutils.quoteattr(publisher)}\n'
        f'           Version="{version}"\n'
        f'           UpgradeCode="{upgrade_guid}">\n'
        '    <MajorUpgrade DowngradeErrorMessage="Uma versão mais recente já está instalada." />\n'
        '    <MediaTemplate EmbedCab="yes" />\n'
        '    <StandardDirectory Id="' + prog_folder + '">\n'
        f'      <Directory Id="INSTALLFOLDER" Name={xmlutils.quoteattr(display_name)}>\n'
        '        <Component Id="MainFiles" Guid="*">\n'
        f'{files_xml}\n'
        '        </Component>\n'
        '      </Directory>\n'
        '    </StandardDirectory>\n'
        '    <Feature Id="MainFeature" Title="Instalação principal" Level="1">\n'
        '      <ComponentRef Id="MainFiles" />\n'
        '    </Feature>\n'
        '  </Package>\n'
        '</Wix>\n'
    )


def package_windows_msi(
    config: dict, bin_path: Path, src_dir: Path, dist_dir: Path, arch: str
) -> Path:
    """Gera um instalador Windows (.msi) usando WiX Toolset v4 (`wix build`)."""
    wix = shutil.which("wix")
    if not wix:
        raise RuntimeError(
            "Ferramenta 'wix' (WiX Toolset v4) não encontrada no PATH (instale via `dotnet tool install -g wix`)."
        )

    name = config["name"]
    version = config["version"]
    stage = dist_dir / f"_msi_{name}_{version}_{arch}"
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)

    shutil.copy2(bin_path, stage / f"{name}.exe")
    copy_extra_files(config, src_dir, stage)

    out_msi = dist_dir / f"{name}_{version}_windows_{arch}.msi"
    wxs_file = stage / "product.wxs"
    wxs_file.write_text(build_wix_wxs(config, stage, arch), encoding="utf-8")

    wix_arch = "x64" if arch == "amd64" else arch
    subprocess.run(
        [wix, "build", "-arch", wix_arch, "-o", str(out_msi), str(wxs_file)],
        check=True,
    )
    shutil.rmtree(stage)
    return out_msi


def _app_id_for(config: dict) -> str:
    explicit = str(config.get("app_id") or "").strip()
    if explicit and "." in explicit:
        return explicit
    pub = re.sub(r"[^a-zA-Z0-9]", "", config.get("publisher", "DevTeam")) or "DevTeam"
    app = re.sub(r"[^a-zA-Z0-9]", "", config["name"]).capitalize() or "App"
    return f"io.github.{pub.lower()}.{app}"


def build_flatpak_manifest(config: dict, bin_rel: str, has_extras: bool) -> dict:
    """Gera o dicionário JSON do manifesto Flatpak para empacotamento via flatpak-builder."""
    name = config["name"]
    app_id = _app_id_for(config)
    is_gui = bool(config.get("gui", False))

    finish_args = ["--filesystem=home"]
    if is_gui:
        finish_args.extend(
            [
                "--share=ipc",
                "--socket=fallback-x11",
                "--socket=wayland",
                "--socket=pulseaudio",
                "--device=dri",
            ]
        )

    build_commands = [
        f"install -Dm755 {bin_rel} /app/bin/{name}",
        f"install -Dm644 {app_id}.desktop /app/share/applications/{app_id}.desktop",
        f"install -Dm644 {app_id}.png /app/share/icons/hicolor/256x256/apps/{app_id}.png",
    ]
    if has_extras:
        build_commands.append(f"mkdir -p /app/share/{name} && cp -r extra/* /app/share/{name}/")

    return {
        "app-id": app_id,
        "runtime": config.get("flatpak_runtime", "org.freedesktop.Platform"),
        "runtime-version": config.get("flatpak_runtime_version", "24.08"),
        "sdk": config.get("flatpak_sdk", "org.freedesktop.Sdk"),
        "command": name,
        "finish-args": finish_args,
        "modules": [
            {
                "name": name,
                "buildsystem": "simple",
                "build-commands": build_commands,
                "sources": [{"type": "dir", "path": "."}],
            }
        ],
    }


def package_flatpak(
    config: dict, bin_path: Path, src_dir: Path, dist_dir: Path, arch: str
) -> Path:
    """Constrói um bundle Linux .flatpak usando flatpak-builder e flatpak build-bundle."""
    builder = shutil.which("flatpak-builder")
    flatpak = shutil.which("flatpak")
    if not builder or not flatpak:
        raise RuntimeError(
            "Ferramentas 'flatpak-builder' e 'flatpak' não encontradas no PATH."
        )

    name = config["name"]
    version = config["version"]
    app_id = _app_id_for(config)
    app_title = config.get("display_name") or name.capitalize()
    fp_arch = RPM_ARCH_MAP.get(arch, arch)

    stage = dist_dir / f"_flatpak_{name}_{version}_{fp_arch}"
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)

    shutil.copy2(bin_path, stage / name)
    (stage / name).chmod(0o755)

    has_extras = bool(config.get("extra_files"))
    if has_extras:
        extra_dir = stage / "extra"
        extra_dir.mkdir()
        copy_extra_files(config, src_dir, extra_dir)

    icon_dest = stage / f"{app_id}.png"
    custom_icon = config.get("icon", "")
    if custom_icon and (src_dir / custom_icon).is_file():
        shutil.copy2(src_dir / custom_icon, icon_dest)
    else:
        _write_fallback_png(icon_dest)

    is_gui = bool(config.get("gui", False))
    categories = config.get("categories", "Utility;")
    desktop_entry = (
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={app_title}\n"
        f"Exec={name}\n"
        f"Icon={app_id}\n"
        f"Categories={categories}\n"
        f"Terminal={'false' if is_gui else 'true'}\n"
    )
    (stage / f"{app_id}.desktop").write_text(desktop_entry, encoding="utf-8")

    manifest_file = stage / f"{app_id}.json"
    manifest_file.write_text(
        json.dumps(build_flatpak_manifest(config, name, has_extras), indent=2) + "\n",
        encoding="utf-8",
    )

    build_dir = stage / "build-dir"
    repo_dir = stage / "repo"
    out_flatpak = dist_dir / f"{name}_{version}_{fp_arch}.flatpak"
    if out_flatpak.exists():
        out_flatpak.unlink()

    subprocess.run(
        [
            builder,
            "--force-clean",
            f"--arch={fp_arch}",
            f"--repo={repo_dir}",
            str(build_dir),
            str(manifest_file),
        ],
        cwd=stage,
        check=True,
    )
    subprocess.run(
        [
            flatpak,
            "build-bundle",
            f"--arch={fp_arch}",
            str(repo_dir),
            str(out_flatpak),
            app_id,
        ],
        check=True,
    )
    shutil.rmtree(stage)
    return out_flatpak


def build_snapcraft_yaml(config: dict, has_extras: bool) -> str:
    """Gera o conteúdo de snapcraft.yaml para empacotamento Snap no Linux."""
    name = re.sub(r"[^a-z0-9-]", "-", config["name"].lower()).strip("-") or "app"
    version = config["version"]
    summary = str(config.get("description", name))[:78]
    description = str(config.get("description", name))
    is_gui = bool(config.get("gui", False))
    base = config.get("snap_base", "core24")

    plugs = ["home"]
    if is_gui:
        plugs.extend(["desktop", "desktop-legacy", "wayland", "x11", "opengl", "audio-playback"])
    plugs_yaml = "\n".join(f"      - {p}" for p in plugs)
    organize_extra = f"\n      extra: usr/share/{name}" if has_extras else ""

    return (
        f"name: {name}\n"
        f"base: {base}\n"
        f"version: '{version}'\n"
        f"summary: {summary}\n"
        "description: |\n"
        f"  {description}\n"
        "grade: stable\n"
        "confinement: strict\n"
        "\n"
        "apps:\n"
        f"  {name}:\n"
        f"    command: bin/{name}\n"
        "    plugs:\n"
        f"{plugs_yaml}\n"
        "\n"
        "parts:\n"
        f"  {name}:\n"
        "    plugin: dump\n"
        "    source: stage-src\n"
        "    organize:\n"
        f"      {name}: bin/{name}{organize_extra}\n"
    )


def package_snap(
    config: dict, bin_path: Path, src_dir: Path, dist_dir: Path, arch: str
) -> Path:
    """Constrói um pacote Linux .snap usando snapcraft."""
    snapcraft = shutil.which("snapcraft")
    if not snapcraft:
        raise RuntimeError("Ferramenta 'snapcraft' não encontrada no PATH.")

    name = config["name"]
    version = config["version"]
    stage = dist_dir / f"_snap_{name}_{version}_{arch}"
    if stage.exists():
        shutil.rmtree(stage)
    src_stage = stage / "stage-src"
    snap_meta = stage / "snap"
    src_stage.mkdir(parents=True)
    snap_meta.mkdir(parents=True)

    shutil.copy2(bin_path, src_stage / name)
    (src_stage / name).chmod(0o755)

    has_extras = bool(config.get("extra_files"))
    if has_extras:
        extra_dir = src_stage / "extra"
        extra_dir.mkdir()
        copy_extra_files(config, src_dir, extra_dir)

    (snap_meta / "snapcraft.yaml").write_text(
        build_snapcraft_yaml(config, has_extras), encoding="utf-8"
    )

    out_snap = dist_dir / f"{name}_{version}_{arch}.snap"
    subprocess.run(
        [snapcraft, "pack", "--destructive-mode", "--output", str(out_snap)],
        cwd=stage,
        check=True,
    )
    shutil.rmtree(stage)
    return out_snap
