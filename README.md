# Packforge

Empacotador multi-OS universal em Python puro (**zero dependências externas**) para gerar instaladores e pacotes nativos **Linux** (`.deb`, `.rpm`, `.AppImage`, `.flatpak`, `.snap`, `.tar.gz`), **Windows** (`.exe` NSIS, `.msi` WiX v4, `.zip`) e **macOS** (`.dmg`, `.app`, `.tar.gz`), com suporte a assinatura digital (**GPG**, **Apple codesign/Notarization**, **Windows Authenticode**), geração de repositórios/manifestos (**APT**, **YUM**, **Homebrew Formula**, **Winget**, **Arch AUR `PKGBUILD`/`.SRCINFO`** e **Scoop**) e **GUI nativa (`tkinter`)**.

## Instalação

```bash
# Recomendado (ambiente isolado)
pipx install ./packforge

# Ou via venv isolado
python -m venv .venv
.venv/bin/pip install -e ./packforge
```

## Uso rápido

```bash
# 1. Detectar linguagem (Go, Rust, Python, Node.js, CMake ou custom) e criar packforge.json
packforge init --path /caminho/do/projeto

# 2. Compilar e empacotar para o SO atual (com assinatura e repositórios opcionais)
packforge build --path /caminho/do/projeto --target host --sign --repo

# 3. Consolidar índices APT/YUM e manifestos Homebrew/Winget/AUR/Scoop a partir de dist/
packforge repo --path /caminho/do/projeto --dist dist --base-url https://github.com/org/app/releases/download/v1.0.0

# 4. Gerar workflow GitHub Actions multi-OS
packforge ci --path /caminho/do/projeto

# 5. Abrir interface gráfica (tkinter)
packforge gui --path /caminho/do/projeto
# ou diretamente:
packforge-gui --path /caminho/do/projeto
```

## Variáveis de ambiente para assinatura

| Plataforma / Escopo | Variáveis de ambiente | Ferramenta |
| --- | --- | --- |
| Todos os pacotes + RPM/APT/YUM | `GPG_KEY_ID`, `GPG_PASSPHRASE` | `gpg`, `rpmsign` |
| macOS (`.app` e `.dmg`) | `APPLE_SIGN_IDENTITY`, `APPLE_NOTARY_PROFILE` | `codesign`, `xcrun notarytool` |
| Windows (`.exe` e `.msi`) | `WIN_CERT_PFX`, `WIN_CERT_PASSWORD` | `signtool` ou `osslsigncode` |

## Testes

```bash
PYTHONPATH=src python -m unittest discover -s tests -v
```
