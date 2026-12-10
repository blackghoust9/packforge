"""Assinatura digital (Windows Authenticode, macOS codesign/Notarization, GPG/RPM) e SHA256SUMS."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from pathlib import Path


def _cfg_or_env(signing_cfg: dict, key: str, env_var: str) -> str:
    return (signing_cfg.get(key) or os.environ.get(env_var) or "").strip()


def sign_windows_pe(file_path: Path, pfx_path: str, pfx_password: str) -> None:
    """Assina binários ou instaladores Windows (.exe) via signtool ou osslsigncode."""
    if not pfx_path or not Path(pfx_path).exists():
        raise RuntimeError(f"Certificado PFX não encontrado: {pfx_path}")

    if shutil.which("signtool"):
        cmd = [
            "signtool",
            "sign",
            "/f",
            pfx_path,
            "/fd",
            "sha256",
            "/tr",
            "http://timestamp.digicert.com",
            "/td",
            "sha256",
        ]
        if pfx_password:
            cmd.extend(["/p", pfx_password])
        cmd.append(str(file_path))
        subprocess.run(cmd, check=True)
        return

    if shutil.which("osslsigncode"):
        signed_tmp = file_path.with_suffix(".signed.exe")
        cmd = [
            "osslsigncode",
            "sign",
            "-pkcs12",
            pfx_path,
            "-h",
            "sha256",
            "-t",
            "http://timestamp.digicert.com",
            "-in",
            str(file_path),
            "-out",
            str(signed_tmp),
        ]
        if pfx_password:
            cmd.extend(["-pass", pfx_password])
        subprocess.run(cmd, check=True)
        signed_tmp.replace(file_path)
        return

    raise RuntimeError("Nem 'signtool' nem 'osslsigncode' encontrados para assinatura Windows.")


def sign_macos_target(target_path: Path, identity: str, notary_profile: str = "") -> None:
    """Assina binários Mach-O, bundles .app ou imagens .dmg no macOS."""
    if not shutil.which("codesign"):
        raise RuntimeError("'codesign' disponível apenas em hosts macOS.")

    subprocess.run(
        [
            "codesign",
            "--force",
            "--deep",
            "--options",
            "runtime",
            "--timestamp",
            "--sign",
            identity,
            str(target_path),
        ],
        check=True,
    )

    if notary_profile and target_path.suffix == ".dmg" and shutil.which("xcrun"):
        print(f" -> Enviando {target_path.name} para Apple Notarization...")
        subprocess.run(
            [
                "xcrun",
                "notarytool",
                "submit",
                str(target_path),
                "--keychain-profile",
                notary_profile,
                "--wait",
            ],
            check=True,
        )
        subprocess.run(["xcrun", "stapler", "staple", str(target_path)], check=True)


def gpg_detach_sign(file_path: Path, gpg_key_id: str) -> Path:
    """Gera assinatura GPG destacada (.asc) para qualquer pacote ou manifesto."""
    if not shutil.which("gpg"):
        raise RuntimeError("Ferramenta 'gpg' não encontrada no PATH.")

    sig_path = Path(f"{file_path}.asc")
    cmd = [
        "gpg",
        "--batch",
        "--yes",
        "--armor",
        "--detach-sign",
        "--local-user",
        gpg_key_id,
        "--output",
        str(sig_path),
        str(file_path),
    ]
    passphrase = os.environ.get("GPG_PASSPHRASE", "")
    if passphrase:
        cmd.extend(["--pinentry-mode", "loopback", "--passphrase", passphrase])

    subprocess.run(cmd, check=True)
    return sig_path


def sign_binary(bin_path: Path, target_os: str, signing_cfg: dict) -> None:
    """Assina o executável compilado antes do empacotamento."""
    if not signing_cfg.get("enabled"):
        return

    if target_os == "macos":
        identity = _cfg_or_env(signing_cfg, "apple_identity", "APPLE_SIGN_IDENTITY")
        if identity:
            print(f" -> Assinando binário macOS com '{identity}'")
            sign_macos_target(bin_path, identity)
    elif target_os == "windows":
        pfx = _cfg_or_env(signing_cfg, "win_pfx_path", "WIN_CERT_PFX")
        pwd = _cfg_or_env(signing_cfg, "win_pfx_password", "WIN_CERT_PASSWORD")
        if pfx:
            print(f" -> Assinando binário Windows ({bin_path.name})")
            sign_windows_pe(bin_path, pfx, pwd)


def sign_package(pkg_path: Path, fmt: str, signing_cfg: dict) -> None:
    """Aplica assinatura nativa no pacote final e gera .asc via GPG quando configurado."""
    if not signing_cfg.get("enabled"):
        return

    gpg_key = _cfg_or_env(signing_cfg, "gpg_key_id", "GPG_KEY_ID")

    if fmt == "dmg":
        identity = _cfg_or_env(signing_cfg, "apple_identity", "APPLE_SIGN_IDENTITY")
        profile = _cfg_or_env(signing_cfg, "apple_notary_profile", "APPLE_NOTARY_PROFILE")
        if identity:
            print(f" -> Assinando imagem .dmg ({pkg_path.name})")
            sign_macos_target(pkg_path, identity, profile)
    elif fmt in ("exe", "msi"):
        pfx = _cfg_or_env(signing_cfg, "win_pfx_path", "WIN_CERT_PFX")
        pwd = _cfg_or_env(signing_cfg, "win_pfx_password", "WIN_CERT_PASSWORD")
        if pfx:
            print(f" -> Assinando instalador Windows ({pkg_path.name})")
            sign_windows_pe(pkg_path, pfx, pwd)
    elif fmt == "rpm" and gpg_key and shutil.which("rpmsign"):
        print(f" -> Embutindo assinatura GPG no cabeçalho RPM ({pkg_path.name})")
        subprocess.run(
            ["rpmsign", "--addsign", "--key-id", gpg_key, str(pkg_path)],
            check=True,
        )

    if gpg_key:
        sig = gpg_detach_sign(pkg_path, gpg_key)
        print(f" [ok] Assinatura GPG gerada: {sig.name}")


def generate_checksums(dist_dir: Path, artifacts: list[Path], signing_cfg: dict) -> Path | None:
    """Gera SHA256SUMS.txt e o assina com GPG se habilitado."""
    if not artifacts:
        return None

    lines = []
    for item in sorted(artifacts, key=lambda p: p.name):
        digest = hashlib.sha256(item.read_bytes()).hexdigest()
        lines.append(f"{digest}  {item.name}")

    sums_file = dist_dir / "SHA256SUMS.txt"
    sums_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[ok] Checksums salvos em {sums_file.name}")

    if signing_cfg.get("enabled"):
        gpg_key = _cfg_or_env(signing_cfg, "gpg_key_id", "GPG_KEY_ID")
        if gpg_key:
            sig = gpg_detach_sign(sums_file, gpg_key)
            print(f"[ok] Manifesto assinado: {sig.name}")

    return sums_file
