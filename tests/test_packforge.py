"""Testes unitários e de integração do Packforge."""

from __future__ import annotations

import json
import tarfile
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from packforge.cli import detect_project, main
from packforge.gui import default_gui_config
from packforge.packagers import (
    _write_fallback_png,
    build_flatpak_manifest,
    build_snapcraft_yaml,
    build_wix_wxs,
    package_archive,
)
from packforge.publishers import (
    generate_all_repositories,
    generate_aur_pkgbuild,
    generate_homebrew_formula,
    generate_scoop_manifest,
    generate_winget_manifests,
)
from packforge.signer import generate_checksums


class PackforgeTests(unittest.TestCase):
    def test_detect_project_languages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for fname, expected in (
                ("Cargo.toml", "rust"),
                ("go.mod", "go"),
                ("pyproject.toml", "python"),
                ("package.json", "node"),
                ("CMakeLists.txt", "cmake"),
            ):
                proj = base / expected
                proj.mkdir()
                (proj / fname).write_text("", encoding="utf-8")
                self.assertEqual(detect_project(proj)["language"], expected)

            custom = base / "custom"
            custom.mkdir()
            self.assertEqual(detect_project(custom)["language"], "custom")

    def test_cli_init_archives_checksums_and_manifests(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "meu-app"
            proj.mkdir()
            (proj / "Cargo.toml").write_text('[package]\nname = "meu-app"\n', encoding="utf-8")
            (proj / "README.md").write_text("# Meu App\n", encoding="utf-8")

            main(["init", "--path", str(proj)])
            manifest = proj / "packforge.json"
            self.assertTrue(manifest.exists())
            cfg = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(cfg["language"], "rust")
            cfg["extra_files"] = ["README.md"]

            dist = proj / "dist"
            dist.mkdir()
            fake_linux_bin = proj / "meu-app"
            fake_linux_bin.write_bytes(b"#!/bin/sh\necho ok\n")
            fake_win_bin = proj / "meu-app.exe"
            fake_win_bin.write_bytes(b"MZfake-exe-binary")

            tgz = package_archive("tar.gz", cfg, fake_linux_bin, proj, dist, "linux_amd64")
            zpkg = package_archive("zip", cfg, fake_win_bin, proj, dist, "windows_amd64")

            self.assertTrue(tgz.exists())
            with tarfile.open(tgz, "r:gz") as tf:
                names = tf.getnames()
                self.assertTrue(any(n.endswith("README.md") for n in names))

            self.assertTrue(zpkg.exists())
            with zipfile.ZipFile(zpkg, "r") as zf:
                names = zf.namelist()
                self.assertIn("meu-app-1.0.0/meu-app.exe", names)
                self.assertIn("meu-app-1.0.0/README.md", names)

            sums = generate_checksums(dist, [tgz, zpkg], {"enabled": False})
            self.assertIsNotNone(sums)
            sums_txt = sums.read_text(encoding="utf-8")
            self.assertIn(tgz.name, sums_txt)
            self.assertIn(zpkg.name, sums_txt)

            formula = generate_homebrew_formula(cfg, dist)
            self.assertIsNotNone(formula)
            rb_text = formula.read_text(encoding="utf-8")
            self.assertIn("class MeuApp < Formula", rb_text)
            self.assertIn(tgz.name, rb_text)

            winget_dir = generate_winget_manifests(cfg, dist)
            self.assertIsNotNone(winget_dir)
            self.assertTrue((winget_dir / "DevTeam.MeuApp.yaml").exists())
            self.assertTrue((winget_dir / "DevTeam.MeuApp.installer.yaml").exists())
            self.assertTrue((winget_dir / "DevTeam.MeuApp.locale.en-US.yaml").exists())

            aur_dir = generate_aur_pkgbuild(cfg, dist)
            self.assertIsNotNone(aur_dir)
            pkgbuild = (aur_dir / "PKGBUILD").read_text(encoding="utf-8")
            srcinfo = (aur_dir / ".SRCINFO").read_text(encoding="utf-8")
            self.assertIn("pkgname=meu-app-bin", pkgbuild)
            self.assertIn("source_x86_64=", pkgbuild)
            self.assertIn("pkgbase = meu-app-bin", srcinfo)

            scoop_file = generate_scoop_manifest(cfg, dist)
            self.assertIsNotNone(scoop_file)
            scoop_data = json.loads(scoop_file.read_text(encoding="utf-8"))
            self.assertIn("64bit", scoop_data["architecture"])
            self.assertEqual(scoop_data["bin"], "meu-app.exe")

            res = generate_all_repositories(cfg, dist, {"enabled": False})
            self.assertIsNotNone(res["homebrew"])
            self.assertIsNotNone(res["winget"])
            self.assertIsNotNone(res["aur"])
            self.assertIsNotNone(res["scoop"])

    def test_wix_flatpak_snap_and_winget_msi_generators(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp) / "stage"
            stage.mkdir()
            (stage / "neoveg.exe").write_bytes(b"MZ")
            (stage / "i18n").mkdir()
            (stage / "i18n" / "pt-BR.json").write_text("{}", encoding="utf-8")

            cfg = {
                "name": "neoveg",
                "display_name": "Neoveg",
                "version": "0.6.0",
                "publisher": "LARPFX",
                "description": "Editor de vídeo nativo em Rust",
                "license": "MIT OR Apache-2.0",
                "homepage": "https://github.com/LARPFX-ori/neoveg",
                "gui": True,
                "categories": "AudioVideo;Video;AudioVideoEditing;",
            }

            wxs = build_wix_wxs(cfg, stage, "amd64")
            root = ET.fromstring(wxs)
            self.assertTrue(root.tag.endswith("Wix"))
            self.assertIn("ProgramFiles64Folder", wxs)
            self.assertIn("neoveg.exe", wxs)
            self.assertIn("Subdirectory=", wxs)

            fp = build_flatpak_manifest(cfg, "neoveg", has_extras=True)
            self.assertEqual(fp["app-id"], "io.github.larpfx.Neoveg")
            self.assertIn("--socket=wayland", fp["finish-args"])
            self.assertIn("--device=dri", fp["finish-args"])

            snap_yaml = build_snapcraft_yaml(cfg, has_extras=True)
            self.assertIn("name: neoveg", snap_yaml)
            self.assertIn("opengl", snap_yaml)
            self.assertIn("extra: usr/share/neoveg", snap_yaml)

            # Winget reconhece instalador .msi como tipo wix
            dist = Path(tmp) / "dist"
            dist.mkdir()
            (dist / "neoveg_0.6.0_windows_amd64.msi").write_bytes(b"MSI-FAKE")
            wg = generate_winget_manifests(cfg, dist)
            self.assertIsNotNone(wg)
            inst_yaml = (wg / "LARPFX.Neoveg.installer.yaml").read_text(encoding="utf-8")
            self.assertIn("InstallerType: wix", inst_yaml)

    def test_gui_default_config_detects_or_loads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "demo-gui"
            proj.mkdir()
            (proj / "Cargo.toml").write_text('[package]\nname = "demo-gui"\n', encoding="utf-8")
            cfg = default_gui_config(proj)
            self.assertEqual(cfg["language"], "rust")
            self.assertEqual(cfg["name"], "demo-gui")

    def test_fallback_png_is_valid_png_signature(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "icon.png"
            _write_fallback_png(p)
            data = p.read_bytes()
            self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertIn(b"IHDR", data)
            self.assertIn(b"IEND", data)

    def test_cli_ci_generates_workflow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "demo"
            proj.mkdir()
            main(["ci", "--path", str(proj)])
            wf = proj / ".github" / "workflows" / "packforge-release.yml"
            self.assertTrue(wf.exists())
            text = wf.read_text(encoding="utf-8")
            self.assertIn("packforge build --target", text)
            self.assertIn("packforge repo --dist dist", text)
            self.assertIn("dist/manifests/aur/*", text)
            self.assertIn("dist/manifests/scoop/*", text)


if __name__ == "__main__":
    unittest.main()
