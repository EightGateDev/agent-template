# Google setup — Linux / macOS

## Canonical paths

- OAuth client JSON (власний клієнт власника, див. `SETUP.md` розділ A) → `~/.config/agent-mvp/google-client.json`
- gog config і токени → `~/.config/gogcli/` (керує gog)

## Step 1 — Install gog

Detect architecture:

```bash
uname -s && uname -m
```

Звичайний шлях — кореневий `SETUP.md`, крок 7б (останній реліз
https://github.com/openclaw/gogcli/releases). Вручну:

**Linux x86_64 / arm64:** завантаж `gogcli_<версія>_linux_amd64.tar.gz` (або `_arm64`) з
сторінки релізів і розпакуй `gog` у `/usr/local/bin` (або `~/.local/bin`):
```bash
curl -fsSL "<URL архіву з релізів>" | tar -xz -C /usr/local/bin gog && chmod +x /usr/local/bin/gog
```

**macOS:**
```bash
brew install steipete/tap/gogcli
```
(якщо формула застаріла — візьми `darwin`-архів зі сторінки релізів)

Verify:
```bash
gog --version
```

## Step 3a — Register the client

```bash
mkdir -p ~/.config/agent-mvp
mv "<path to downloaded JSON>" ~/.config/agent-mvp/google-client.json
chmod 600 ~/.config/agent-mvp/google-client.json
gog auth credentials ~/.config/agent-mvp/google-client.json
```
