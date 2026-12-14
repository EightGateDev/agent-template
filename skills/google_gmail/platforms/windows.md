# Google setup — Windows

## Canonical paths (Windows)

- OAuth client JSON (власний клієнт власника, див. `SETUP.md` розділ A) → `$APPDATA/agent-mvp/google-client.json`
- gog config і токени → каталог gog (`gog auth list` покаже, `--home` / `GOG_HOME` перевизначає)

## Step 1 — Install gog (Windows)

Завантаж `gogcli_<версія>_windows_amd64.zip` (або `_arm64`) зі сторінки релізів
https://github.com/openclaw/gogcli/releases і розпакуй:

```bash
mkdir -p "$HOME/bin"
curl -L -o /tmp/gog.zip "<URL архіву з релізів>"
unzip -o /tmp/gog.zip -d "$HOME/bin"
rm /tmp/gog.zip
```

Then tell the user to ensure `~/bin` is in their PATH (or move `gog.exe`
to a directory already in PATH).

Verify:
```bash
gog --version
```

## Step 3a — Register the client (Windows)

```bash
mkdir -p "$APPDATA/agent-mvp"
mv "<path to downloaded JSON>" "$APPDATA/agent-mvp/google-client.json"
gog auth credentials "$APPDATA/agent-mvp/google-client.json"
```
